"""Фильтры соискателя: анкета при первом /start и меню «⚙️ Фильтры».

Анкета: сфера → должности → формат → город (если не только удалёнка) → зарплата → время подборки.
Уровень и ключевые слова настраиваются в меню. Каждый шаг можно пропустить.
Сферы и должности можно выбрать из списка или написать свои (app/seeker/spheres.py).
Всё, что человек пишет сам, проверяется на мат (app/core/moderation.py).
"""

import logging
import re
from html import escape

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import moderation
from app.core.config import Config
from app.core.models import Seeker, utcnow
from app.pipeline.match import split_cities
from app.seeker import spheres as sph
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
MAX_CITIES = 5
DIGEST_HOURS = [8, 10, 12, 18, 21]
MAX_KEYWORDS = 10
CURRENCIES = [
    (r"\$|usd|долл", "USD"),
    (r"€|eur|евро", "EUR"),
    (r"₾|gel|лари", "GEL"),
    (r"₸|kzt|тенге", "KZT"),
    (r"₽|rub|руб", "RUB"),
]

WIZARD = ["spheres", "positions", "formats", "city", "salary", "hour"]
TOGGLE_OPTIONS = {"formats": FORMAT_TITLES, "levels": LEVEL_TITLES}
# Шаг анкеты → поле соискателя
TOGGLE_FIELDS = {"formats": "work_formats", "levels": "seniorities"}
# Шаги с вариантами из базы: варианты лежат в состоянии (options), значения — id сферы или номер должности
DYNAMIC = ("spheres", "positions")


class FilterCb(CallbackData, prefix="flt"):
    action: str
    value: str = ""


class FilterSetup(StatesGroup):
    spheres = State()
    positions = State()
    formats = State()
    city = State()
    salary = State()
    levels = State()
    keywords = State()
    hour = State()


def _btn(text: str, action: str, value: str = "", style: ButtonStyle | None = None) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=FilterCb(action=action, value=value).pack(), style=style)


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


async def filters_text(session: AsyncSession, seeker: Seeker, config: Config) -> str:
    salary = f"от {seeker.salary_min:,} {seeker.salary_currency or 'RUB'}".replace(",", " ") if seeker.salary_min else None
    digest = (
        f"каждый день в {seeker.digest_hour:02d}:00 {_tz_label(config)}"
        if seeker.digest_hour is not None
        else "выключена"
    )
    lines = [
        "⚙️ <b>Мои фильтры</b>\n",
        f"Сфера: {escape(', '.join(x.title for x in await sph.by_ids(session, seeker.spheres))) or 'любая'}",
        f"Должности: {escape(', '.join(p['title'] for p in seeker.positions or [])) or 'все в выбранных сферах'}",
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
            [_btn("Сфера", "edit", "spheres"), _btn("Должности", "edit", "positions")],
            [_btn("Формат", "edit", "formats"), _btn("Город", "edit", "city")],
            [_btn("Зарплата", "edit", "salary")],
            [_btn("Уровень", "edit", "levels"), _btn("Ключевые слова", "edit", "keywords")],
            [_btn("🕘 Время подборки", "edit", "hour")],
            [_btn("🔍 Показать подходящие вакансии", "show")],
            [_btn("Сбросить фильтры", "reset")],
        ]
    )


# --- Шаги ---


def _options(step: str, data: dict) -> dict[str, str]:
    return data.get("options") or {} if step in DYNAMIC else TOGGLE_OPTIONS[step]


