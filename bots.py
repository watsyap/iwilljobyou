"""Оба бота в режиме опроса — для локальной разработки. На Vercel работает app.py (webhook).

Запуск: .venv/bin/python bots.py
"""

import asyncio
import logging
import signal
import sys

from aiogram import Bot, Dispatcher
from alembic import command
from alembic.config import Config as AlembicConfig

from app.core.config import load_config
from app.core.db import make_engine, make_sessionmaker
from app.factory import bot_tokens, build_dispatcher, make_bot, set_commands

log = logging.getLogger("bots")


def run_migrations() -> None:
    command.upgrade(AlembicConfig("alembic.ini"), "head")


async def main(take_over: bool = False) -> None:
    config = load_config()
    engine = make_engine(config.database_url)
    sessionmaker = make_sessionmaker(engine)

    pairs: list[tuple[Bot, Dispatcher]] = []
    tokens = bot_tokens(config)
    if not config.employer_token:
        log.warning("Токен для employer не задан — этот бот не запущен")
    for kind, token in tokens.items():
        bot = make_bot(token)
        webhook = (await bot.get_webhook_info()).url
        if webhook and not take_over:
            # Опрос и webhook несовместимы: снять webhook — значит выключить бота на Vercel
            await bot.session.close()
            raise SystemExit(
                f"Бот {kind.value} уже работает через webhook ({webhook}).\n"
                "Чтобы забрать его на этот компьютер (бот на Vercel перестанет отвечать), "
                "запусти: .venv/bin/python bots.py --take-over"
            )
        await bot.delete_webhook()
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
    asyncio.run(main(take_over="--take-over" in sys.argv))
