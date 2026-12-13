from html import escape
from typing import Awaitable, Callable

from aiogram import F
from aiogram.types import Message

from app.core import moderation

# Главный экран бота: show_home(message, is_admin)
HomeFn = Callable[[Message, bool], Awaitable[None]]


async def cmd_myid(message: Message) -> None:
    user = message.from_user
    username = f"@{escape(user.username)}" if user.username else "не задан"
    await message.answer(f"Твой Telegram ID: <code>{user.id}</code>\nНик: {username}")


# Сообщение с матом в любом состоянии: отвечаем и не сохраняем; состояние остаётся — можно переписать
PROFANE = F.text.func(moderation.has_profanity)


async def profanity_reply(message: Message) -> None:
    await message.answer(moderation.REPLY)
