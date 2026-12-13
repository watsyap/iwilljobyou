"""Контакты соискателя для работодателей: Telegram, email, телефон с мессенджерами, другие.

Одно место для текста и кнопок — их видят и сам соискатель, и работодатель в карточке отклика.
"""

import re
from html import escape

from aiogram.types import InlineKeyboardButton

from app.core.models import Seeker

APPS = {"whatsapp": "WhatsApp", "max": "MAX", "viber": "Viber"}
MAX_OTHER = 3
LABEL_MAX = 20
VALUE_MAX = 100


def normalize_phone(text: str) -> str | None:
    """+79991234567 из «8 999 123-45-67», «+995 555 12 34 56» и т. п.; None — не похоже на номер."""
    text = text.strip()
    if re.search(r"[^\d\s()+\-.]", text):
        return None
    digits = re.sub(r"\D", "", text)
    if len(digits) == 11 and digits.startswith("8") and not text.startswith("+"):
        digits = "7" + digits[1:]
    return f"+{digits}" if 10 <= len(digits) <= 15 else None


def parse_other(text: str) -> tuple[str, str] | None:
    """«VK vk.com/ivan», «Instagram: @ivan», «Signal — +7…» → (название, контакт)."""
    parts = re.split(r"\s*[:—–]\s*|\s+", text.strip(), maxsplit=1)
    if len(parts) != 2:
        return None
    label, value = parts[0].strip(), parts[1].strip()
    if not label or not value or len(label) > LABEL_MAX or len(value) > VALUE_MAX:
        return None
    return label, value


def telegram(seeker: Seeker) -> str | None:
    return seeker.contact_telegram or (f"@{seeker.username}" if seeker.username else None)


def phone_line(seeker: Seeker) -> str | None:
    if not seeker.phone:
        return None
    apps = [APPS[a] for a in APPS if a in (seeker.phone_apps or [])]
    return seeker.phone + (f" ({', '.join(apps)})" if apps else "")


def lines(seeker: Seeker, with_username: bool = True) -> list[tuple[str, str]]:
    """(название, значение) без экранирования. with_username=False — только то, что человек указал сам."""
    result = []
    handle = telegram(seeker) if with_username else seeker.contact_telegram
    if handle:
        result.append(("Telegram", handle))
    if seeker.email:
        result.append(("Email", seeker.email))
    if seeker.phone:
        result.append(("Телефон", phone_line(seeker)))
    for item in seeker.other_contacts or []:
        result.append((item["label"], item["value"]))
    return result


def html_lines(seeker: Seeker, with_username: bool = True) -> list[str]:
    return [f"{escape(label)}: {escape(value)}" for label, value in lines(seeker, with_username)]


def summary(seeker: Seeker) -> str:
    """Одной строкой для списков: «@ivan, ivan@mail.ru, +7… (WhatsApp)»."""
    return ", ".join(value for _, value in lines(seeker))


def has_any(seeker: Seeker) -> bool:
    return bool(lines(seeker))


def buttons(seeker: Seeker) -> list[InlineKeyboardButton]:
    """Кнопки-ссылки для работодателя. viber:// и tel: Telegram в кнопках не принимает — они остаются текстом."""
    result = []
    handle = (telegram(seeker) or "").lstrip("@")
    if handle:
        result.append(InlineKeyboardButton(text="💬 Написать в Telegram", url=f"https://t.me/{handle}"))
    if seeker.phone and "whatsapp" in (seeker.phone_apps or []):
        result.append(InlineKeyboardButton(text="🟢 WhatsApp", url=f"https://wa.me/{seeker.phone.lstrip('+')}"))
    return result
