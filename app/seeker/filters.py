"""Фильтры соискателя: анкета при первом /start и меню «⚙️ Фильтры».

Анкета: сфера → формат → город (если не только удалёнка) → зарплата → время подборки.
Уровень и ключевые слова настраиваются в меню. Каждый шаг можно пропустить.
"""

import logging
import re
from html import escape

from aiogram import F, Router
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.core.config import Config
from app.core.models import Seeker, utcnow
from app.core.vacancy_text import CATEGORY_TITLES
from app.seeker.keyboards import BTN_FILTERS, user_menu

log = logging.getLogger(__name__)

FORMAT_TITLES = {"remote": "Удалёнка", "office": "Офис", "hybrid": "Гибрид"}
LEVEL_TITLES = {
    "intern": "Стажёр",
    "junior": "Junior",
    "middle": "Middle",
    "senior": "Senior",
    "lead": "Lead",
    "head": "Руководитель",
}
CITY_PRESETS = ["Москва", "Санкт-Петербург", "Тбилиси"]
DIGEST_HOURS = [8, 10, 12, 18, 21]
MAX_KEYWORDS = 10
CURRENCIES = [
    (r"\$|usd|долл", "USD"),
    (r"€|eur|евро", "EUR"),
    (r"₾|gel|лари", "GEL"),
    (r"₸|kzt|тенге", "KZT"),
    (r"₽|rub|руб", "RUB"),
]

WIZARD = ["categories", "formats", "city", "salary", "hour"]
TOGGLE_OPTIONS = {"categories": CATEGORY_TITLES, "formats": FORMAT_TITLES, "levels": LEVEL_TITLES}
# Шаг анкеты → поле соискателя
TOGGLE_FIELDS = {"categories": "categories", "formats": "work_formats", "levels": "seniorities"}


class FilterCb(CallbackData, prefix="flt"):
    action: str
    value: str = ""


class FilterSetup(StatesGroup):
    categories = State()
    formats = State()
    city = State()
    salary = State()
    levels = State()
    keywords = State()
    hour = State()


def _btn(text: str, action: str, value: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=FilterCb(action=action, value=value).pack())


def _rows(buttons: list[InlineKeyboardButton], columns: int = 2) -> list[list[InlineKeyboardButton]]:
    return [buttons[i:i + columns] for i in range(0, len(buttons), columns)]


def parse_salary(text: str) -> tuple[int, str] | None:
    """«150 000», «150к», «$2000», «3000 eur» → (сумма, валюта). Без валюты — рубли."""
    t = text.casefold().replace(" ", "").replace(" ", "")
    m = re.search(r"(\d+(?:[.,]\d+)?)(к|k|тыс)?", t)
    if not m:
        return None
    amount = float(m.group(1).replace(",", "."))
    if m.group(2):
        amount *= 1000
    if amount <= 0:
        return None
    currency = next((code for pattern, code in CURRENCIES if re.search(pattern, t)), "RUB")
    return int(amount), currency


def parse_keywords(text: str) -> list[str]:
    words = [w.strip() for w in re.split(r"[,;\n]", text)]
    return [w[:40] for w in words if w][:MAX_KEYWORDS]


def _tz_label(config: Config) -> str:
    return "по Москве" if config.tz.key == "Europe/Moscow" else config.tz.key


def _titles(values: list[str] | None, titles: dict[str, str]) -> str | None:
    return ", ".join(titles.get(v, v) for v in values) if values else None


