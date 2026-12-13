"""Карьерные сайты с разметкой JobPosting на странице вакансии: Calo, Job.am, Staff.am, Qatar Airways, SSP, Nestlé.

Список вакансий — обычная страница со ссылками, RSS-лента или карта сайта (sitemap.xml, свежие первыми).
Ссылки на вакансии отбираются по шаблону, затем открываются страницы вакансий.
Разметка — JSON-LD или microdata (itemprop). Если в разметке нет описания, его можно взять
из блока страницы (params.description_selector).
Вакансию принимаем, только если есть название, https-ссылка и описание.
robots.txt соблюдается, между запросами — пауза (Crawl-delay сайта, но не меньше секунды).
"""

import html as html_lib
import json
import re
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

import aiohttp
from bs4 import BeautifulSoup

from app.sources import robots
from app.sources.ats import _date, _text
from app.sources.base import Adapter, Item, SourceError, html_to_text, http_session
from app.sources.rss import parse_feed

USER_AGENT = "Mozilla/5.0 (compatible; iwilljobyou/0.1; +https://iwilljobyou.vercel.app)"
DETAIL_LIMIT = 20


def job_postings(html: str) -> list[dict]:
    """Все объекты JobPosting из JSON-LD страницы (в том числе внутри @graph и списков)."""
    soup = BeautifulSoup(html, "html.parser")
    found = []

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for x in node:
                walk(x)
        elif isinstance(node, dict):
            kind = node.get("@type")
            if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                found.append(node)
            walk(node.get("@graph"))

    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            walk(json.loads(tag.string or tag.get_text() or "null"))
        except json.JSONDecodeError:
            continue
    return found


def _location(posting: dict) -> str | None:
    places = posting.get("jobLocation")
    places = places if isinstance(places, list) else [places] if places else []
    parts = []
    for place in places:
        address = (place or {}).get("address") or {}
        if isinstance(address, dict):
            values = (address.get("addressLocality"), address.get("addressCountry"))
            parts.append(", ".join(x.strip() for x in values if isinstance(x, str) and x.strip()))
    if posting.get("jobLocationType") == "TELECOMMUTE":
        parts.append("Удалённо")
    return "; ".join(p for p in parts if p) or None


def _salary(posting: dict) -> str | None:
    salary = posting.get("baseSalary")
    if not isinstance(salary, dict):
        return None
    value = salary.get("value") or {}
    if isinstance(value, dict):
        low, high = value.get("minValue"), value.get("maxValue")
        amount = "–".join(str(x) for x in (low, high) if x) or value.get("value")
    else:
        amount = value
    return f"{amount} {salary.get('currency') or ''}".strip() if amount else None


def posting_item(posting: dict, url: str, fallback_description: str | None = None) -> Item | None:
    title = (posting.get("title") or "").strip()
    description = posting.get("description") or fallback_description or ""
    if "&lt;" in description and "<" not in description:
        # Phenom (MSC) кладёт в JSON-LD экранированный HTML
        description = html_lib.unescape(description)
    if not html_to_text(description).strip():
        return None
    if not title or not description or not url.startswith("https://"):
        return None
    org = posting.get("hiringOrganization")
    company = org.get("name") if isinstance(org, dict) else None
    return Item(
        external_id=url,
        url=url,
        text=_text(title, company, _location(posting), _salary(posting), description=description),
        posted_at=_date(posting.get("datePosted")),
        payload={"title": title},
    )


def microdata_postings(html: str) -> list[dict]:
    """JobPosting в microdata (itemscope itemtype=schema.org/JobPosting) в виде словаря как у JSON-LD."""
    soup = BeautifulSoup(html, "html.parser")
    found = []
    for scope in soup.find_all(attrs={"itemtype": re.compile(r"schema\.org/JobPosting", re.I)}):
        def prop(name: str) -> str | None:
            el = scope.find(attrs={"itemprop": name})
            if el is None:
                return None
            return el.get("content") or el.get_text(" ", strip=True)

        description = scope.find(attrs={"itemprop": "description"})
        found.append(
            {
                "title": prop("title"),
                "description": str(description) if description else None,
                "datePosted": prop("datePosted"),
                "hiringOrganization": {"name": prop("hiringOrganization")},
                "jobLocation": {"address": {"addressLocality": prop("jobLocation")}},
            }
        )
    return found


