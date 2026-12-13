"""Telegram-канал через публичное веб-превью t.me/s/<канал>, без аккаунта.

Работает для публичных каналов с включённым превью. Закрытые каналы и каналы
с выключенным превью потребуют служебный аккаунт (Telethon) — это отдельная задача.
"""

import asyncio
import re
from datetime import datetime, timezone
from typing import Any

import aiohttp
from bs4 import BeautifulSoup

from app.sources.base import Adapter, Item, SourceError, http_session

USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
PAUSE_SECONDS = 1.0
MAX_TEXT = 6000


def parse_channel(text: str) -> str:
    value = text.strip()
    for prefix in ("https://", "http://", "www."):
        value = value.removeprefix(prefix)
    value = value.removeprefix("t.me/").removeprefix("telegram.me/").removeprefix("s/")
    value = value.lstrip("@").split("/")[0].split("?")[0]
    if value.startswith("+") or value == "joinchat":
        raise SourceError("Это ссылка-приглашение в закрытый канал: такие через веб-превью не читаются")
    if not USERNAME_RE.match(value):
        raise SourceError("Пришли публичный канал: @username или ссылку вида t.me/username")
    return value


def _message_text(node) -> str:
    """Текст поста плюс ссылки, спрятанные под словами: «слово → url»."""
    text = node.get_text("\n", strip=True)
    hidden = []
    for a in node.find_all("a", href=True):
        anchor, href = a.get_text(strip=True), a["href"]
        if href.startswith("http") and anchor and anchor not in href:
            hidden.append(f"{anchor} → {href}")
    if hidden:
        text += "\n\nСсылки в посте:\n" + "\n".join(hidden)
    return text[:MAX_TEXT]


def parse_page(html: str) -> tuple[list[Item], str | None, bool]:
    """Посты страницы, курсор для более старых и признак, что это вообще страница канала."""
    soup = BeautifulSoup(html, "html.parser")
    is_channel = soup.select_one(".tgme_channel_info") is not None
    items = []
    for msg in soup.select("div.tgme_widget_message[data-post]"):
        body = msg.select_one(".tgme_widget_message_text")
        if body is None:
            continue  # фото или видео без подписи
        post = msg["data-post"]
        time = msg.select_one("a.tgme_widget_message_date time")
        posted_at = None
        if time and time.get("datetime"):
            try:
                posted_at = datetime.fromisoformat(time["datetime"])
            except ValueError:
                pass
        items.append(
            Item(
                external_id=post,
                url=f"https://t.me/{post}",
                text=_message_text(body),
                posted_at=posted_at,
                payload={"post": post},
            )
        )
    more = soup.select_one("a.tme_messages_more[data-before]")
    return items, more["data-before"] if more else None, is_channel


class TelegramAdapter(Adapter):
    kind = "telegram"
    name = "Telegram"

    def clean_params(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"channel": parse_channel(params.get("channel") or ""), "max_pages": int(params.get("max_pages", 2))}

    def describe(self, params: dict[str, Any]) -> str:
        return f"@{params['channel']}"

    async def fetch(self, params: dict[str, Any], limit: int | None = None, **_: Any) -> list[Item]:
        channel = params["channel"]
        items: list[Item] = []
        before = None
        pages = 1 if limit else params.get("max_pages", 2)
        try:
            async with http_session(headers={"User-Agent": USER_AGENT}) as http:
                for page in range(pages):
                    url = f"https://t.me/s/{channel}" + (f"?before={before}" if before else "")
                    async with http.get(url) as r:
                        if r.status != 200:
                            raise SourceError(f"t.me ответил {r.status}")
                        page_items, before, is_channel = parse_page(await r.text())
                    if page == 0 and not is_channel:
                        raise SourceError(
                            "У канала нет веб-превью: он закрытый, не существует или превью выключено"
                        )
                    items += page_items
                    if not before:
                        break
                    await asyncio.sleep(PAUSE_SECONDS)
        except aiohttp.ClientError as e:
            raise SourceError(f"Не удалось открыть t.me: {e}") from e
        # Свежие первыми, как у остальных источников
        items.sort(key=lambda i: i.posted_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        return items[:limit] if limit else items
