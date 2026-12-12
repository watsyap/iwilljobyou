"""Переключает ботов на webhook (Vercel) или обратно, показывает состояние.

    .venv/bin/python -m app.tools.set_webhook https://iwilljobyou.vercel.app   webhook + команды ботов
    .venv/bin/python -m app.tools.set_webhook --info                           куда сейчас идут апдейты
    .venv/bin/python -m app.tools.set_webhook --delete                         снять webhook (для bots.py)

WEBHOOK_SECRET в .env должен совпадать с переменной в проекте Vercel.
"""

import asyncio
import os
import sys

from app.core.config import load_config
from app.factory import bot_tokens, build_dispatcher, make_bot, set_commands


async def main(argv: list[str]) -> int:
    config = load_config()
    tokens = bot_tokens(config)
    if not argv:
        print(__doc__)
        return 1

    for kind, token in tokens.items():
        bot = make_bot(token)
        try:
            if argv[0] == "--info":
                info = await bot.get_webhook_info()
                print(
                    f"{kind.value}: url={info.url or '— (опрос, bots.py)'} "
                    f"ждут={info.pending_update_count} ошибка={info.last_error_message or '—'}"
                )
            elif argv[0] == "--delete":
                await bot.delete_webhook()
                print(f"{kind.value}: webhook снят")
            else:
                secret = os.getenv("WEBHOOK_SECRET", "")
                if len(secret) < 16:
                    print("WEBHOOK_SECRET в .env не задан или короче 16 символов")
                    return 1
                url = f"{argv[0].rstrip('/')}/tg/{kind.value}"
                # Только те типы апдейтов, которые бот обрабатывает
                allowed = build_dispatcher(kind, None, config).resolve_used_update_types()
                await bot.set_webhook(url, secret_token=secret, allowed_updates=allowed)
                await set_commands(bot, config)
                print(f"{kind.value}: webhook → {url}")
        finally:
            await bot.session.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