def selector_text(html: str, selector: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer"]):
        tag.decompose()
    el = soup.select_one(selector)
    return str(el) if el else None


def _slug_title(url: str) -> str:
    """Название из адреса вида /job/Dubai-Head-Chef/123/ — для фильтра профессий по карте сайта."""
    path = unquote(urlsplit(url).path).strip("/").split("/")
    words = max(path, key=len) if path else ""
    return re.sub(r"[-_]+", " ", words)


def list_links(body: str, base_url: str, pattern: re.Pattern) -> list[tuple[str, str]]:
    """(ссылка, название) на страницы вакансий: из HTML, RSS или sitemap.xml, без повторов."""
    head = body[:2000].lower()
    if "<urlset" in head:
        # Карта сайта: свежие первыми, название — из адреса
        entries = re.findall(r"<url>\s*<loc>([^<]+)</loc>(?:\s*<lastmod>([^<]+)</lastmod>)?", body)
        entries.sort(key=lambda e: e[1] or "", reverse=True)
        candidates = [(html_lib.unescape(loc.strip()), "") for loc, _ in entries]
        candidates = [(url, _slug_title(url)) for url, _ in candidates]
    elif "<rss" in head or "<channel" in head:
        candidates = [(item.url or "", item.payload.get("title") or item.title) for item in parse_feed(body)]
    else:
        soup = BeautifulSoup(body, "html.parser")
        candidates = [(a["href"], a.get_text(" ", strip=True)) for a in soup.find_all("a", href=True)]
    seen, links = set(), []
    for href, text in candidates:
        if not href or not pattern.search(href):
            continue
        url = urljoin(base_url, href).split("#")[0]
        if url in seen:
            continue
        seen.add(url)
        links.append((url, text))
    return links


class JsonLdSiteAdapter(Adapter):
    kind = "jsonld"
    name = "Карьерный сайт"

    def clean_params(self, params: dict[str, Any]) -> dict[str, Any]:
        urls = params.get("list_urls") or []
        if not urls or not all(u.startswith("https://") for u in urls):
            raise SourceError("нужны https-ссылки на страницы списка вакансий (params.list_urls)")
        if not params.get("link_pattern"):
            raise SourceError("нужен шаблон ссылки на вакансию (params.link_pattern)")
        re.compile(params["link_pattern"])
        return dict(params)

    def describe(self, params: dict[str, Any]) -> str:
        return params["list_urls"][0]

    async def fetch(self, params, limit=None, *, known=None, title_ok=None) -> list[Item]:
        known = known or set()
        pattern = re.compile(params["link_pattern"])
        # Название из ссылки списка может быть на местном языке — тогда фильтруем по JSON-LD
        filter_on_list = params.get("filter_on_list", True)
        items: list[Item] = []
        async with http_session(headers={"User-Agent": USER_AGENT}) as http:
            host = await robots.rules(http, params["list_urls"][0])
            links: list[tuple[str, str]] = []
            for list_url in params["list_urls"]:
                if not host.allowed(list_url):
                    raise SourceError("robots.txt сайта запрещает открывать страницу списка")
                await host.wait()
                links += list_links(await self._get(http, list_url), list_url, pattern)

            budget = limit or params.get("detail_limit", DETAIL_LIMIT)
            for url, text in links:
                if len(items) >= budget:
                    break
                if url in known or not host.allowed(url):
                    continue
                if filter_on_list and title_ok and text and not title_ok(text):
                    continue
                await host.wait()
                page = await self._get(http, url)
                fallback = selector_text(page, params["description_selector"]) if params.get("description_selector") else None
                for posting in job_postings(page) or microdata_postings(page):
                    item = posting_item(posting, url, fallback)
                    if item and (not title_ok or title_ok(item.title)):
                        items.append(item)
                        break
        return items

    async def _get(self, http: aiohttp.ClientSession, url: str) -> str:
        try:
            async with http.get(url) as r:
                if r.status in (401, 403, 429):
                    raise SourceError(f"сайт ограничил доступ ({r.status}) — защиту не обходим")
                if r.status >= 400:
                    raise SourceError(f"сайт ответил {r.status}")
                return await r.text(errors="ignore")
        except aiohttp.ClientError as e:
            raise SourceError(f"не удалось открыть {url}: {e}") from e
