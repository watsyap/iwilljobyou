"""Как вакансия выглядит в сообщениях бота."""

from html import escape

from app.core.models import Vacancy

CATEGORY_TITLES = {
    "it": "IT",
    "design": "Дизайн",
    "marketing": "Маркетинг",
    "sales": "Продажи",
    "support": "Поддержка",
    "finance": "Финансы",
    "hr": "HR",
    "admin": "Офис и администрирование",
    "management": "Руководство",
    "logistics": "Логистика",
    "production": "Производство",
    "construction": "Строительство",
    "healthcare": "Медицина",
    "education": "Образование",
    "hospitality": "HoReCa и туризм",
    "retail": "Торговля",
    "legal": "Юристы",
    "media": "Медиа и тексты",
    "other": "Другое",
}

SCHEDULE_TITLES = {"shift": "Посменно", "rotation": "Вахта", "daily": "Ежедневно"}

PERIODS = {"month": "/мес", "year": "/год", "hour": "/час", "project": " за проект"}


def _money(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def salary_text(v: Vacancy) -> str | None:
    if not v.salary_min and not v.salary_max:
        return None
    if v.salary_min and v.salary_max and v.salary_min != v.salary_max:
        amount = f"{_money(v.salary_min)}–{_money(v.salary_max)}"
    elif v.salary_min:
        amount = f"от {_money(v.salary_min)}"
    else:
        amount = f"до {_money(v.salary_max)}"
    return f"{amount} {v.salary_currency or ''}".strip() + PERIODS.get(v.salary_period, "")


def place_text(v: Vacancy) -> str | None:
    if v.work_format == "remote":
        return "удалённо"
    place = v.city or v.country
    if v.work_format == "hybrid":
        return f"{place}, гибрид" if place else "гибрид"
    return place


def short(v: Vacancy) -> str:
    """Одна вакансия в 2–3 строки для списков."""
    head = f"<b>{escape(v.title)}</b>"
    if v.company:
        head += f" — {escape(v.company)}"
    details = [x for x in (place_text(v), salary_text(v)) if x]
    lines = [head]
    if details:
        lines.append(escape(" · ".join(details)))
    link = v.url or (v.apply_urls[0] if v.apply_urls else None)
    if link:
        lines.append(f'<a href="{escape(link, quote=True)}">Открыть вакансию</a>')
    return "\n".join(lines)


def _link(url: str, text: str) -> str:
    return f'<a href="{escape(url, quote=True)}">{escape(text)}</a>'


def full(v: Vacancy) -> str:
    """Карточка для ленты соискателя."""
    lines = [f"💼 <b>{escape(v.title)}</b>"]
    if v.company:
        lines.append(f"🏢 {escape(v.company)}")
    place, salary = place_text(v), salary_text(v)
    if place:
        lines.append(f"📍 {escape(place)}")
    if salary:
        lines.append(f"💰 {escape(salary)}")
    if v.schedule in SCHEDULE_TITLES:
        lines.append(f"🕒 {SCHEDULE_TITLES[v.schedule]}")
    if v.requirements:
        lines.append(f"\n<b>Требования:</b> {escape(v.requirements)}")
    if v.responsibilities:
        lines.append(f"<b>Задачи:</b> {escape(v.responsibilities)}")
    if v.perks:
        lines.append(f"<b>Условия:</b> {escape(v.perks)}")
    if v.url:
        lines.append("\n" + _link(v.url, "Оригинал вакансии"))
    return "\n".join(lines)


def how_to_apply(v: Vacancy) -> str:
    """Куда писать: вакансии из внешних источников бот отправить сам не может."""
    lines = []
    for url in v.apply_urls or []:
        lines.append("🔗 " + _link(url, url if len(url) < 50 else "Страница отклика"))
    for email in v.emails or []:
        lines.append(f"✉️ {escape(email)}")
    for tg in v.telegram_contacts or []:
        handle = tg.removeprefix("https://").removeprefix("t.me/").lstrip("@")
        lines.append("💬 " + _link(f"https://t.me/{handle}", f"@{handle}"))
    if not lines and v.url:
        lines.append("🔗 " + _link(v.url, "Откликнуться на странице вакансии"))
    return "\n".join(lines)
