"""hh.ru: поиск вакансий через официальный API (перенесено из job-agent/collector/hh.py).

Токен приложения общий с job-agent. hh отзывает старый токен, когда выдаёт новый,
поэтому здесь только HH_APP_TOKEN из .env и никогда POST /token: иначе сломается job-agent.
"""

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any

import aiohttp

from app.sources.base import Adapter, Item, SourceError, html_to_text, http_session

log = logging.getLogger(__name__)

API_URL = "https://api.hh.ru/vacancies"
MAX_RETRIES = 3
PER_PAGE = 100
PAUSE_SECONDS = 0.5

AREAS = {
    "113": "Россия",
    "1": "Москва",
    "2": "Санкт-Петербург",
    "40": "Казахстан",
    "16": "Беларусь",
    "97": "Узбекистан",
    "48": "Кыргызстан",
    "9": "Азербайджан",
    "28": "Грузия",
}


def _to_utc(value: str | None) -> datetime | None:
    # hh отдаёт дату вида 2026-10-09T12:00:00+0300
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").astimezone(timezone.utc)
    except ValueError:
        return None


def _salary(s: dict | None) -> str:
    if not s:
        return ""
    parts = []
    if s.get("from"):
        parts.append(f"от {s['from']}")
    if s.get("to"):
        parts.append(f"до {s['to']}")
    if s.get("currency"):
        parts.append(s["currency"])
    return " ".join(parts)


def vacancy_text(v: dict) -> str:
    snippet = v.get("snippet") or {}
    lines = [
        v.get("name", ""),
        (v.get("employer") or {}).get("name", ""),
        (v.get("area") or {}).get("name", ""),
        _salary(v.get("salary")),
        (v.get("schedule") or {}).get("name", ""),
        html_to_text(snippet.get("requirement")),
        html_to_text(snippet.get("responsibility")),
    ]
    return "\n".join(line for line in lines if line)


def parse_items(data: dict) -> list[Item]:
    return [
        Item(
            external_id=str(v["id"]),
            url=v.get("alternate_url"),
            text=vacancy_text(v),
            posted_at=_to_utc(v.get("published_at")),
            payload=v,
        )
        for v in data.get("items", [])
    ]


class HHAdapter(Adapter):
    kind = "hh"
    name = "hh.ru"

    def clean_params(self, params: dict[str, Any]) -> dict[str, Any]:
        text = (params.get("text") or "").strip()
        if not text:
            raise SourceError("Нужен поисковый запрос")
        areas = [str(a).strip() for a in params.get("areas") or [] if str(a).strip()]
        if any(not a.isdigit() for a in areas):
            raise SourceError("Регион hh — это число, например 113 (Россия) или 1 (Москва)")
        return {
            "text": text,
            "areas": areas,
            "search_in_name_only": bool(params.get("search_in_name_only", True)),
            "period_days": int(params.get("period_days", 3)),
            "max_pages": int(params.get("max_pages", 5)),
            # Сколько самых свежих брать за страницу: держит объём hh в пределах дневного лимита разбора
            "per_page": max(1, min(int(params.get("per_page", PER_PAGE)), PER_PAGE)),
        }

    def describe(self, params: dict[str, Any]) -> str:
        areas = ", ".join(AREAS.get(a, a) for a in params.get("areas") or []) or "все регионы"
        return f"«{params['text']}», {areas}"

    async def fetch(self, params: dict[str, Any], limit: int | None = None, **_: Any) -> list[Item]:
        token = os.getenv("HH_APP_TOKEN", "").strip()
        if not token:
            raise SourceError("HH_APP_TOKEN не задан в .env")
        contact = os.getenv("HH_CONTACT_EMAIL", "").strip()
        user_agent = f"iwilljobyou/0.1 ({contact})" if contact else "iwilljobyou/0.1"
        headers = {"Authorization": f"Bearer {token}", "HH-User-Agent": user_agent, "User-Agent": user_agent}

        query: list[tuple[str, str]] = [
            ("text", params["text"]),
            ("per_page", str(min(limit or params.get("per_page", PER_PAGE), PER_PAGE))),
            ("order_by", "publication_time"),
            ("period", str(params.get("period_days", 3))),
        ]
        if params.get("search_in_name_only", True):
            query.append(("search_field", "name"))
        query += [("area", a) for a in params.get("areas") or []]

        items: list[Item] = []
        max_pages = 1 if limit else params.get("max_pages", 5)
        async with http_session(headers=headers) as http:
            for page in range(max_pages):
                data = await self._get(http, query + [("page", str(page))])
                items += parse_items(data)
                if page + 1 >= data.get("pages", 0):
                    break
                await asyncio.sleep(PAUSE_SECONDS)
        return items[:limit] if limit else items

    async def _get(self, http: aiohttp.ClientSession, query: list[tuple[str, str]]) -> dict:
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                async with http.get(API_URL, params=query) as r:
                    if r.status == 200:
                        return await r.json()
                    body = (await r.text())[:300]
                    if r.status in (401, 403):
                        raise SourceError(f"hh.ru отказал в доступе ({r.status}). Проверь HH_APP_TOKEN. {body}")
                    if r.status != 429 and r.status < 500:
                        raise SourceError(f"hh.ru ответил {r.status}: {body}")
                    log.warning("hh.ru ответил %s (попытка %s/%s)", r.status, attempt, MAX_RETRIES)
            except aiohttp.ClientError as e:
                log.warning("hh.ru: сетевая ошибка (попытка %s/%s): %s", attempt, MAX_RETRIES, e)
            await asyncio.sleep(3 * attempt)
        raise SourceError("hh.ru не ответил после нескольких попыток")
