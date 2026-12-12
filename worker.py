"""Фоновые задачи для локального запуска: сбор источников, разбор вакансий, рассылки.

На Vercel тот же код запускается по расписанию (POST /tasks/tick в app.py).
Запуск: .venv/bin/python worker.py
"""

import asyncio
import logging
import signal

from alembic.config import Config as AlembicConfig
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import load_config
from app.core.db import make_engine, make_sessionmaker
from app.jobs.tick import Context, run_once

log = logging.getLogger("worker")

POLL_SECONDS = 5


async def schema_is_current(engine: AsyncEngine) -> bool:
    head = ScriptDirectory.from_config(AlembicConfig("alembic.ini")).get_current_head()
    async with engine.connect() as conn:
        current = await conn.run_sync(lambda c: MigrationContext.configure(c).get_current_revision())
    return current == head


async def sleep_or_stop(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


async def main() -> None:
    config = load_config()
    engine = make_engine(config.database_url)
    ctx = Context(make_sessionmaker(engine), config=config)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    log.info("Worker запущен")
    try:
        # Миграции запускает bots.py; если он ещё не успел, ждём
        while not stop.is_set() and not await schema_is_current(engine):
            log.info("Схема базы устарела, жду миграций от bots.py")
            await sleep_or_stop(stop, POLL_SECONDS)
        while not stop.is_set():
            if await run_once(ctx):
                continue
            await sleep_or_stop(stop, POLL_SECONDS)
    finally:
        await ctx.close()
        await engine.dispose()
        log.info("Worker остановлен")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(main())
