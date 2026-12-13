"""Соблюдение robots.txt для HTML-адаптеров: запрещённые пути не открываем, Crawl-delay выдерживаем.

Свой разбор вместо urllib.robotparser: тот не понимает шаблоны «*» и «$» (Disallow: /*?),
а сайты ими пользуются. Правила как у Google: из подходящих правил побеждает самое длинное,
при равенстве — Allow.
"""

import asyncio
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import aiohttp

from app.sources.base import SourceError

USER_AGENT = "iwilljobyou"
DEFAULT_DELAY = 1.0


@dataclass
class Rules:
    rules: list[tuple[bool, str, re.Pattern]] = field(default_factory=list)  # (allow, шаблон, regex)
    delay: float | None = None

    def allowed(self, path: str) -> bool:
        best: tuple[int, bool] | None = None
        for allow, pattern, regex in self.rules:
            if regex.match(path):
                rank = (len(pattern), allow)
                if best is None or rank > best:
                    best = rank
        return True if best is None else best[1]


def _regex(pattern: str) -> re.Pattern:
    anchored = pattern.endswith("$")
    body = re.escape(pattern.rstrip("$")).replace(r"\*", ".*")
    return re.compile(body + ("$" if anchored else ""))


def parse(text: str, agent: str = USER_AGENT) -> Rules:
    """Правила для нашего робота: группа с нашим именем, иначе группа «*»."""
    groups: dict[str, Rules] = {}
    current: list[str] = []
    collecting_agents = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if not collecting_agents:
                current = []
            current.append(value.lower())
            groups.setdefault(value.lower(), Rules())
            collecting_agents = True
            continue
        collecting_agents = False
        for name in current:
            group = groups[name]
            if key in ("allow", "disallow") and value:
                group.rules.append((key == "allow", value, _regex(value)))
            elif key == "crawl-delay":
                try:
                    group.delay = float(value)
                except ValueError:
                    pass
    return groups.get(agent.lower()) or groups.get("*") or Rules()


@dataclass
class HostRules:
    rules: Rules
    delay: float
    last_request: float = 0.0

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        return self.rules.allowed(path)

    async def wait(self) -> None:
        """Пауза между запросами к хосту: Crawl-delay из robots.txt, но не меньше DEFAULT_DELAY."""
        pause = self.last_request + self.delay - time.monotonic()
        if pause > 0:
            await asyncio.sleep(pause)
        self.last_request = time.monotonic()


async def rules(http: aiohttp.ClientSession, url: str) -> HostRules:
    parts = urlsplit(url)
    try:
        async with http.get(f"{parts.scheme}://{parts.netloc}/robots.txt") as r:
            # robots.txt нет — ограничений нет
            parsed = parse(await r.text(errors="ignore")) if r.status < 400 else Rules()
    except aiohttp.ClientError as e:
        raise SourceError(f"не удалось прочитать robots.txt: {e}") from e
    return HostRules(rules=parsed, delay=max(parsed.delay or DEFAULT_DELAY, DEFAULT_DELAY))
