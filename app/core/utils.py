from datetime import datetime, time
from html import escape
from zoneinfo import ZoneInfo


def fmt_date(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%d.%m.%Y")


def fmt_dt(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%d.%m.%Y %H:%M")


def display_name(full_name: str | None, username: str | None) -> str:
    """Имя и ник для сообщений, уже экранированные под HTML."""
    name = escape(full_name) if full_name else "без имени"
    return f"{name} @{escape(username)}" if username else name


def local_day_start(tz: ZoneInfo, now: datetime) -> datetime:
    """Полночь сегодняшнего дня по часовому поясу сервиса."""
    return datetime.combine(now.astimezone(tz).date(), time.min, tzinfo=tz)
