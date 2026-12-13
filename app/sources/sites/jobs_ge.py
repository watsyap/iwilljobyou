"""jobs.ge: список вакансий и страница вакансии, без JSON-LD.

robots.txt для обычных роботов разрешает сайт с Crawl-delay 5 — выдерживаем паузу, страницы
вакансий открываем только для подходящих по названию.
"""

import re
from typing import Any

from bs4 import BeautifulSoup

from app.sources import robots
from app.sources.ats import _text
from app.sources.base import Item, SourceError, http_session
from app.sources.jsonld import USER_AGENT, JsonLdSiteAdapter

LIST_URL = "https://jobs.ge/en/"
DETAIL_LIMIT = 8
JOB_LINK = re.compile(r"[?&]view=jobs&id=(\d+)")


def parse_list(html: str) -> list[dict]:
    """Строки списка: id, название, компания."""
    soup = BeautifulSoup(html, "html.parser")
    rows, seen = [], set()
    for a in soup.find_all("a", href=JOB_LINK):
        title = a.get_text(" ", strip=True)
        job_id = JOB_LINK.search(a["href"]).group(1)
        if not title or job_id in seen:
            continue
        seen.add(job_id)
        row = a.find_parent("tr")
        company = None
        if row:
            client = row.find("a", href=re.compile(r"view=client"))
            if client:
                img = client.find("img")
                company = (img.get("alt") if img else None) or client.get_text(" ", strip=True) or None
        rows.append({"id": job_id, "title": title, "company": company})
    return rows


def parse_detail(html: str) -> str | None:
    """Текст объявления: самая длинная ячейка без вложенной вёрстки."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer"]):
        tag.decompose()
    cells = [td for td in soup.find_all("td") if len(td.find_all(["td", "table"])) == 0]
    if not cells:
        return None
    best = max(cells, key=lambda td: len(td.get_text(" ", strip=True)))
    text = best.get_text("\n", strip=True)
    return text if len(text) >= 80 else None


class JobsGeAdapter(JsonLdSiteAdapter):
    kind = "jobs_ge"
    name = "Jobs.ge"

    def clean_params(self, params: dict[str, Any]) -> dict[str, Any]:
        return dict(params)

    def describe(self, params: dict[str, Any]) -> str:
        return "jobs.ge"

    async def fetch(self, params, limit=None, *, known=None, title_ok=None) -> list[Item]:
        known = known or set()
        items: list[Item] = []
        async with http_session(headers={"User-Agent": USER_AGENT}) as http:
            host = await robots.rules(http, LIST_URL)
            if not host.allowed(LIST_URL):
                raise SourceError("robots.txt запрещает открывать список вакансий")
            await host.wait()
            rows = parse_list(await self._get(http, LIST_URL))
            if not rows:
                raise SourceError("на странице не нашлось вакансий — возможно, изменилась вёрстка")
            budget = limit or params.get("detail_limit", DETAIL_LIMIT)
            for row in rows:
                if len(items) >= budget:
                    break
                url = f"https://jobs.ge/en/?view=jobs&id={row['id']}"
                if row["id"] in known or (title_ok and not title_ok(row["title"])):
                    continue
                await host.wait()
                description = parse_detail(await self._get(http, url))
                if not description:
                    continue
                items.append(
                    Item(
                        external_id=row["id"],
                        url=url,
                        text=_text(row["title"], row["company"], "Грузия", description=description),
                        payload={"title": row["title"]},
                    )
                )
        return items
