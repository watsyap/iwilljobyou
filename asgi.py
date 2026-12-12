"""Вход для Vercel: webhook ботов и фоновые задачи по расписанию.

POST /tg/seeker, /tg/employer — апдейты от Telegram (заголовок X-Telegram-Bot-Api-Secret-Token)
POST /tasks/tick             — Vercel Schedule (заголовок Authorization: Bearer CRON_SECRET)
GET  /health                 — проверка, что приложение поднялось

Локально вместо этого работают bots.py и worker.py.
Имя asgi.py, а не app.py: иначе файл конфликтует с пакетом app/
"""

import hmac
import logging
import os
from dataclasses import dataclass

from aiogram import Bot, Dispatcher
from aiogram.types import Update
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.routing import Route

from app.core.config import Config, load_config
from app.core.db import make_engine, make_sessionmaker
from app.core.fsm_storage import DbStorage
from app.core.models import BotKind
from app.factory import bot_tokens, build_dispatcher, make_bot
from app.jobs.tick import Context, run_for

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

# Функция на Hobby живёт до 300 с: берём новые задачи, пока не прошло 200 с, остальное — следующий тик
TICK_BUDGET_SECONDS = 200


@dataclass
class Runtime:
    """Создаётся один раз на экземпляр функции и переиспользуется между вызовами."""

    config: Config
    sessionmaker: async_sessionmaker[AsyncSession]
    bots: dict[BotKind, Bot]
    dispatchers: dict[BotKind, Dispatcher]


_runtime: Runtime | None = None


def runtime() -> Runtime:
    global _runtime
    if _runtime is None:
        config = load_config()
        engine = make_engine(config.database_url, serverless=True)
        sessionmaker = make_sessionmaker(engine)
        storage = DbStorage(sessionmaker)
        tokens = bot_tokens(config)
        _runtime = Runtime(
            config=config,
            sessionmaker=sessionmaker,
            bots={kind: make_bot(token) for kind, token in tokens.items()},
            dispatchers={kind: build_dispatcher(kind, sessionmaker, config, storage) for kind in tokens},
        )
    return _runtime


def _secret_ok(provided: str | None, expected: str | None) -> bool:
    return bool(expected) and hmac.compare_digest(provided or "", expected)


async def telegram_webhook(request: Request) -> Response:
    try:
        kind = BotKind(request.path_params["kind"])
    except ValueError:
        return Response(status_code=404)
    if not _secret_ok(request.headers.get("x-telegram-bot-api-secret-token"), os.getenv("WEBHOOK_SECRET")):
        return Response(status_code=403)
    rt = runtime()
    if kind not in rt.bots:
        return Response(status_code=404)

    bot = rt.bots[kind]
    update = Update.model_validate(await request.json(), context={"bot": bot})
    try:
        # Ждём конца обработки: после ответа Vercel может заморозить функцию
        await rt.dispatchers[kind].feed_update(bot, update)
    except Exception:
        # 200 всё равно: иначе Telegram будет слать этот апдейт снова и снова
        log.exception("Ошибка при обработке апдейта %s в %s", update.update_id, kind.value)
    return Response(status_code=200)


async def tick(request: Request) -> Response:
    auth = request.headers.get("authorization", "").removeprefix("Bearer ")
    if not _secret_ok(auth, os.getenv("CRON_SECRET")):
        return Response(status_code=401)
    rt = runtime()
    ctx = Context(rt.sessionmaker, config=rt.config)
    try:
        done = await run_for(ctx, TICK_BUDGET_SECONDS)
    finally:
        await ctx.close()
    log.info("Тик: выполнено задач %s", done)
    return JSONResponse({"done": done})


async def health(request: Request) -> Response:
    return JSONResponse({"ok": True})


app = Starlette(
    routes=[
        Route("/tg/{kind}", telegram_webhook, methods=["POST"]),
        Route("/tasks/tick", tick, methods=["POST", "GET"]),
        Route("/health", health, methods=["GET"]),
    ]
)
