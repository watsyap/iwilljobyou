"""RSS и Atom: универсальный способ подключить сайт с вакансиями без отдельного адаптера."""

import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from app.sources.base import Adapter, Item, SourceError, html_to_text, http_session

ATOM = "{http://www.w3.org/2005/Atom}"
USER_AGENT = "Mozilla/5.0 (compatible; iwilljobyou/0.1)"
MAX_TEXT = 6000


def _date(value: str | None):
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).astimezone(timezone.utc)
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _text(el: ET.Element | None, path: str) -> str:
    found = el.find(path) if el is not None else None
    return (found.text or "").strip() if found is not None else ""


def parse_feed(xml: str) -> list[Item]:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        raise SourceError(f"Это не RSS/Atom: {e}") from e

    items = []
    for it in root.iter("item"):
        link = _text(it, "link")
        title = _text(it, "title")
        author = _text(it, "author")
        body = html_to_text(_text(it, "description"))
        text = "\n".join(x for x in (title, author, body) if x)[:MAX_TEXT]
        items.append(
            Item(
                external_id=_text(it, "guid") or link or title,
                url=link or None,
                text=text,
                posted_at=_date(_text(it, "pubDate")),
                payload={"title": title, "author": author},
            )
        )
    for entry in root.iter(f"{ATOM}entry"):
        link_el = entry.find(f"{ATOM}link")
        link = link_el.get("href") if link_el is not None else None
        title = _text(entry, f"{ATOM}title")
        body = html_to_text(_text(entry, f"{ATOM}content") or _text(entry, f"{ATOM}summary"))
        items.append(
            Item(
                external_id=_text(entry, f"{ATOM}id") or link or title,
                url=link,
                text="\n".join(x for x in (title, body) if x)[:MAX_TEXT],
                posted_at=_date(_text(entry, f"{ATOM}updated") or _text(entry, f"{ATOM}published")),
                payload={"title": title},
            )
        )
    if not items and root.tag not in ("rss", f"{ATOM}feed") and root.find("channel") is None:
        raise SourceError("Это не RSS/Atom-лента")
    return items


class RSSAdapter(Adapter):
    kind = "rss"
    name = "RSS"

    def clean_params(self, params: dict[str, Any]) -> dict[str, Any]:
        url = (params.get("url") or "").strip()
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise SourceError("Нужна ссылка на ленту, начиная с https://")
        return {"url": url}

    def describe(self, params: dict[str, Any]) -> str:
        return urlsplit(params["url"]).netloc

    async def fetch(self, params: dict[str, Any], limit: int | None = None, **_: Any) -> list[Item]:
        try:
            async with http_session(headers={"User-Agent": USER_AGENT}) as http:
                async with http.get(params["url"]) as r:
                    if r.status != 200:
                        raise SourceError(f"Лента ответила {r.status}")
                    xml = await r.text()
        except aiohttp.ClientError as e:
            raise SourceError(f"Не удалось скачать ленту: {e}") from e
        items = parse_feed(xml)
        return items[:limit] if limit else items
