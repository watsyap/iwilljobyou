import re
import ssl
from dataclasses import dataclass, field
from datetime import datetime
from html import unescape
from typing import Any, Callable

import aiohttp
import certifi


class SourceError(Exception):
    """Понятная ошибка источника: её текст показывается админу в карточке источника."""


@dataclass
class Item:
    external_id: str
    url: str | None
    text: str
    posted_at: datetime | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    @property
    def title(self) -> str:
        return self.text.split("\n", 1)[0][:120]


class Adapter:
    """Источник вакансий. Подкласс задаёт, как проверить параметры и забрать свежие записи."""

    kind = ""
    name = ""

    def not_ready_reason(self) -> str | None:
        """Почему источник пока не может собирать (например, нет токена). None — всё готово."""
        return None

    def clean_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Проверяет и нормализует параметры; при ошибке — SourceError."""
        return params

    def describe(self, params: dict[str, Any]) -> str:
        """Короткое описание для списка источников."""
        raise NotImplementedError

    async def fetch(
        self,
        params: dict[str, Any],
        limit: int | None = None,
        *,
        known: set[str] | None = None,
        title_ok: "Callable[[str], bool] | None" = None,
    ) -> list[Item]:
        """known — уже собранные external_id: страницы с подробностями по ним не открываем.
        title_ok — фильтр профессий: подробности открываем только для подходящих названий."""
        raise NotImplementedError


_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</?(p|br|li|div|h\d|tr)[^>]*>", re.I)


def html_to_text(html: str | None) -> str:
    if not html:
        return ""
    text = _BLOCK.sub("\n", html)
    text = unescape(_TAG.sub("", text))
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


# Python с python.org на macOS не видит системные сертификаты — берём набор certifi, как aiogram
_SSL = ssl.create_default_context(cafile=certifi.where())


def http_session(**kwargs) -> aiohttp.ClientSession:
    kwargs.setdefault("timeout", aiohttp.ClientTimeout(total=30))
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=_SSL), **kwargs)