def _toggle_markup(step: str, options: dict[str, str], selected: list[str], wizard: bool, first: bool) -> InlineKeyboardMarkup:
    buttons = [_btn(("✅ " if key in selected else "") + title, "toggle", key) for key, title in options.items()]
    rows = _rows(buttons)
    if step == "positions" and options:
        rows.append([_btn("Все должности выбранных сфер", "pos_all")])
    rows.append([_btn("✔️ Готово", "done", style=ButtonStyle.SUCCESS)])
    if wizard:
        rows.append([_btn("Пропустить", "skip")])
    if first:
        rows.append([_btn("Настрою позже", "skipall")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


PROMPTS = {
    "spheres": (
        "Какая сфера тебе интересна? Можно выбрать несколько, потом нажми «Готово».\n"
        "Нет нужной — напиши её одним сообщением, я добавлю."
    ),
    "positions": (
        "На какие должности претендуешь? Выбери из списка или напиши свою (можно несколько через запятую).\n"
        "Не выберешь — покажу все вакансии выбранных сфер."
    ),
    "formats": "Какой формат работы подходит? Можно несколько.",
    "city": "В каком городе ищешь работу? Напиши название, можно несколько через запятую: «Казань, Тбилиси».",
    "salary": "Зарплата от какой суммы в месяц? Напиши число, например «150 000» или «$2000».",
    "levels": "Какой уровень позиций показывать? Можно несколько.",
    "keywords": (
        "Напиши ключевые слова через запятую, например «Figma, дизайн-система». "
        "Покажу вакансии, где есть хотя бы одно из них."
    ),
    "hour": "Во сколько присылать подборку свежих вакансий?",
}


async def _position_list(session: AsyncSession, seeker: Seeker) -> list[dict]:
    """Должности выбранных сфер плюс свои должности человека — варианты шага «Должности»."""
    items: list[dict] = []
    for sphere in await sph.by_ids(session, seeker.spheres):
        for p in sphere.positions or []:
            items.append({**p, "sphere_id": sphere.id, "ship": sphere.key == sph.SHIPS})
    items = items[: sph.MAX_POSITIONS_SHOWN]
    keys = {(p["title"], p.get("sphere_id")) for p in items}
    items += [p for p in seeker.positions or [] if (p["title"], p.get("sphere_id")) not in keys]
    return items


def _same(a: dict, b: dict) -> bool:
    return a["title"] == b["title"] and a.get("sphere_id") == b.get("sphere_id")


async def _ask_dynamic(
    step: str, message: Message, state: FSMContext, session: AsyncSession, seeker: Seeker, wizard: bool
) -> None:
    if step == "spheres":
        options = {str(x.id): x.title for x in await sph.visible(session)}
        # Выбранные, но не попавшие в список (старые свои) — тоже показываем
        for x in await sph.by_ids(session, seeker.spheres):
            options.setdefault(str(x.id), x.title)
        selected = [str(i) for i in seeker.spheres or [] if str(i) in options]
        await state.update_data(step=step, options=options, selected=selected)
    else:
        items = await _position_list(session, seeker)
        options = {str(i): p["title"] for i, p in enumerate(items)}
        selected = [str(i) for i, p in enumerate(items) if any(_same(p, q) for q in seeker.positions or [])]
        await state.update_data(step=step, options=options, selected=selected, items=items)
    prompt = PROMPTS[step]
    if step == "positions" and not options:
        prompt = "Напиши должность, на которую претендуешь (можно несколько через запятую), или пропусти этот шаг."
    first = wizard and step == WIZARD[0]
    await message.answer(prompt, reply_markup=_toggle_markup(step, options, selected, wizard, first))


async def ask(
    step: str, message: Message, state: FSMContext, seeker: Seeker, config: Config, session: AsyncSession
) -> None:
    data = await state.get_data()
    wizard = data.get("mode") == "wizard"
    await state.set_state(getattr(FilterSetup, step))

    if step in DYNAMIC:
        await _ask_dynamic(step, message, state, session, seeker, wizard)
        return
    if step in TOGGLE_OPTIONS:
        selected = list(getattr(seeker, TOGGLE_FIELDS[step]) or [])
        await state.update_data(step=step, selected=selected)
        markup = _toggle_markup(step, TOGGLE_OPTIONS[step], selected, wizard, False)
        await message.answer(PROMPTS[step], reply_markup=markup)
        return

    await state.update_data(step=step)
    rows: list[list[InlineKeyboardButton]] = []
    if step == "city":
        rows = [[_btn("Любой город", "city", "")]]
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


async def next_step(
    done: str, message: Message, state: FSMContext, seeker: Seeker, config: Config, session: AsyncSession
) -> None:
    data = await state.get_data()
    # Вне анкеты (правка из меню или старая кнопка) — возвращаемся в меню фильтров
    if data.get("mode") != "wizard":
        await state.clear()
        await message.answer(await filters_text(session, seeker, config), reply_markup=menu_markup())
        return
    rest = WIZARD[WIZARD.index(done) + 1:]
    # Только удалёнка — город не нужен
    if seeker.work_formats == ["remote"] and "city" in rest:
        rest.remove("city")
    if rest:
        await ask(rest[0], message, state, seeker, config, session)
    else:
        await finish(message, state, seeker, config, session)


async def finish(message: Message, state: FSMContext, seeker: Seeker, config: Config, session: AsyncSession) -> None:
    await state.clear()
    seeker.onboarded_at = utcnow()
    log.info("Соискатель %s настроил фильтры", seeker.tg_id)
    await message.answer("✅ Готово! Изменить фильтры можно в «⚙️ Фильтры».", reply_markup=user_menu())
    await message.answer(
        await filters_text(session, seeker, config),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("🔍 Показать подходящие вакансии", "show")]]),
    )


