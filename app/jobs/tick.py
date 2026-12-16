"""Фоновые задачи. Один и тот же код крутит локальный worker.py и «тик» по расписанию на Vercel."""

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Awaitable, Callable

import anthropic
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Config
from app.core.models import MODEL_BY_KIND, BotKind, utcnow
from app.core.repo import employer as employer_repo
from app.core.repo import kv, tasks, users
from app.factory import bot_tokens, make_bot
from app.jobs import cv, digest, employer
from app.pipeline import collect, credit, dedup, normalize

log = logging.getLogger(__name__)

BROADCAST = tasks.BROADCAST
BROADCAST_BATCH = 200
# Лимит Telegram — около 30 сообщений в секунду
BROADCAST_PAUSE_SECONDS = 0.05
# Задача дольше этого считается оборванной (функция Vercel живёт до 5 минут)
STALE_TASK = timedelta(minutes=15)


@dataclass
class Context:
    sessionmaker: async_sessionmaker[AsyncSession]
    config: Config | None = None
    normalize_settings: normalize.Settings = field(default_factory=normalize.Settings.from_env)
    _claude: anthropic.AsyncAnthropic | None = None
    _bots: dict[BotKind, Bot] = field(default_factory=dict)

    @property
    def claude(self) -> anthropic.AsyncAnthropic:
        if self._claude is None:
            if not os.getenv("ANTHROPIC_API_KEY"):
                raise RuntimeError("ANTHROPIC_API_KEY не задан")
            self._claude = anthropic.AsyncAnthropic(max_retries=5)
        return self._claude

    def bot(self, kind: BotKind) -> Bot:
        if kind not in self._bots:
            if self.config is None:
                raise RuntimeError("Для отправки сообщений нужен Config")
            token = bot_tokens(self.config).get(kind)
            if not token:
                raise RuntimeError(f"Токен для {kind.value} не задан")
            self._bots[kind] = make_bot(token)
        return self._bots[kind]

    async def close(self) -> None:
        for bot in self._bots.values():
            await bot.session.close()
        self._bots.clear()


Handler = Callable[[Context, dict[str, Any]], Awaitable[bool | None]]


async def handle_ping(ctx: Context, payload: dict[str, Any]) -> None:
    log.info("ping: %s", payload)


async def handle_collect(ctx: Context, payload: dict[str, Any]) -> None:
    async with ctx.sessionmaker() as session:
        await collect.collect_source(session, payload["source_id"])
        await session.commit()


async def notify_credit(ctx: Context, event: str) -> None:
    if not ctx.config:
        return
    message = (
        "⚠️ Недостаточно средств на балансе Claude API. Сбор вакансий продолжается. "
        "Разбор приостановлен. После пополнения бот проверит доступ на одной записи "
        "при очередном запуске проверки (интервал 30 мин)."
        if event == credit.PAUSED else
        "✅ Claude API снова отвечает. Разбор вакансий возобновлён с учётом дневного лимита."
    )
    for admin_id in ctx.config.admin_ids:
        try:
            await ctx.bot(BotKind.SEEKER).send_message(admin_id, message)
        except (TelegramAPIError, RuntimeError, TimeoutError):
            log.warning("Не удалось уведомить администратора %s о балансе API", admin_id)


async def handle_normalize(ctx: Context, payload: dict[str, Any]) -> bool:
    stats = await normalize.run(ctx.sessionmaker, ctx.claude, ctx.normalize_settings)
    if stats.credit_event:
        await notify_credit(ctx, stats.credit_event)
    if stats.paused and not stats.posts:
        return False
    async with ctx.sessionmaker() as session:
        dups = await dedup.run(session)
        await session.commit()
    log.info(
        "Разбор: постов %s (%s), вакансий %s, дублей %s, ошибок %s, отложено %s, старых %s, $%.4f",
        stats.posts, stats.by_type, stats.vacancies, dups["duplicates"], stats.errors,
        stats.deferred, stats.skipped_old, stats.cost_usd,
    )
    return not stats.paused and bool(stats.posts or stats.errors)


async def handle_digest(ctx: Context, payload: dict[str, Any]) -> None:
    async with ctx.sessionmaker() as session:
        count = await digest.send_digest(session, ctx.bot(BotKind.SEEKER), ctx.config, payload["seeker_id"])
    log.info("Подборка для %s: %s вакансий", payload["seeker_id"], count)


