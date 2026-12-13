"""Соблюдение robots.txt для HTML-адаптеров: запрещённые пути не открываем, Crawl-delay выдерживаем."""

import asyncio
import time
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import aiohttp

from app.sources.base import SourceError

USER_AGENT = "iwilljobyou"
DEFAULT_DELAY = 1.0


@dataclass
class HostRules:
    parser: RobotFileParser
    delay: float
    last_request: float = 0.0

    def allowed(self, url: str) -> bool:
        return self.parser.can_fetch(USER_AGENT, url)

    async def wait(self) -> None:
        """Пауза между запросами к хосту: Crawl-delay из robots.txt, но не меньше секунды."""
        pause = self.last_request + self.delay - time.monotonic()
        if pause > 0:
            await asyncio.sleep(pause)
        self.last_request = time.monotonic()


async def rules(http: aiohttp.ClientSession, url: str) -> HostRules:
    parts = urlsplit(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    parser = RobotFileParser()
    try:
        async with http.get(robots_url) as r:
            if r.status >= 400:
                # robots.txt нет — ограничений нет
                parser.parse([])
            else:
                parser.parse((await r.text(errors="ignore")).splitlines())
    except aiohttp.ClientError as e:
        raise SourceError(f"не удалось прочитать robots.txt: {e}") from e
    delay = parser.crawl_delay(USER_AGENT) or parser.crawl_delay("*") or DEFAULT_DELAY
    return HostRules(parser=parser, delay=max(float(delay), DEFAULT_DELAY))
