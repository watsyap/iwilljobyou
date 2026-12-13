"""Карьерные сайты, где у страницы вакансии есть разметка JobPosting (JSON-LD): Calo, Job.am и т. п.

Со страниц списка берём ссылки на вакансии по шаблону, затем открываем страницы вакансий.
Вакансию принимаем, только если в JSON-LD есть название, а на странице — ссылка и описание.
robots.txt соблюдается, между запросами — пауза (Crawl-delay сайта, но не меньше секунды).
"""

import json
import re
from typing import Any
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup

from app.sources import robots
from app.sources.ats import _date, _text
from app.sources.base import Adapter, Item, SourceError, http_session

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
            parts.append(", ".join(x for x in (address.get("addressLocality"), address.get("addressCountry")) if isinstance(x, str)))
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


def posting_item(posting: dict, url: str) -> Item | None:
    title = (posting.get("title") or "").strip()
    description = posting.get("description") or ""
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


def list_links(html: str, base_url: str, pattern: re.Pattern) -> list[tuple[str, str]]:
    """(ссылка, текст ссылки) на страницы вакансий из страницы списка, без повторов."""
    soup = BeautifulSoup(html, "html.parser")
    seen, links = set(), []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not pattern.search(href):
            continue
        url = urljoin(base_url, href).split("#")[0]
        if url in seen:
            continue
        seen.add(url)
        links.append((url, a.get_text(" ", strip=True)))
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
                for posting in job_postings(await self._get(http, url)):
                    item = posting_item(posting, url)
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
