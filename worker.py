"""Фоновые задачи: сбор источников, разбор вакансий, AI-адаптация CV.

Запуск: .venv/bin/python worker.py
"""

import asyncio
import logging
import os
import signal
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import anthropic
from alembic.config import Config as AlembicConfig
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import database_url
from app.core.db import make_engine, make_sessionmaker
from app.core.models import utcnow
from app.core.repo import kv, tasks
from app.pipeline import collect, dedup, normalize

log = logging.getLogger("worker")

POLL_SECONDS = 5


@dataclass
class Context:
    sessionmaker: async_sessionmaker[AsyncSession]
    normalize_settings: normalize.Settings = field(default_factory=normalize.Settings.from_env)
    _claude: anthropic.AsyncAnthropic | None = None

    @property
    def claude(self) -> anthropic.AsyncAnthropic:
        if self._claude is None:
            if not os.getenv("ANTHROPIC_API_KEY"):
                raise RuntimeError("ANTHROPIC_API_KEY не задан в .env")
            self._claude = anthropic.AsyncAnthropic(max_retries=5)
        return self._claude


Handler = Callable[[Context, dict[str, Any]], Awaitable[None]]


async def handle_ping(ctx: Context, payload: dict[str, Any]) -> None:
    log.info("ping: %s", payload)


async def handle_collect(ctx: Context, payload: dict[str, Any]) -> None:
    async with ctx.sessionmaker() as session:
        await collect.collect_source(session, payload["source_id"])
        await session.commit()


async def handle_normalize(ctx: Context, payload: dict[str, Any]) -> None:
    stats = await normalize.run(ctx.sessionmaker, ctx.claude, ctx.normalize_settings)
    async with ctx.sessionmaker() as session:
        dups = await dedup.run(session)
        # Разбираем пачками: если остались новые посты и пачка прошла, ставим следующую
        if stats.posts and await normalize.pending_count(session):
            await collect.ensure_task(session, collect.NORMALIZE, {})
        await session.commit()
    log.info(
        "Разбор: постов %s (%s), вакансий %s, дублей %s, ошибок %s, отложено %s, старых %s, $%.4f",
        stats.posts, stats.by_type, stats.vacancies, dups["duplicates"], stats.errors,
        stats.deferred, stats.skipped_old, stats.cost_usd,
    )


HANDLERS: dict[str, Handler] = {
    "ping": handle_ping,
    collect.COLLECT: handle_collect,
    collect.NORMALIZE: handle_normalize,
}


async def run_once(ctx: Context) -> bool:
    """Отмечается живым, ставит сборы по расписанию и выполняет одну задачу. Возвращает, была ли задача."""
    async with ctx.sessionmaker() as session:
        await kv.put(session, kv.WORKER_HEARTBEAT, utcnow().isoformat())
        await collect.schedule_due(session)
        task = await tasks.claim_next(session)
        await session.commit()
    if task is None:
        return False

    error = None
    handler = HANDLERS.get(task.kind)
    try:
        if handler is None:
            raise LookupError(f"Нет обработчика для задачи {task.kind!r}")
        await handler(ctx, task.payload)
    except Exception as e:
        log.exception("Задача %s (%s) упала", task.id, task.kind)
        error = repr(e)

    async with ctx.sessionmaker() as session:
        await tasks.finish(session, task.id, error)
        await session.commit()
    return True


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
    engine = make_engine(database_url())
    sessionmaker = make_sessionmaker(engine)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    ctx = Context(sessionmaker)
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
        await engine.dispose()
        log.info("Worker остановлен")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(main())
