from datetime import datetime

from aiogram.types import Message

from app.admin import keyboards as kb
from app.core.config import Config
from app.core.models import BotKind, Seeker, utcnow
from app.core.utils import display_name, fmt_date, fmt_dt

BOT_TITLES = {
    BotKind.SEEKER: "бот соискателей",
    BotKind.EMPLOYER: "бот работодателей",
}

USERS_TITLES = {
    BotKind.SEEKER: "Соискатели",
    BotKind.EMPLOYER: "Работодатели",
}


async def send_admin_menu(message: Message, kind: BotKind) -> None:
    await message.answer(
        f"🛠 Админка · {BOT_TITLES[kind]}", reply_markup=kb.admin_menu(kind == BotKind.EMPLOYER)
    )


def user_card_text(user, config: Config) -> str:
    lines = [
        f"👤 <b>{display_name(user.full_name, user.username)}</b>",
        f"ID: <code>{user.tg_id}</code>",
        f"Регистрация: {fmt_date(user.created_at, config.tz)}",
        f"Последняя активность: {fmt_dt(user.last_seen_at, config.tz)}",
    ]
    if isinstance(user, Seeker):
        if user.trial_until > utcnow():
            lines.append(f"Пробный период: до {fmt_dt(user.trial_until, config.tz)}")
        else:
            lines.append("Пробный период: закончился")
    if user.tg_id in config.admin_ids:
        lines.append("Роль: 🛡 админ")
    if user.deleted_at:
        lines.append(f"Статус: 🗑 данные удалены {fmt_date(user.deleted_at, config.tz)}")
    elif user.is_blocked:
        lines.append(f"Статус: ⛔ заблокирован {fmt_date(user.blocked_at, config.tz)}")
    else:
        lines.append("Статус: ✅ активен")
    return "\n".join(lines)


def worker_status(last_seen: datetime | None, config: Config) -> str:
    if last_seen is None:
        return "⚪️ ещё не запускался"
    age = (utcnow() - last_seen).total_seconds()
    # Локальный worker отмечается каждые 5 с, тик на Vercel — раз в tick_interval_minutes
    allowed = 2 * config.tick_interval_minutes * 60 if config.tick_interval_minutes else 30
    if age < allowed:
        return "🟢 работает"
    return f"🔴 не отвечает (последний сигнал {fmt_dt(last_seen, config.tz)})"