def filters_text(seeker: Seeker, config: Config) -> str:
    salary = f"от {seeker.salary_min:,} {seeker.salary_currency or 'RUB'}".replace(",", " ") if seeker.salary_min else None
    digest = (
        f"каждый день в {seeker.digest_hour:02d}:00 {_tz_label(config)}"
        if seeker.digest_hour is not None
        else "выключена"
    )
    lines = [
        "⚙️ <b>Мои фильтры</b>\n",
        f"Сфера: {_titles(seeker.categories, CATEGORY_TITLES) or 'любая'}",
        f"Формат: {_titles(seeker.work_formats, FORMAT_TITLES) or 'любой'}",
        f"Город: {escape(seeker.city) if seeker.city else 'любой'}",
        f"Зарплата: {salary or 'не важно'}",
        f"Уровень: {_titles(seeker.seniorities, LEVEL_TITLES) or 'любой'}",
        f"Ключевые слова: {escape(', '.join(seeker.keywords)) if seeker.keywords else 'нет'}",
        f"Подборка: {digest}",
    ]
    return "\n".join(lines)


def menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("Сфера", "edit", "categories"), _btn("Формат", "edit", "formats")],
            [_btn("Город", "edit", "city"), _btn("Зарплата", "edit", "salary")],
            [_btn("Уровень", "edit", "levels"), _btn("Ключевые слова", "edit", "keywords")],
            [_btn("🕘 Время подборки", "edit", "hour")],
            [_btn("🔍 Показать подходящие вакансии", "show")],
            [_btn("Сбросить фильтры", "reset")],
        ]
    )


# --- Шаги ---


def _toggle_markup(step: str, selected: list[str], wizard: bool, first: bool) -> InlineKeyboardMarkup:
    options = TOGGLE_OPTIONS[step]
    buttons = [_btn(("✅ " if key in selected else "") + title, "toggle", key) for key, title in options.items()]
    rows = _rows(buttons)
    rows.append([_btn("✔️ Готово", "done")])
    if wizard:
        rows.append([_btn("Пропустить", "skip")])
    if first:
        rows.append([_btn("Настрою позже", "skipall")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


PROMPTS = {
    "categories": "Какая сфера тебе интересна? Можно выбрать несколько, потом нажми «Готово».",
    "formats": "Какой формат работы подходит? Можно несколько.",
    "city": "В каком городе ищешь работу? Выбери или напиши название.",
    "salary": "Зарплата от какой суммы в месяц? Напиши число, например «150 000» или «$2000».",
    "levels": "Какой уровень позиций показывать? Можно несколько.",
    "keywords": (
        "Напиши ключевые слова через запятую, например «Figma, дизайн-система». "
        "Покажу вакансии, где есть хотя бы одно из них."
    ),
    "hour": "Во сколько присылать подборку свежих вакансий?",
}


async def ask(step: str, message: Message, state: FSMContext, seeker: Seeker, config: Config) -> None:
    data = await state.get_data()
    wizard = data.get("mode") == "wizard"
    await state.set_state(getattr(FilterSetup, step))

    if step in TOGGLE_OPTIONS:
        selected = list(getattr(seeker, TOGGLE_FIELDS[step]) or [])
        await state.update_data(step=step, selected=selected)
        first = wizard and step == WIZARD[0]
        await message.answer(PROMPTS[step], reply_markup=_toggle_markup(step, selected, wizard, first))
        return

    await state.update_data(step=step)
    rows: list[list[InlineKeyboardButton]] = []
    if step == "city":
        rows = _rows([_btn(c, "city", c) for c in CITY_PRESETS], 3)
        rows.append([_btn("Любой город", "city", "")])
    elif step == "salary":
        rows = [[_btn("Не важно", "salary_any")]]
    elif step == "keywords":
        rows = [[_btn("Без ключевых слов", "keywords_none")]]
    elif step == "hour":
        rows = _rows([_btn(f"{h:02d}:00", "hour", str(h)) for h in DIGEST_HOURS], 3)
        rows.append([_btn("Не присылать", "hour", "off")])
    if wizard and step != "hour":
        rows.append([_btn("Пропустить", "skip")])
    text = PROMPTS[step]
    if step == "hour":
        text += f"\nВремя {_tz_label(config)}."
    await message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


async def next_step(done: str, message: Message, state: FSMContext, seeker: Seeker, config: Config) -> None:
    data = await state.get_data()
    # Вне анкеты (правка из меню или старая кнопка) — возвращаемся в меню фильтров
    if data.get("mode") != "wizard":
        await state.clear()
        await message.answer(filters_text(seeker, config), reply_markup=menu_markup())
        return
    rest = WIZARD[WIZARD.index(done) + 1:]
    # Только удалёнка — город не нужен
    if seeker.work_formats == ["remote"] and "city" in rest:
        rest.remove("city")
    if rest:
        await ask(rest[0], message, state, seeker, config)
    else:
        await finish(message, state, seeker, config)


async def finish(message: Message, state: FSMContext, seeker: Seeker, config: Config) -> None:
    await state.clear()
    seeker.onboarded_at = utcnow()
    log.info("Соискатель %s настроил фильтры", seeker.tg_id)
    await message.answer("✅ Готово! Изменить фильтры можно в «⚙️ Фильтры».", reply_markup=user_menu())
    await message.answer(
        filters_text(seeker, config),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("🔍 Показать подходящие вакансии", "show")]]),
    )