async def start_wizard(
    message: Message, state: FSMContext, seeker: Seeker, config: Config, session: AsyncSession
) -> None:
    await state.clear()
    await state.update_data(mode="wizard")
    await message.answer(
        "Давай настроим, какие вакансии тебе присылать. Несколько коротких вопросов, любой можно пропустить."
    )
    await ask(WIZARD[0], message, state, seeker, config, session)


# --- Обработчики ---


async def filters_menu(
    message: Message, state: FSMContext, db_user: Seeker, config: Config, session: AsyncSession
) -> None:
    await state.clear()
    await message.answer(await filters_text(session, db_user, config), reply_markup=menu_markup())


async def edit(
    callback: CallbackQuery, callback_data: FilterCb, state: FSMContext, db_user: Seeker, config: Config,
    session: AsyncSession,
) -> None:
    await state.clear()
    await state.update_data(mode="edit")
    await ask(callback_data.value, callback.message, state, db_user, config, session)
    await callback.answer()


async def toggle(callback: CallbackQuery, callback_data: FilterCb, state: FSMContext) -> None:
    data = await state.get_data()
    step = data.get("step")
    options = _options(step, data) if step in (*TOGGLE_OPTIONS, *DYNAMIC) else {}
    if callback_data.value not in options:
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
    await callback.message.edit_reply_markup(reply_markup=_toggle_markup(step, options, selected, wizard, first))
    await callback.answer()


def _save_choice(step: str, data: dict, seeker: Seeker) -> str:
    """Сохраняет выбор шага в соискателе и возвращает подпись для сообщения."""
    options = _options(step, data)
    # Порядок как в списке вариантов, а не как нажимали
    chosen = [key for key in options if key in (data.get("selected") or [])]
    titles = ", ".join(options[k] for k in chosen)
    if step == "spheres":
        seeker.spheres = [int(k) for k in chosen]
        # Должности снятых сфер больше не нужны; свои должности без сферы остаются
        seeker.positions = [p for p in seeker.positions or [] if p.get("sphere_id") in (None, *seeker.spheres)]
        return titles or "любая"
    if step == "positions":
        items = data.get("items") or []
        seeker.positions = [items[int(k)] for k in chosen if int(k) < len(items)]
        return titles or "все в выбранных сферах"
    setattr(seeker, TOGGLE_FIELDS[step], chosen)
    return titles or "любой вариант"


async def done(
    callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config, session: AsyncSession
) -> None:
    data = await state.get_data()
    step = data.get("step")
    if step not in (*TOGGLE_OPTIONS, *DYNAMIC):
        await callback.answer("Это меню устарело, открой «⚙️ Фильтры» ещё раз")
        return
    picked = _save_choice(step, data, db_user)
    await callback.message.edit_text(f"{PROMPTS[step].split('?')[0]}? — {escape(picked)}")
    await callback.answer()
    await next_step(step, callback.message, state, db_user, config, session)


