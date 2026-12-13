"""Публикация вакансий работодателей в канал."""

import logging
import re
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.core.config import Config
from app.core.models import Vacancy
from app.core.vacancy_text import full

log = logging.getLogger(__name__)


def apply_url(config: Config, vacancy: Vacancy) -> str:
    """Ссылка «Откликнуться»: открывает вакансию в боте соискателей."""
    return f"https://t.me/{config.seeker_bot_username}?start=vac_{vacancy.id}"


def post_text(vacancy: Vacancy, sphere_title: str | None = None) -> str:
    """Текст поста; тег — по сфере вакансии («#Кухня_и_питание»)."""
    tag = re.sub(r"[^\w]+", "_", sphere_title or "").strip("_")
    text = full(vacancy)
    if tag:
        text += f"\n\n#{escape(tag)}"
    return text


def post_url(config: Config, vacancy: Vacancy) -> str | None:
    if config.channel_url and vacancy.channel_message_id:
        return f"{config.channel_url}/{vacancy.channel_message_id}"
    return None


async def publish(bot: Bot, config: Config, vacancy: Vacancy, sphere_title: str | None = None) -> int | None:
    """Публикует вакансию в канал. Возвращает id сообщения или None, если канал не настроен или недоступен."""
    if not config.channel_id:
        return None
    markup = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="✅ Откликнуться", url=apply_url(config, vacancy))]]
    )
    try:
        message = await bot.send_message(
            config.channel_id, post_text(vacancy, sphere_title), reply_markup=markup, disable_web_page_preview=True
        )
    except TelegramAPIError as e:
        log.warning("Не удалось опубликовать вакансию %s в канал: %s", vacancy.id, e)
        return None
    return message.message_id


async def mark_closed(bot: Bot, config: Config, vacancy: Vacancy, sphere_title: str | None = None) -> None:
    """Помечает пост в канале закрытым и убирает кнопку отклика."""
    if not config.channel_id or not vacancy.channel_message_id:
        return
    try:
        await bot.edit_message_text(
            "🔒 <b>Вакансия закрыта</b>\n\n" + post_text(vacancy, sphere_title),
            chat_id=config.channel_id,
            message_id=vacancy.channel_message_id,
            reply_markup=None,
            disable_web_page_preview=True,
        )
    except TelegramAPIError as e:
        log.info("Пост вакансии %s в канале не изменён: %s", vacancy.id, e)
