"""Запуск фоновых задач сразу, не дожидаясь расписания (на Vercel Hobby оно раз в 15 минут).

Шлём запрос на свой /tasks/tick и не ждём ответа: тик выполнится отдельным вызовом функции.
Локально адреса нет — задачу через несколько секунд заберёт worker.py.
"""

import logging
import os

import aiohttp

from app.sources.base import http_session

log = logging.getLogger(__name__)


def base_url() -> str | None:
    url = os.getenv("PUBLIC_BASE_URL") or os.getenv("VERCEL_PROJECT_PRODUCTION_URL")
    if not url:
        return None
    return url if url.startswith("http") else f"https://{url}"


async def kick_tick() -> bool:
    url, secret = base_url(), os.getenv("CRON_SECRET")
    if not url or not secret:
        return False
    try:
        async with http_session(timeout=aiohttp.ClientTimeout(total=2)) as http:
            await http.post(f"{url}/tasks/tick", headers={"Authorization": f"Bearer {secret}"})
    except (aiohttp.ClientError, TimeoutError):
        # Ответ не нужен: тик продолжает работу и после того, как мы отключились
        pass
    return True