async def start_wizard(message: Message, state: FSMContext, seeker: Seeker, config: Config) -> None:
    await state.clear()
    await state.update_data(mode="wizard")
    await message.answer(
        "Давай настроим, какие вакансии тебе присылать. Это 4 коротких вопроса, любой можно пропустить."
    )
    await ask(WIZARD[0], message, state, seeker, config)


# --- Обработчики ---


async def filters_menu(message: Message, state: FSMContext, db_user: Seeker, config: Config) -> None:
    await state.clear()
    await message.answer(filters_text(db_user, config), reply_markup=menu_markup())


async def edit(
    callback: CallbackQuery, callback_data: FilterCb, state: FSMContext, db_user: Seeker, config: Config
) -> None:
    await state.clear()
    await state.update_data(mode="edit")
    await ask(callback_data.value, callback.message, state, db_user, config)
    await callback.answer()


async def toggle(callback: CallbackQuery, callback_data: FilterCb, state: FSMContext) -> None:
    data = await state.get_data()
    step = data.get("step")
    if step not in TOGGLE_OPTIONS:
        await callback.answer("Это меню устарело, открой «⚙️ Фильтры» ещё раз")
        return
    selected = list(data.get("selected") or [])
    value = callback_data.value
    if value in selected:
        selected.remove(value)
    else:
        selected.append(value)
    await state.update_data(selected=selected)
    wizard = data.get("mode") == "wizard"
    first = wizard and step == WIZARD[0]
    await callback.message.edit_reply_markup(reply_markup=_toggle_markup(step, selected, wizard, first))
    await callback.answer()


async def done(callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config) -> None:
    data = await state.get_data()
    step = data.get("step")
    if step not in TOGGLE_OPTIONS:
        await callback.answer("Это меню устарело, открой «⚙️ Фильтры» ещё раз")
        return
    # Порядок как в списке вариантов, а не как нажимали
    chosen = [key for key in TOGGLE_OPTIONS[step] if key in (data.get("selected") or [])]
    setattr(db_user, TOGGLE_FIELDS[step], chosen)
    picked = _titles(chosen, TOGGLE_OPTIONS[step]) or "любой вариант"
    await callback.message.edit_text(f"{PROMPTS[step].split('?')[0]}? — {picked}")
    await callback.answer()
    await next_step(step, callback.message, state, db_user, config)


async def skip(callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config) -> None:
    step = (await state.get_data()).get("step")
    if step not in WIZARD:
        await callback.answer("Это меню устарело")
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Пропустили")
    await next_step(step, callback.message, state, db_user, config)


async def skip_all(callback: CallbackQuery, state: FSMContext, db_user: Seeker) -> None:
    await state.clear()
    db_user.onboarded_at = utcnow()
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(
        f"Хорошо. Пока покажу все вакансии, а настроить фильтры можно в «{BTN_FILTERS}».",
        reply_markup=user_menu(),
    )
    await callback.answer()


