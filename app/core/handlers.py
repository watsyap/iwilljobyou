from html import escape
from typing import Awaitable, Callable

from aiogram.types import Message

# Главный экран бота: show_home(message, is_admin)
HomeFn = Callable[[Message, bool], Awaitable[None]]


async def cmd_myid(message: Message) -> None:
    user = message.from_user
    username = f"@{escape(user.username)}" if user.username else "не задан"
    await message.answer(f"Твой Telegram ID: <code>{user.id}</code>\nНик: {username}")
