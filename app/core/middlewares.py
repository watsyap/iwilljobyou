from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.filters import Filter
from aiogram.types import TelegramObject, Update, User
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Config
from app.core.models import MODEL_BY_KIND, BotKind
from app.core.repo import admin_sessions, users

BLOCKED_TEXT = "⛔ Доступ ограничен. Если это ошибка, напиши в поддержку."


class UserMiddleware(BaseMiddleware):
    """Открывает сессию БД на апдейт, сохраняет пользователя и решает, кто он.

    В хендлеры попадают: session, db_user, user_model, bot_kind,
    admin_candidate (ID есть в ADMIN_IDS) и is_admin (кандидат с активной сессией).
    """

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], config: Config, kind: BotKind):
        self.sessionmaker = sessionmaker
        self.config = config
        self.kind = kind
        self.model = MODEL_BY_KIND[kind]

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_user: User | None = data.get("event_from_user")
        if tg_user is None:
            return await handler(event, data)

        async with self.sessionmaker() as session:
            db_user = await users.touch(session, self.model, tg_user, self.config.trial_days)
            candidate = tg_user.id in self.config.admin_ids
            is_admin = candidate and await admin_sessions.is_active(session, tg_user.id, self.kind)
            # Коммитим сразу, чтобы не держать блокировку записи SQLite, пока работает хендлер
            await session.commit()

            if db_user.is_blocked and not candidate:
                await _deny(event)
                return None

            data.update(
                session=session,
                db_user=db_user,
                user_model=self.model,
                bot_kind=self.kind,
                admin_candidate=candidate,
                is_admin=is_admin,
            )
            result = await handler(event, data)
            await session.commit()
            return result


async def _deny(event: TelegramObject) -> None:
    if not isinstance(event, Update):
        return
    if event.message:
        await event.message.answer(BLOCKED_TEXT)
    elif event.callback_query:
        await event.callback_query.answer(BLOCKED_TEXT, show_alert=True)


class AdminCandidate(Filter):
    """ID есть в ADMIN_IDS, вход в админку ещё может быть не выполнен."""

    async def __call__(self, event: TelegramObject, admin_candidate: bool = False) -> bool:
        return admin_candidate


class IsAdmin(Filter):
    """Админ, который вошёл по паролю и чья сессия не истекла."""

    async def __call__(self, event: TelegramObject, is_admin: bool = False) -> bool:
        return is_admin