async def city_preset(
    callback: CallbackQuery, callback_data: FilterCb, state: FSMContext, db_user: Seeker, config: Config
) -> None:
    db_user.city = callback_data.value or None
    await callback.message.edit_text(f"Город — {escape(db_user.city) if db_user.city else 'любой'}")
    await callback.answer()
    await next_step("city", callback.message, state, db_user, config)


async def city_text(message: Message, state: FSMContext, db_user: Seeker, config: Config) -> None:
    city = message.text.strip()
    if not 2 <= len(city) <= 64:
        await message.answer("Напиши название города, например «Казань».")
        return
    db_user.city = city
    await next_step("city", message, state, db_user, config)


async def salary_any(callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config) -> None:
    db_user.salary_min, db_user.salary_currency = None, None
    await callback.message.edit_text("Зарплата — не важно")
    await callback.answer()
    await next_step("salary", callback.message, state, db_user, config)


async def salary_text(message: Message, state: FSMContext, db_user: Seeker, config: Config) -> None:
    parsed = parse_salary(message.text)
    if parsed is None:
        await message.answer("Не понял сумму. Напиши число, например «150 000» или «$2000».")
        return
    db_user.salary_min, db_user.salary_currency = parsed
    await next_step("salary", message, state, db_user, config)


async def keywords_none(callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config) -> None:
    db_user.keywords = []
    await callback.message.edit_text("Ключевые слова — нет")
    await callback.answer()
    await next_step("keywords", callback.message, state, db_user, config)


async def keywords_text(message: Message, state: FSMContext, db_user: Seeker, config: Config) -> None:
    words = parse_keywords(message.text)
    if not words:
        await message.answer("Напиши слова через запятую или нажми «Без ключевых слов».")
        return
    db_user.keywords = words
    await next_step("keywords", message, state, db_user, config)


async def hour(
    callback: CallbackQuery, callback_data: FilterCb, state: FSMContext, db_user: Seeker, config: Config
) -> None:
    db_user.digest_hour = None if callback_data.value == "off" else int(callback_data.value)
    label = f"в {db_user.digest_hour:02d}:00" if db_user.digest_hour is not None else "не присылать"
    await callback.message.edit_text(f"Подборка — {label}")
    await callback.answer()
    await next_step("hour", callback.message, state, db_user, config)


async def reset(callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config) -> None:
    await state.clear()
    db_user.categories, db_user.work_formats, db_user.seniorities, db_user.keywords = [], [], [], []
    db_user.city, db_user.salary_min, db_user.salary_currency = None, None, None
    await callback.message.edit_text(filters_text(db_user, config), reply_markup=menu_markup())
    await callback.answer("Фильтры сброшены")


def register(router: Router) -> None:
    """Регистрирует обработчики в роутере бота соискателя (до его обработчика «любое сообщение»)."""
    m, cb = router.message, router.callback_query
    m(F.text == BTN_FILTERS)(filters_menu)
    m(FilterSetup.city, F.text)(city_text)
    m(FilterSetup.salary, F.text)(salary_text)
    m(FilterSetup.keywords, F.text)(keywords_text)

    cb(FilterCb.filter(F.action == "edit"))(edit)
    cb(FilterCb.filter(F.action == "toggle"))(toggle)
    cb(FilterCb.filter(F.action == "done"))(done)
    cb(FilterCb.filter(F.action == "skip"))(skip)
    cb(FilterCb.filter(F.action == "skipall"))(skip_all)
    cb(FilterCb.filter(F.action == "city"))(city_preset)
    cb(FilterCb.filter(F.action == "salary_any"))(salary_any)
    cb(FilterCb.filter(F.action == "keywords_none"))(keywords_none)
    cb(FilterCb.filter(F.action == "hour"))(hour)
    cb(FilterCb.filter(F.action == "reset"))(reset)
