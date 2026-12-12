from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.storage.base import BaseStorage
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.admin.router import make_admin_router
from app.core.config import Config
from app.core.middlewares import UserMiddleware
from app.core.models import BotKind
from app.employer import handlers as employer
from app.seeker import handlers as seeker

BOT_MODULES = {
    BotKind.SEEKER: seeker,
    BotKind.EMPLOYER: employer,
}

USER_COMMANDS = [
    BotCommand(command="start", description="Главное меню"),
    BotCommand(command="myid", description="Мой Telegram ID"),
]
ADMIN_COMMANDS = USER_COMMANDS + [
    BotCommand(command="admin", description="Войти в админку"),
    BotCommand(command="exit", description="Выйти из админки"),
]


def bot_tokens(config: Config) -> dict[BotKind, str]:
    """Боты, у которых задан токен."""
    tokens = {BotKind.SEEKER: config.seeker_token, BotKind.EMPLOYER: config.employer_token}
    return {kind: token for kind, token in tokens.items() if token}


def make_bot(token: str) -> Bot:
    return Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


def build_dispatcher(
    kind: BotKind,
    sessionmaker: async_sessionmaker[AsyncSession],
    config: Config,
    storage: BaseStorage | None = None,
) -> Dispatcher:
    """storage: None — состояния в памяти (локально); на Vercel — DbStorage."""
    module = BOT_MODULES[kind]
    dp = Dispatcher(storage=storage, config=config, bot_kind=kind, sessionmaker=sessionmaker)
    dp.update.outer_middleware(UserMiddleware(sessionmaker, config, kind))
    # Админка раньше бота: у бота в конце хендлер на любое сообщение
    dp.include_routers(make_admin_router(kind, module.show_home), module.make_router())
    return dp


async def set_commands(bot: Bot, config: Config) -> None:
    await bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeDefault())
    for admin_id in config.admin_ids:
        try:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=admin_id))
        except TelegramAPIError:
            # Админ ещё не открывал этот бот — команды появятся после следующей настройки
            pass