async def handle_tailor(ctx: Context, payload: dict[str, Any]) -> None:
    async with ctx.sessionmaker() as session:
        await cv.run(session, ctx.bot(BotKind.SEEKER), ctx.claude, payload["job_id"])


async def handle_deliver(ctx: Context, payload: dict[str, Any]) -> None:
    async with ctx.sessionmaker() as session:
        await employer.deliver(
            session, ctx.bot(BotKind.SEEKER), ctx.bot(BotKind.EMPLOYER), payload["application_id"]
        )


async def handle_broadcast(ctx: Context, payload: dict[str, Any]) -> None:
    """Рассылка порциями: следующая порция — отдельная задача, чтобы не упереться в лимит времени."""
    kind = BotKind(payload["bot_kind"])
    bot = ctx.bot(kind)
    async with ctx.sessionmaker() as session:
        ids = await users.broadcast_batch(session, MODEL_BY_KIND[kind], payload.get("after_id", 0), BROADCAST_BATCH)

    sent, failed = payload.get("sent", 0), payload.get("failed", 0)
    for user_id in ids:
        try:
            await bot.copy_message(user_id, payload["chat_id"], payload["message_id"])
            sent += 1
        except TelegramAPIError as e:
            failed += 1
            log.info("Рассылка: не доставлено %s: %s", user_id, e)
        await asyncio.sleep(BROADCAST_PAUSE_SECONDS)

    if len(ids) == BROADCAST_BATCH:
        async with ctx.sessionmaker() as session:
            await tasks.enqueue(session, BROADCAST, {**payload, "after_id": ids[-1], "sent": sent, "failed": failed})
            await session.commit()
        return
    await bot.send_message(
        payload["admin_id"], f"✅ Рассылка завершена.\nДоставлено: {sent}\nНе доставлено: {failed}"
    )


HANDLERS: dict[str, Handler] = {
    "ping": handle_ping,
    collect.COLLECT: handle_collect,
    collect.NORMALIZE: handle_normalize,
    BROADCAST: handle_broadcast,
    digest.DIGEST: handle_digest,
    cv.TAILOR: handle_tailor,
    employer.DELIVER: handle_deliver,
}


async def run_once(ctx: Context) -> bool:
    """Отмечается живым, ставит сборы по расписанию и выполняет одну задачу. Возвращает, была ли задача."""
    async with ctx.sessionmaker() as session:
        await kv.put(session, kv.WORKER_HEARTBEAT, utcnow().isoformat())
        await tasks.requeue_stale(session, STALE_TASK)
        if await credit.prepare(session, normalize.MAX_POST_AGE_DAYS):
            await collect.ensure_task(session, collect.NORMALIZE, {})
        await collect.schedule_due(session)
        await employer_repo.expire(session)
        if ctx.config is not None:
            await digest.schedule_digests(session, ctx.config)
        task = await tasks.claim_next(session)
        await session.commit()
    if task is None:
        return False

    error = None
    progressed = False
    handler = HANDLERS.get(task.kind)
    try:
        if handler is None:
            raise LookupError(f"Нет обработчика для задачи {task.kind!r}")
        progressed = await handler(ctx, task.payload)
    except Exception as e:
        log.exception("Задача %s (%s) упала", task.id, task.kind)
        error = repr(e)

    async with ctx.sessionmaker() as session:
        await tasks.finish(session, task.id, error)
        # До finish текущая задача сама блокирует продолжение в ensure_task.
        if task.kind == collect.NORMALIZE and progressed and await normalize.pending_count(session):
            await collect.ensure_task(session, collect.NORMALIZE, {})
        await session.commit()
    return True


async def run_for(ctx: Context, budget_seconds: float) -> int:
    """Выполняет задачи, пока они есть и не вышло время. Возвращает, сколько выполнено.

    Бюджет проверяется перед каждой задачей, поэтому оставляйте запас под самую долгую задачу.
    """
    started = time.monotonic()
    done = 0
    while time.monotonic() - started < budget_seconds:
        if not await run_once(ctx):
            break
        done += 1
    return done
