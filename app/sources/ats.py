"""Публичные JSON API вакансий: Remotive и ATS компаний (Greenhouse, Lever, SmartRecruiters, Workable, Oracle HCM).

Без авторизации и обхода ограничений. Для ATS нужен подтверждённый идентификатор компании (company_id):
без него источник не запускается.
"""

import asyncio
import html
import logging
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

import aiohttp

from app.sources.base import Adapter, Item, SourceError, html_to_text, http_session

log = logging.getLogger(__name__)

MAX_TEXT = 6000
PAUSE_SECONDS = 0.5
# Сколько вакансий с отдельным запросом за описанием открываем за один сбор
DETAIL_LIMIT = 25

TitleCheck = Callable[[str], bool]


def _text(*lines: str | None, description: str | None = None) -> str:
    head = "\n".join(line.strip() for line in lines if line and line.strip())
    body = html_to_text(description) if description else ""
    return (head + ("\n\n" + body if body else ""))[:MAX_TEXT]


def _date(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        # Lever отдаёт миллисекунды
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    text = str(value).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def get_json(http: aiohttp.ClientSession, url: str, params: dict | None = None) -> Any:
    try:
        async with http.get(url, params=params) as r:
            if r.status == 404:
                raise SourceError("идентификатор компании не найден (404)")
            if r.status in (401, 403):
                raise SourceError(f"доступ закрыт ({r.status}) — без авторизации не подключить")
            if r.status == 429:
                raise SourceError("слишком частые запросы (429), попробуем позже")
            if r.status >= 400:
                raise SourceError(f"сервер ответил {r.status}")
            return await r.json(content_type=None)
    except aiohttp.ClientError as e:
        raise SourceError(f"не удалось открыть {url.split('?')[0]}: {e}") from e
    except asyncio.TimeoutError as e:
        raise SourceError("сервер не ответил вовремя") from e


class JsonAdapter(Adapter):
    """Общее для ATS: обязательный company_id и фильтр названий в параметрах."""

    needs_company = True

    def clean_params(self, params: dict[str, Any]) -> dict[str, Any]:
        cleaned = dict(params)
        if self.needs_company and not (cleaned.get("company_id") or "").strip():
            raise SourceError("нужен подтверждённый идентификатор компании (company_id)")
        return cleaned

    def describe(self, params: dict[str, Any]) -> str:
        return params.get("company_id") or self.name

    def endpoint(self, params: dict[str, Any]) -> str:
        raise NotImplementedError


class RemotiveAdapter(JsonAdapter):
    """remotive.com просит не обращаться чаще нескольких раз в день и ссылаться на исходную вакансию."""

    kind = "remotive"
    name = "Remotive"
    needs_company = False

    def endpoint(self, params):
        return "https://remotive.com/api/remote-jobs"

    async def fetch(self, params, limit=None, *, known=None, title_ok=None) -> list[Item]:
        query = {"category": params["category"]} if params.get("category") else None
        async with http_session() as http:
            data = await get_json(http, self.endpoint(params), query)
        items = []
        for job in data.get("jobs", []):
            if title_ok and not title_ok(job.get("title", "")):
                continue
            items.append(
                Item(
                    external_id=str(job["id"]),
                    url=job.get("url"),
                    text=_text(
                        job.get("title"), job.get("company_name"), job.get("candidate_required_location"),
                        job.get("salary"), "Удалённо (Remotive)", description=job.get("description"),
                    ),
                    posted_at=_date(job.get("publication_date")),
                    payload={"title": job.get("title")},
                )
            )
        return items[:limit] if limit else items


class GreenhouseAdapter(JsonAdapter):
    kind = "greenhouse"
    name = "Greenhouse"

    def endpoint(self, params):
        return f"https://boards-api.greenhouse.io/v1/boards/{quote(params['company_id'])}/jobs?content=true"

    async def fetch(self, params, limit=None, *, known=None, title_ok=None) -> list[Item]:
        async with http_session() as http:
            data = await get_json(http, self.endpoint(params))
        items = []
        for job in data.get("jobs", []):
            if title_ok and not title_ok(job.get("title", "")):
                continue
            items.append(
                Item(
                    external_id=str(job["id"]),
                    url=job.get("absolute_url"),
                    text=_text(
                        job.get("title"), params.get("company_name"), (job.get("location") or {}).get("name"),
                        # Greenhouse отдаёт описание экранированным HTML
                        description=html.unescape(job.get("content") or ""),
                    ),
                    posted_at=_date(job.get("updated_at")),
                    payload={"title": job.get("title")},
                )
            )
        return items[:limit] if limit else items


class LeverAdapter(JsonAdapter):
    kind = "lever"
    name = "Lever"

    def endpoint(self, params):
        return f"https://api.lever.co/v0/postings/{quote(params['company_id'])}?mode=json"

    async def fetch(self, params, limit=None, *, known=None, title_ok=None) -> list[Item]:
        async with http_session() as http:
            data = await get_json(http, self.endpoint(params))
        items = []
        for job in data if isinstance(data, list) else []:
            if title_ok and not title_ok(job.get("text", "")):
                continue
            categories = job.get("categories") or {}
            lists = "\n".join(
                f"{block.get('text', '')}:\n{html_to_text(block.get('content'))}" for block in job.get("lists") or []
            )
            items.append(
                Item(
                    external_id=str(job["id"]),
                    url=job.get("hostedUrl"),
                    text=_text(
                        job.get("text"), params.get("company_name"), categories.get("location"),
                        categories.get("commitment"),
                        description=(job.get("description") or "") + "\n" + lists,
                    ),
                    posted_at=_date(job.get("createdAt")),
                    payload={"title": job.get("text")},
                )
            )
        return items[:limit] if limit else items


class SmartRecruitersAdapter(JsonAdapter):
    """Список постранично и по ключевым словам (у крупных компаний тысячи вакансий), описание — отдельным запросом."""

    kind = "smartrecruiters"
    name = "SmartRecruiters"
    page = 100

    def endpoint(self, params):
        return f"https://api.smartrecruiters.com/v1/companies/{quote(params['company_id'])}/postings"

    async def fetch(self, params, limit=None, *, known=None, title_ok=None) -> list[Item]:
        known = known or set()
        queries = params.get("queries") or [None]
        found: dict[str, dict] = {}
        async with http_session() as http:
            for q in queries:
                query = {"limit": str(min(limit or self.page, self.page)), "offset": "0"}
                if q:
                    query["q"] = q
                data = await get_json(http, self.endpoint(params), query)
                for job in data.get("content", []):
                    if title_ok and not title_ok(job.get("name", "")):
                        continue
                    found.setdefault(str(job["id"]), job)
                await asyncio.sleep(PAUSE_SECONDS)

            items = []
            details = 0
            for job_id, job in found.items():
                if job_id in known:
                    continue
                if details >= (limit or DETAIL_LIMIT):
                    break
                detail = await get_json(http, f"{self.endpoint(params)}/{job_id}")
                details += 1
                sections = (detail.get("jobAd") or {}).get("sections") or {}
                description = "\n".join(
                    (sections.get(key) or {}).get("text") or ""
                    for key in ("jobDescription", "qualifications", "additionalInformation")
                )
                location = (job.get("location") or {}).get("fullLocation")
                items.append(
                    Item(
                        external_id=job_id,
                        url=detail.get("postingUrl") or f"https://jobs.smartrecruiters.com/{params['company_id']}/{job_id}",
                        text=_text(
                            job.get("name"), (job.get("company") or {}).get("name"), location,
                            (job.get("typeOfEmployment") or {}).get("label"), description=description,
                        ),
                        posted_at=_date(job.get("releasedDate")),
                        payload={"title": job.get("name")},
                    )
                )
                await asyncio.sleep(PAUSE_SECONDS)
        return items


class WorkableAdapter(JsonAdapter):
    kind = "workable"
    name = "Workable"

    def endpoint(self, params):
        return f"https://apply.workable.com/api/v1/widget/accounts/{quote(params['company_id'])}?details=true"

    async def fetch(self, params, limit=None, *, known=None, title_ok=None) -> list[Item]:
        async with http_session() as http:
            data = await get_json(http, self.endpoint(params))
        items = []
        for job in data.get("jobs", []):
            if title_ok and not title_ok(job.get("title", "")):
                continue
            location = ", ".join(x for x in (job.get("city"), job.get("country")) if x)
            items.append(
                Item(
                    external_id=str(job.get("shortcode") or job.get("id")),
                    url=job.get("url") or job.get("shortlink"),
                    text=_text(
                        job.get("title"), data.get("name"), location, job.get("employment_type"),
                        description=job.get("description"),
                    ),
                    posted_at=_date(job.get("published_on") or job.get("created_at")),
                    payload={"title": job.get("title")},
                )
            )
        return items[:limit] if limit else items


class OracleHCMAdapter(JsonAdapter):
    """Oracle Recruiting Cloud: публичный API, которым пользуется сама страница вакансий компании.

    company_id — номер сайта вакансий (например CX_1), params["host"] — домен Oracle Cloud компании.
    """

    kind = "oracle_hcm"
    name = "Oracle Recruiting"
    page = 25
    max_pages = 4

    def clean_params(self, params):
        cleaned = super().clean_params(params)
        if not (cleaned.get("host") or "").startswith("https://"):
            raise SourceError("нужен домен Oracle Cloud компании (params.host, https://…)")
        return cleaned

    def endpoint(self, params):
        return f"{params['host'].rstrip('/')}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"

    def job_url(self, params, job_id: str) -> str:
        return f"{params['host'].rstrip('/')}/hcmUI/CandidateExperience/en/sites/{params['company_id']}/job/{job_id}"

    async def fetch(self, params, limit=None, *, known=None, title_ok=None) -> list[Item]:
        items = []
        async with http_session() as http:
            for page in range(1 if limit else self.max_pages):
                finder = (
                    f"findReqs;siteNumber={params['company_id']},limit={self.page},offset={page * self.page},"
                    "sortBy=POSTING_DATES_DESC"
                )
                data = await get_json(
                    http, self.endpoint(params),
                    {"onlyData": "true", "expand": "requisitionList", "finder": finder},
                )
                search = (data.get("items") or [{}])[0]
                jobs = search.get("requisitionList") or []
                for job in jobs:
                    if title_ok and not title_ok(job.get("Title", "")):
                        continue
                    items.append(
                        Item(
                            external_id=str(job["Id"]),
                            url=self.job_url(params, job["Id"]),
                            text=_text(
                                job.get("Title"), params.get("company_name"), job.get("PrimaryLocation"),
                                description=job.get("ShortDescriptionStr"),
                            ),
                            posted_at=_date(job.get("PostedDate")),
                            payload={"title": job.get("Title")},
                        )
                    )
                if (page + 1) * self.page >= (search.get("TotalJobsCount") or 0):
                    break
                await asyncio.sleep(PAUSE_SECONDS)
        return items[:limit] if limit else items
