"""Оба бота: соискателей и работодателей. Запуск: .venv/bin/python bots.py"""

import asyncio
import logging
import signal

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault
from alembic import command
from alembic.config import Config as AlembicConfig

from app.core.config import Config, load_config
from app.core.db import make_engine, make_sessionmaker
from app.core.models import BotKind
from app.factory import build_dispatcher

log = logging.getLogger("bots")

USER_COMMANDS = [
    BotCommand(command="start", description="Главное меню"),
    BotCommand(command="myid", description="Мой Telegram ID"),
]
ADMIN_COMMANDS = USER_COMMANDS + [
    BotCommand(command="admin", description="Войти в админку"),
    BotCommand(command="exit", description="Выйти из админки"),
]


def run_migrations() -> None:
    command.upgrade(AlembicConfig("alembic.ini"), "head")


async def set_commands(bot: Bot, config: Config) -> None:
    await bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeDefault())
    for admin_id in config.admin_ids:
        try:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=admin_id))
        except TelegramAPIError:
            # Админ ещё не открывал этот бот — команды появятся после следующего запуска
            pass


async def main() -> None:
    config = load_config()
    engine = make_engine(config.database_url)
    sessionmaker = make_sessionmaker(engine)

    tokens = {BotKind.SEEKER: config.seeker_token, BotKind.EMPLOYER: config.employer_token}
    pairs: list[tuple[Bot, Dispatcher]] = []
    for kind, token in tokens.items():
        if not token:
            log.warning("Токен для %s не задан — этот бот не запущен", kind.value)
            continue
        bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        await set_commands(bot, config)
        pairs.append((bot, build_dispatcher(kind, sessionmaker, config)))

    # Сигналы ловим сами: у каждого Dispatcher свой обработчик, и второй затёр бы первый
    loop = asyncio.get_running_loop()

    def stop() -> None:
        for _, dp in pairs:
            loop.create_task(_stop(dp))

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop)

    try:
        await asyncio.gather(*(dp.start_polling(bot, handle_signals=False) for bot, dp in pairs))
    finally:
        await engine.dispose()


async def _stop(dp: Dispatcher) -> None:
    try:
        await dp.stop_polling()
    except RuntimeError:
        pass


if __name__ == "__main__":
    run_migrations()
    # force: Alembic при миграции перенастраивает логи под себя
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True
    )
    asyncio.run(main())
