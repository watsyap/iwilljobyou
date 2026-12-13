"""Публичный аккаунт Threads через официальный Threads API (Profile Discovery).

Нужен THREADS_ACCESS_TOKEN приложения Meta с разрешением threads_profile_discovery
(выдаётся после проверки приложения в Meta). Без токена источник сохраняется,
но сбор пишет понятную ошибку в карточку источника.
"""

import os
import re
from datetime import datetime
from typing import Any

import aiohttp

from app.sources.base import Adapter, Item, SourceError, http_session

API = "https://graph.threads.net/v1.0"
USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
MAX_TEXT = 6000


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
            return "THREADS_ACCESS_TOKEN не задан в .env: нужен токен одобренного приложения Meta"
        return None

    def clean_params(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"username": parse_username(params.get("username") or "")}

    def describe(self, params: dict[str, Any]) -> str:
        return f"@{params['username']}"

    async def fetch(self, params: dict[str, Any], limit: int | None = None, **_: Any) -> list[Item]:
        reason = self.not_ready_reason()
        if reason:
            raise SourceError(reason)
        query = {
            "username": params["username"],
            "fields": "id,text,permalink,timestamp",
            "limit": str(min(limit or 50, 50)),
            "access_token": os.getenv("THREADS_ACCESS_TOKEN", "").strip(),
        }
        try:
            async with http_session() as http:
                async with http.get(f"{API}/profile_posts", params=query) as r:
                    data = await r.json(content_type=None)
                    if r.status != 200:
                        message = (data.get("error") or {}).get("message") if isinstance(data, dict) else None
                        raise SourceError(f"Threads API ответил {r.status}: {message or 'без описания'}")
        except aiohttp.ClientError as e:
            raise SourceError(f"Не удалось обратиться к Threads API: {e}") from e
        items = parse_posts(data)
        return items[:limit] if limit else items