async def positions_all(
    callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config, session: AsyncSession
) -> None:
    if (await state.get_data()).get("step") != "positions":
        await callback.answer("Это меню устарело, открой «⚙️ Фильтры» ещё раз")
        return
    # Свои должности без сферы оставляем, должности сфер — снимаем: подойдут все вакансии сфер
    db_user.positions = [p for p in db_user.positions or [] if p.get("sphere_id") is None]
    await callback.message.edit_text("Должности — все в выбранных сферах")
    await callback.answer()
    await next_step("positions", callback.message, state, db_user, config, session)


async def _resend(step: str, message: Message, state: FSMContext, note: str) -> None:
    data = await state.get_data()
    wizard = data.get("mode") == "wizard"
    options, selected = _options(step, data), data.get("selected") or []
    markup = _toggle_markup(step, options, selected, wizard, wizard and step == WIZARD[0])
    await message.answer(note, reply_markup=markup)


async def sphere_text(message: Message, state: FSMContext, db_user: Seeker, session: AsyncSession) -> None:
    try:
        sphere, created = await sph.add_sphere(session, db_user, message.text)
    except sph.CheckError as e:
        await message.answer(str(e))
        return
    data = await state.get_data()
    options = {**(data.get("options") or {}), str(sphere.id): sphere.title}
    selected = list(dict.fromkeys([*(data.get("selected") or []), str(sphere.id)]))
    await state.update_data(options=options, selected=selected)
    positions = ", ".join(p["title"] for p in (sphere.positions or [])[:12])
    note = f"{'Добавил сферу' if created else 'Нашёл сферу'} «{escape(sphere.title)}» и отметил её."
    if positions:
        note += f"\nДолжности в ней: {escape(positions)} — выберешь на следующем шаге."
    note += "\nМожно отметить ещё или нажать «Готово»."
    await _resend("spheres", message, state, note)


async def position_text(message: Message, state: FSMContext, db_user: Seeker, session: AsyncSession) -> None:
    data = await state.get_data()
    items, options = list(data.get("items") or []), dict(data.get("options") or {})
    selected = list(data.get("selected") or [])
    added = []
    for part in parse_keywords(message.text)[:5]:
        try:
            position = await sph.add_position(session, db_user, part)
        except sph.CheckError as e:
            await message.answer(f"«{escape(part)}»: {escape(str(e))}")
            continue
        index = next((i for i, p in enumerate(items) if _same(p, position)), None)
        if index is None:
            items.append(position)
            index = len(items) - 1
            options[str(index)] = position["title"]
        if str(index) not in selected:
            selected.append(str(index))
        added.append(position["title"])
    if not added:
        return
    await state.update_data(items=items, options=options, selected=selected)
    await _resend("positions", message, state, f"Отметил: {escape(', '.join(added))}. Можно добавить ещё или нажать «Готово».")


async def skip(
    callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config, session: AsyncSession
) -> None:
    step = (await state.get_data()).get("step")
    if step not in WIZARD:
        await callback.answer("Это меню устарело")
        return
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Пропустили")
    await next_step(step, callback.message, state, db_user, config, session)


async def skip_all(callback: CallbackQuery, state: FSMContext, db_user: Seeker) -> None:
    await state.clear()
    db_user.onboarded_at = utcnow()
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(
        f"Хорошо. Пока покажу все вакансии, а настроить фильтры можно в «{BTN_FILTERS}».",
        reply_markup=user_menu(),
    )
    await callback.answer()


async def city_any(
    callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config, session: AsyncSession
) -> None:
    db_user.city = None
    await callback.message.edit_text("Город — любой")
    await callback.answer()
    await next_step("city", callback.message, state, db_user, config, session)


async def city_text(
    message: Message, state: FSMContext, db_user: Seeker, config: Config, session: AsyncSession
) -> None:
    if moderation.has_profanity(message.text):
        await message.answer(moderation.REPLY)
        return
    cities = list(dict.fromkeys(split_cities(message.text)))
    if not cities or len(cities) > MAX_CITIES or not all(2 <= len(c) <= 40 for c in cities):
        await message.answer(f"Напиши город или до {MAX_CITIES} городов через запятую, например «Казань, Тбилиси».")
        return
    db_user.city = ", ".join(cities)[:128]
    await next_step("city", message, state, db_user, config, session)


