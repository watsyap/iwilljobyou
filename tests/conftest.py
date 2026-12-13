"""Боты без Telegram: апдейты подаются в Dispatcher напрямую, запросы бота перехватываются."""

import itertools
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from aiogram import Bot
from aiogram.methods import SendMessage, TelegramMethod
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from sqlalchemy.pool import StaticPool

from app.core.config import Config
from app.core.db import Base, make_engine, make_sessionmaker
from app.core.models import BotKind
from app.core.security import hash_password
from app.factory import build_dispatcher

PASSWORD = "correct horse battery"
# Личный пароль второго админа; первый входит по общему PASSWORD
PASSWORD2 = "second admin secret"
ADMIN = User(id=100, is_bot=False, first_name="Admin", username="boss")
ADMIN2 = User(id=101, is_bot=False, first_name="Admin2")
ALICE = User(id=200, is_bot=False, first_name="Alice", username="alice")
BOB = User(id=300, is_bot=False, first_name="Bob")

TOKENS = {BotKind.SEEKER: "111:seeker", BotKind.EMPLOYER: "222:employer"}
CHANNEL = "@test_jobs"


class FakeBot(Bot):
    def __init__(self, token: str) -> None:
        super().__init__(token)
        self.sent: list[TelegramMethod] = []
        self._message_ids = itertools.count(1000)

    async def __call__(self, method, request_timeout=None):
        self.sent.append(method)
        if isinstance(method, SendMessage):
            # Публикация в канал запоминает id поста — отдаём настоящее сообщение
            return Message(
                message_id=next(self._message_ids),
                date=datetime.now(),
                chat=Chat(id=0, type="channel"),
                text=method.text,
            )
        return True


class Harness:
    def __init__(self, config: Config, sessionmaker) -> None:
        self.config = config
        self.sessionmaker = sessionmaker
        self.bots = {kind: FakeBot(token) for kind, token in TOKENS.items()}
        self.dps = {kind: build_dispatcher(kind, sessionmaker, config) for kind in TOKENS}
        self._ids = itertools.count(1)

    async def _feed(self, kind: BotKind, update: Update) -> list[TelegramMethod]:
        bot = self.bots[kind]
        bot.sent.clear()
        await self.dps[kind].feed_update(bot, update)
        return list(bot.sent)

    def _message(self, user: User, text: str | None = None, **extra) -> Message:
        return Message(
            message_id=next(self._ids),
            date=datetime.now(),
            chat=Chat(id=user.id, type="private"),
            from_user=user,
            text=text,
            **extra,
        )

    async def say(self, user: User, text: str, kind: BotKind = BotKind.SEEKER, **extra):
        msg = self._message(user, text, **extra)
        return await self._feed(kind, Update(update_id=next(self._ids), message=msg))

    async def click(self, user: User, data: str, kind: BotKind = BotKind.SEEKER):
        query = CallbackQuery(
            id=str(next(self._ids)),
            from_user=user,
            chat_instance="test",
            data=data,
            message=self._message(user, "карточка"),
        )
        return await self._feed(kind, Update(update_id=next(self._ids), callback_query=query))


def texts(methods) -> list[str]:
    return [getattr(m, "text", None) or "" for m in methods]


def joined(methods) -> str:
    return "\n".join(texts(methods))


def reply_buttons(methods) -> list[str]:
    for m in methods:
        markup = getattr(m, "reply_markup", None)
        if markup is not None and hasattr(markup, "keyboard"):
            return [b.text for row in markup.keyboard for b in row]
    return []


def _test_engine():
    """По умолчанию SQLite в памяти. TEST_DATABASE_URL=postgresql://… — те же тесты на Postgres."""
    url = os.getenv("TEST_DATABASE_URL")
    if url:
        return make_engine(url, serverless=True)
    return make_engine("sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)


@pytest.fixture
async def harness():
    engine = _test_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    config = Config(
        seeker_token=TOKENS[BotKind.SEEKER],
        employer_token=TOKENS[BotKind.EMPLOYER],
        admin_ids=frozenset({ADMIN.id, ADMIN2.id}),
        admin_password_hash=hash_password(PASSWORD),
        admin_password_hashes={ADMIN2.id: hash_password(PASSWORD2)},
        trial_days=3,
        database_url="sqlite+aiosqlite://",
        tz=ZoneInfo("Europe/Moscow"),
        channel_id=CHANNEL,
    )
    yield Harness(config, make_sessionmaker(engine))
    await engine.dispose()
