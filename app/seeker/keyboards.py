"""Кнопки бота соискателя: общие для основного меню, фильтров и подборки."""

from aiogram.enums import ButtonStyle
from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

BTN_PROFILE = "👤 Мой профиль"
BTN_VACANCIES = "💼 Вакансии"
BTN_FILTERS = "⚙️ Фильтры"
BTN_CV = "📄 Моё CV"
BTN_CONTACTS = "✉️ Контакты"
BTN_APPLICATIONS = "📨 Мои отклики"
BTN_ABOUT = "ℹ️ О боте"
BTN_CANCEL = "❌ Отмена"


class SeekerCb(CallbackData, prefix="sk"):
    action: str
    id: int = 0


def btn(text: str, action: str, id: int = 0, style: ButtonStyle | None = None) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=SeekerCb(action=action, id=id).pack(), style=style)


def inline(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def user_menu() -> ReplyKeyboardMarkup:
    rows = [
        [BTN_VACANCIES, BTN_APPLICATIONS],
        [BTN_FILTERS, BTN_CV],
        [BTN_CONTACTS, BTN_PROFILE],
        [BTN_ABOUT],
    ]
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t) for t in row] for row in rows], resize_keyboard=True
    )


def cancel_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BTN_CANCEL)]], resize_keyboard=True)


def vacancy_markup(vacancy_id: int, applied: bool = False) -> InlineKeyboardMarkup:
    """Кнопки под карточкой вакансии в ленте и подборке."""
    first = btn("✓ Отклик сохранён", "noop") if applied else btn("✅ Откликнуться", "apply", vacancy_id)
    return inline([first], [btn("✨ CV и письмо под вакансию", "tailor", vacancy_id)])
