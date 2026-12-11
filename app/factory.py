from aiogram import Dispatcher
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


def build_dispatcher(
    kind: BotKind, sessionmaker: async_sessionmaker[AsyncSession], config: Config
) -> Dispatcher:
    module = BOT_MODULES[kind]
    dp = Dispatcher(config=config, bot_kind=kind)
    dp.update.outer_middleware(UserMiddleware(sessionmaker, config, kind))
    # Админка раньше бота: у бота в конце хендлер на любое сообщение
    dp.include_routers(make_admin_router(kind, module.show_home), module.make_router())
    return dp
