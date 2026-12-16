"""Публичные профили и поиск публикаций через официальный Threads API."""

from itertools import zip_longest
import os
import re
from datetime import datetime
from typing import Any

import aiohttp

from app.sources.base import Adapter, Item, SourceError, http_session

API = "https://graph.threads.net/v1.0"
USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
MAX_TEXT = 6000
COUNTRIES = {
    "GE": ("Грузия", "Тбилиси", "вакансии Батуми", "ვაკანსია თბილისი", "hiring Tbilisi"),
    "AM": ("Армения", "Ереван", "աշխատանք Երևան", "hiring Yerevan"),
    "AZ": ("Азербайджан", "Баку", "vakansiya Bakı"),
    "BY": ("Беларусь", "Минск"),
    "KZ": ("Казахстан", "Астана", "вакансии Алматы"),
    "KG": ("Кыргызстан", "Бишкек"),
    "MD": ("Молдова", "Кишинёв"),
    "RU": ("Россия", "Москва", "вакансии Санкт-Петербург"),
    "TJ": ("Таджикистан", "Душанбе"),
    "TM": ("Туркменистан", "Ашхабад"),
    "UZ": ("Узбекистан", "Ташкент", "vakansiya Toshkent"),
}


def country_queries(code: str) -> list[str]:
    country, capital, *extra = COUNTRIES[code]
    return [f"вакансии {country}", f"вакансии {capital}", *extra]


def parse_username(text: str) -> str:
    value = text.strip()
    for prefix in ("https://", "http://", "www."):
        value = value.removeprefix(prefix)
    value = value.removeprefix("threads.net/").removeprefix("threads.com/")
    value = value.lstrip("@").split("/")[0].split("?")[0]
    if not USERNAME_RE.match(value):
        raise SourceError("Пришли аккаунт Threads: @username или ссылку threads.net/@username")
    return value


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        # Threads отдаёт 2026-12-09T10:00:00+0000
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


def parse_posts(data: dict) -> list[Item]:
    items = []
    for post in data.get("data", []):
        text = (post.get("text") or "").strip()
        if not text:
            continue
        items.append(
            Item(
                external_id=str(post["id"]),
                url=post.get("permalink"),
                text=text[:MAX_TEXT],
                posted_at=_date(post.get("timestamp")),
                payload={"id": post["id"]},
            )
        )
    return items


class ThreadsAdapter(Adapter):
    kind = "threads"
    name = "Threads"

    def not_ready_reason(self) -> str | None:
        if not os.getenv("THREADS_ACCESS_TOKEN", "").strip():
            return "THREADS_ACCESS_TOKEN не задан. Добавьте токен Meta в окружение сервера"
        return None

    def clean_params(self, params: dict[str, Any]) -> dict[str, Any]:
        if "country" in params:
            if params["country"] not in COUNTRIES:
                raise SourceError("Неизвестная страна Threads")
            return {"country": params["country"]}
        if "query" in params:
            query = " ".join((params.get("query") or "").split())
            if not 2 <= len(query) <= 100:
                raise SourceError("Запрос Threads должен содержать от 2 до 100 символов")
            return {"query": query}
        return {"username": parse_username(params.get("username") or "")}

    def describe(self, params: dict[str, Any]) -> str:
        if "country" in params:
            return COUNTRIES[params["country"]][0]
        if "query" in params:
            return f"поиск «{params['query']}»"
        return f"@{params['username']}"

    async def fetch(self, params: dict[str, Any], limit: int | None = None, *, known=None, **_: Any) -> list[Item]:
        reason = self.not_ready_reason()
        if reason:
            raise SourceError(reason)
        params = self.clean_params(params)
        if "country" in params:
            # Чередуем результаты запросов, чтобы один язык не вытеснил остальные.
            groups = []
            for query in country_queries(params["country"]):
                groups.append(await self.fetch({"query": query}, limit=10))
            seen = set(known or ())
            fresh = []
            for group in zip_longest(*groups):
                for item in group:
                    if item and item.url and item.external_id not in seen:
                        fresh.append(item)
                        seen.add(item.external_id)
            return fresh[:limit or 5]
        search = "query" in params
        path = "keyword_search" if search else "profile_posts"
        scope = "threads_keyword_search" if search else "threads_profile_discovery"
        query = {"fields": "id,text,permalink,timestamp", "limit": str(min(limit or 50, 50))}
        if search:
            query.update(q=params["query"], search_type="RECENT", search_mode="KEYWORD")
        else:
            query.update(username=params["username"])
        token = os.environ["THREADS_ACCESS_TOKEN"].strip()
        try:
            async with http_session() as http:
                async with http.get(
                    f"{API}/{path}", params=query, headers={"Authorization": f"Bearer {token}"}
                ) as r:
                    if r.status == 429:
                        raise SourceError("Threads: исчерпан лимит запросов. Увеличьте интервал сбора.")
                    data = await r.json(content_type=None)
                    if not isinstance(data, dict):
                        raise SourceError("Неожиданный ответ Threads API")
                    if r.status != 200 or data.get("error"):
                        error = data.get("error") or {}
                        code = error.get("code") if isinstance(error, dict) else None
                        if code == 190 or r.status == 401:
                            raise SourceError("Threads: обновите THREADS_ACCESS_TOKEN на сервере")
                        raise SourceError(f"Threads API HTTP {r.status}. Проверьте запрос и разрешение {scope}")
                    if not isinstance(data.get("data"), list):
                        raise SourceError("В ответе Threads нет списка публикаций")
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            raise SourceError(f"Не удалось получить ответ Threads API ({type(e).__name__})") from None
        items = parse_posts(data)
        return items[:limit] if limit else items
