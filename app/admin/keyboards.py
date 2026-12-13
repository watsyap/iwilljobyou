from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)


BTN_STATS = "📊 Статистика"
BTN_USERS = "👥 Пользователи"
BTN_SOURCES = "🔌 Источники"
BTN_VACANCIES = "💼 Вакансии"
BTN_MODERATION = "🗂 Модерация"
BTN_BROADCAST = "📣 Рассылка"
BTN_ADMINS = "🛡 Админы"
BTN_SPHERES = "🧭 Сферы"
BTN_EXIT = "🚪 Выйти из админки"
BTN_CANCEL = "❌ Отмена"

CB_BROADCAST_SEND = "admbc:send"
CB_BROADCAST_CANCEL = "admbc:cancel"


class UserAction(CallbackData, prefix="admu"):
    action: str  # open | block | unblock | delete | delete_yes
    tg_id: int


def _reply(rows: list[list[str]]) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=text) for text in row] for row in rows],
        resize_keyboard=True,
    )


def admin_menu(moderation: bool = False) -> ReplyKeyboardMarkup:
    """moderation — кнопка очереди модерации (только в боте работодателей)."""
    rows = [
        [BTN_STATS, BTN_USERS],
        [BTN_SOURCES, BTN_VACANCIES],
        [BTN_SPHERES, BTN_BROADCAST],
        [BTN_ADMINS, BTN_EXIT],
    ]
    if moderation:
        rows.insert(0, [BTN_MODERATION])
    return _reply(rows)


def cancel_menu() -> ReplyKeyboardMarkup:
    return _reply([[BTN_CANCEL]])


def _button(text: str, action: str, tg_id: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=UserAction(action=action, tg_id=tg_id).pack())


def recent_users(users) -> InlineKeyboardMarkup:
    rows = []
    for user in users:
        label = user.full_name or "без имени"
        if user.username:
            label += f" @{user.username}"
        rows.append([_button(label[:60], "open", user.tg_id)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def user_card(user, is_admin_target: bool) -> InlineKeyboardMarkup | None:
    if is_admin_target:
        return None
    rows = []
    if user.is_blocked:
        rows.append([_button("✅ Разблокировать", "unblock", user.tg_id)])
    else:
        rows.append([_button("⛔ Заблокировать", "block", user.tg_id)])
    if user.deleted_at is None:
        rows.append([_button("🗑 Удалить данные", "delete", user.tg_id)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def delete_confirm(tg_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _button("🗑 Да, удалить", "delete_yes", tg_id),
                _button("↩️ Нет", "open", tg_id),
            ]
        ]
    )


def broadcast_confirm() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Отправить", callback_data=CB_BROADCAST_SEND),
                InlineKeyboardButton(text="❌ Отмена", callback_data=CB_BROADCAST_CANCEL),
            ]
        ]
    )