async def salary_any(
    callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config, session: AsyncSession
) -> None:
    db_user.salary_min, db_user.salary_currency = None, None
    await callback.message.edit_text("Зарплата — не важно")
    await callback.answer()
    await next_step("salary", callback.message, state, db_user, config, session)


async def salary_text(
    message: Message, state: FSMContext, db_user: Seeker, config: Config, session: AsyncSession
) -> None:
    parsed = parse_salary(message.text)
    if parsed is None:
        await message.answer("Не понял сумму. Напиши число, например «150 000» или «$2000».")
        return
    db_user.salary_min, db_user.salary_currency = parsed
    await next_step("salary", message, state, db_user, config, session)


async def keywords_none(
    callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config, session: AsyncSession
) -> None:
    db_user.keywords = []
    await callback.message.edit_text("Ключевые слова — нет")
    await callback.answer()
    await next_step("keywords", callback.message, state, db_user, config, session)


async def keywords_text(
    message: Message, state: FSMContext, db_user: Seeker, config: Config, session: AsyncSession
) -> None:
    if moderation.has_profanity(message.text):
        await message.answer(moderation.REPLY)
        return
    words = parse_keywords(message.text)
    if not words:
        await message.answer("Напиши слова через запятую или нажми «Без ключевых слов».")
        return
    db_user.keywords = words
    await next_step("keywords", message, state, db_user, config, session)


async def hour(
    callback: CallbackQuery, callback_data: FilterCb, state: FSMContext, db_user: Seeker, config: Config,
    session: AsyncSession,
) -> None:
    db_user.digest_hour = None if callback_data.value == "off" else int(callback_data.value)
    label = f"в {db_user.digest_hour:02d}:00" if db_user.digest_hour is not None else "не присылать"
    await callback.message.edit_text(f"Подборка — {label}")
    await callback.answer()
    await next_step("hour", callback.message, state, db_user, config, session)


async def reset(
    callback: CallbackQuery, state: FSMContext, db_user: Seeker, config: Config, session: AsyncSession
) -> None:
    await state.clear()
    db_user.categories, db_user.work_formats, db_user.seniorities, db_user.keywords = [], [], [], []
    db_user.spheres, db_user.positions = [], []
    db_user.city, db_user.salary_min, db_user.salary_currency = None, None, None
    await callback.message.edit_text(await filters_text(session, db_user, config), reply_markup=menu_markup())
    await callback.answer("Фильтры сброшены")


def register(router: Router) -> None:
    """Регистрирует обработчики в роутере бота соискателя (до его обработчика «любое сообщение»)."""
    m, cb = router.message, router.callback_query
    m(F.text == BTN_FILTERS)(filters_menu)
    m(FilterSetup.spheres, F.text)(sphere_text)
    m(FilterSetup.positions, F.text)(position_text)
    m(FilterSetup.city, F.text)(city_text)
    m(FilterSetup.salary, F.text)(salary_text)
    m(FilterSetup.keywords, F.text)(keywords_text)

    cb(FilterCb.filter(F.action == "edit"))(edit)
    cb(FilterCb.filter(F.action == "toggle"))(toggle)
    cb(FilterCb.filter(F.action == "done"))(done)
    cb(FilterCb.filter(F.action == "skip"))(skip)
    cb(FilterCb.filter(F.action == "skipall"))(skip_all)
    cb(FilterCb.filter(F.action == "city"))(city_any)
    cb(FilterCb.filter(F.action == "pos_all"))(positions_all)
    cb(FilterCb.filter(F.action == "salary_any"))(salary_any)
    cb(FilterCb.filter(F.action == "keywords_none"))(keywords_none)
    cb(FilterCb.filter(F.action == "hour"))(hour)
    cb(FilterCb.filter(F.action == "reset"))(reset)
