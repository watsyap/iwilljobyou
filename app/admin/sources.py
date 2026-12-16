"""Админка: источники вакансий и сводка по вакансиям."""

import logging
from html import escape

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import keyboards as kb
from app.admin.views import send_admin_menu
from app.core.config import Config
from app.core.middlewares import IsAdmin
from app.core.models import BotKind, Source, utcnow
from app.core.repo import sources as sources_repo
from app.core.repo.seeker import FEED_DAYS
from app.core.repo import vacancies as vacancies_repo
from app.core.utils import fmt_dt
from app.core.vacancy_text import CATEGORY_TITLES, short
from app.jobs import kick
from app.core.repo import kv
from app.pipeline import credit
from app.pipeline.collect import COLLECT, NORMALIZE, ensure_task
from app.sources.base import SourceError
from app.sources.hh import AREAS
from app.sources.threads import COUNTRIES
from app.sources.registry import ADAPTERS, get_adapter
from app.tools import sources_catalog as catalog_tool

log = logging.getLogger(__name__)

INTERVALS = [30, 60, 180, 360, 720]
PREVIEW_LIMIT = 5


class Src(CallbackData, prefix="admsrc"):
    action: str
    id: int = 0
    arg: str = ""


class AddSource(StatesGroup):
    hh_text = State()
    hh_area = State()
    rss_url = State()
    tg_channel = State()
    threads_user = State()
    threads_search = State()
    confirm = State()


def _btn(text: str, action: str, id: int = 0, arg: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=Src(action=action, id=id, arg=arg).pack())


def _when(config: Config) -> str:
    """Когда фоновая задача начнёт выполняться: на Vercel — на ближайшем тике."""
    return f", начнётся в течение ~{config.tick_interval_minutes} мин" if config.tick_interval_minutes else ""


def _interval_text(minutes: int) -> str:
    return f"{minutes} мин" if minutes < 60 else f"{minutes // 60} ч"


HEALTH = {
    "ok": "🟢 работает",
    "empty": "⚪️ отвечает, вакансий сейчас нет",
    "untested": "❔ не проверялся",
    "error": "🔴 ошибка",
    "needs_config": "🛠 нужна настройка",
    "blocked": "⛔ недоступен (защита сайта или robots.txt)",
}
HEALTH_ORDER = ["ok", "empty", "untested", "error", "needs_config", "blocked"]
PAGE = 10


def _sorted(items: list[Source]) -> list[Source]:
    """Включённые первыми, дальше по статусу проверки."""
    rank = {h: i for i, h in enumerate(HEALTH_ORDER)}
    return sorted(items, key=lambda s: (not s.enabled, rank.get(s.health, 99), s.title.casefold()))


def list_markup(items: list[Source], page: int = 0) -> InlineKeyboardMarkup:
    items = _sorted(items)
    chunk = items[page * PAGE:(page + 1) * PAGE]
    rows = [
        [_btn(f"{'✅' if s.enabled else '⏸'}{'🧪' if s.experimental else ''} {s.title}"[:60], "open", s.id)]
        for s in chunk
    ]
    nav = []
    if page > 0:
        nav.append(_btn("« Назад", "list", arg=str(page - 1)))
    if (page + 1) * PAGE < len(items):
        nav.append(_btn("Дальше »", "list", arg=str(page + 1)))
    if nav:
        rows.append(nav)
    rows.append([_btn("➕ Добавить источник", "add")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def failure_reason(note: str | None) -> str:
    # Не отправляем в Telegram сырой ответ API, текст поста или секреты.
    message = (note or "").casefold()
    for token, label in (
        ("credit balance", "недостаточно средств на балансе API Claude"),
        ("billing", "ошибка оплаты API Claude"),
        ("prompt is too long", "слишком длинный текст запроса"),
        ("too many optional", "слишком много необязательных полей схемы"),
        ("output_format", "API отклонил формат ответа"),
        ("output_config", "API отклонил настройки ответа"),
        ("invalid schema", "API отклонил схему ответа"),
        ("max_tokens", "проблема с лимитом длины ответа"),
        ("не по схеме", "ответ не соответствует схеме вакансии"),
        ("отказалась", "модель отказалась разбирать запись"),
        ("error code: 400", "API Claude отклонил запрос (HTTP 400)"),
        ("typeerror:", "ошибка типов при вызове обработчика"),
        ("attributeerror:", "ошибка обращения к полю при разборе"),
    ):
        if token in message:
            return label
    return "причина не распознана, проверьте журнал сервера по номеру записи"


async def source_markup(session: AsyncSession, s: Source) -> InlineKeyboardMarkup:
    markup = card_markup(s)
    error = await sources_repo.latest_failure(session, s.id)
    if error:
        markup.inline_keyboard.insert(2, [_btn(f"↻ Повторить разбор №{error.id} (API)", "retry", s.id, str(error.id))])
    return markup


def card_markup(s: Source) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn("⏸ Выключить" if s.enabled else "▶️ Включить", "toggle", s.id),
                _btn("🔄 Собрать сейчас", "run", s.id),
            ],
            [
                _btn(f"⏱ Каждые {_interval_text(s.interval_minutes)}", "interval", s.id),
                _btn("🩺 Проверить", "check", s.id),
            ],
            [_btn("🗑 Удалить", "delete", s.id), _btn("« К списку", "list")],
        ]
    )


async def card_text(session: AsyncSession, s: Source, config: Config) -> str:
    adapter = ADAPTERS.get(s.kind)
    totals = await sources_repo.totals(session, s.id)
    try:
        kind = f"{adapter.name} · {escape(adapter.describe(s.params))}" if adapter else f"{s.kind} (адаптера пока нет)"
    except (KeyError, IndexError, TypeError):
        kind = f"{adapter.name} (не хватает параметров)"
    lines = [
        f"🔌 <b>{escape(s.title)}</b>" + (" 🧪 экспериментальный" if s.experimental else ""),
        f"Тип: {kind}",
        f"Статус: {'✅ включён' if s.enabled else '⏸ выключен'}",
        f"Проверка: {HEALTH.get(s.health, s.health)}"
        + (f" — {escape(s.health_note)}" if s.health_note else "")
        + (f" ({fmt_dt(s.health_checked_at, config.tz)})" if s.health_checked_at else ""),
        f"Сбор: каждые {_interval_text(s.interval_minutes)}",
    ]
    if s.last_run_at:
        lines.append(f"Последний сбор: {fmt_dt(s.last_run_at, config.tz)}, новых {s.last_new}")
    else:
        lines.append("Последний сбор: ещё не было")
    if s.last_error:
        lines.append(f"⚠️ Ошибка: {escape(s.last_error)}")
    lines.append(f"Собрано: {totals['posts']} записей → {totals['unique']} уникальных вакансий")
    stats = (await sources_repo.activity(session, [s.id]))[s.id]
    lines.extend([
        f"За 24 ч: записей {stats['received']}, ошибок разбора {stats['errors']}",
        f"Ждут разбора: {stats['waiting']}",
        f"Карточки за {FEED_DAYS} дн.: в ленте до личных фильтров {stats['visible']}, "
        f"скрыто по географии {stats['geo']}, дублей {stats['duplicates']}",
    ])
    state = await kv.get(session, credit.KEY)
    if state and state.value == credit.PAUSED:
        lines.append("⏸ Общая пауза разбора: недостаточно средств Claude API. Автопроверка каждые 30 мин.")
    if stats["errors"]:
        error = await sources_repo.latest_failure(session, s.id)
        if error:
            lines.append(f"⚠️ Последняя ошибка разбора №{error.id}: {failure_reason(error.note)}.")
    return "\n".join(lines)


def enable_problem(s: Source) -> str | None:
    """Почему источник нельзя включить; None — можно."""
    if s.kind not in ADAPTERS:
        return "Для этого источника ещё нет адаптера — включить нельзя."
    if s.health in ("blocked", "needs_config"):
        return f"Сначала нужна настройка: {s.health_note or HEALTH[s.health]}"
    if s.experimental and s.health not in ("ok", "empty"):
        return "Экспериментальный источник включается только после успешной проверки — нажми «🩺 Проверить»."
    return None


def make_sources_router(kind: BotKind) -> Router:
    router = Router(name=f"admin-sources-{kind.value}")
    router.message.filter(IsAdmin())
    router.callback_query.filter(IsAdmin())

    async def show_list(target: Message, session: AsyncSession, edit: bool = False, page: int = 0) -> None:
        items = await sources_repo.list_all(session)
        on = sum(1 for s in items if s.enabled)
        text = f"🔌 <b>Источники вакансий</b>: {len(items)}, включено {on}\n\n"
        text += "✅ включён · ⏸ выключен · 🧪 экспериментальный. Нажми на источник, чтобы настроить его." if items else "Пока ни одного источника."
        chunk = _sorted(items)[page * PAGE:(page + 1) * PAGE]
        if chunk:
            activity = await sources_repo.activity(session, [s.id for s in chunk])
            text += f"\n\n<b>Записи за 24 ч · в ленте за {FEED_DAYS} дн.</b> (до личных фильтров)"
            for source in chunk:
                stats = activity[source.id]
                if source.last_error:
                    note = "ошибка сбора"
                elif source.health in ("blocked", "needs_config", "error"):
                    note = HEALTH[source.health]
                elif not source.last_run_at:
                    note = "сборов не было"
                else:
                    note = f"последний сбор +{source.last_new}"
                if stats["waiting"]:
                    note += f", ждут разбора {stats['waiting']}"
                text += f"\n{stats['received']} · {stats['visible']} — {escape(source.title[:45])} ({note})"
        if edit:
            await target.edit_text(text, reply_markup=list_markup(items, page))
        else:
            await target.answer(text, reply_markup=list_markup(items, page))

    @router.message(F.text == kb.BTN_SOURCES)
    async def sources_menu(message: Message, state: FSMContext, session: AsyncSession) -> None:
        await state.clear()
        await show_list(message, session)

    @router.callback_query(Src.filter(F.action == "list"))
    async def back_to_list(callback: CallbackQuery, callback_data: Src, session: AsyncSession) -> None:
        page = int(callback_data.arg) if callback_data.arg.isdigit() else 0
        await show_list(callback.message, session, edit=True, page=page)
        await callback.answer()

    @router.callback_query(Src.filter(F.action == "retry"))
    async def retry_parse(callback: CallbackQuery, callback_data: Src, session: AsyncSession) -> None:
        if not callback_data.arg.isdecimal() or not await sources_repo.retry_failure(
            session, callback_data.id, int(callback_data.arg)
        ):
            await callback.answer("Запись уже обработана, в очереди или устарела.", show_alert=True)
            return
        await ensure_task(session, NORMALIZE, {})
        await session.commit()
        try:
            await callback.answer("Одна запись возвращена в очередь. Откройте карточку позже.", show_alert=True)
        finally:
            await kick.kick_tick()

    @router.callback_query(Src.filter(F.action == "check"))
    async def check_source(
        callback: CallbackQuery, callback_data: Src, session: AsyncSession, config: Config
    ) -> None:
        s = await sources_repo.get(session, callback_data.id)
        if s is None:
            await callback.answer("Источник уже удалён", show_alert=True)
            return
        await callback.answer("Проверяю, это до минуты…")
        result = await catalog_tool.check(s)
        s.health, s.health_note, s.health_checked_at = result.health, result.note[:500], utcnow()
        log.info("Админ %s проверил источник %s: %s", callback.from_user.id, s.id, result.health)
        text = await card_text(session, s, config)
        if result.sample:
            text += "\n\nПример:\n" + "\n".join(f"• {escape(line)}" for line in result.sample)
        await callback.message.edit_text(text, reply_markup=await source_markup(session, s), disable_web_page_preview=True)

    @router.callback_query(Src.filter(F.action.in_({"open", "toggle", "interval", "run"})))
    async def source_action(
        callback: CallbackQuery, callback_data: Src, session: AsyncSession, config: Config
    ) -> None:
        s = await sources_repo.get(session, callback_data.id)
        if s is None:
            await callback.answer("Источник уже удалён", show_alert=True)
            return
        notice = None
        if callback_data.action == "toggle":
            problem = None if s.enabled else enable_problem(s)
            if problem:
                await callback.answer(problem, show_alert=True)
                return
            s.enabled = not s.enabled
            notice = "Включён" if s.enabled else "Выключен"
        elif callback_data.action == "interval":
            i = INTERVALS.index(s.interval_minutes) if s.interval_minutes in INTERVALS else -1
            s.interval_minutes = INTERVALS[(i + 1) % len(INTERVALS)]
        elif callback_data.action == "run":
            queued = await ensure_task(session, COLLECT, {"source_id": s.id})
            # Telegram отклоняет edit_text без изменений. Сначала сохраняем задачу,
            # чтобы отдельный вызов /tasks/tick уже видел её, даже при повторном нажатии.
            await session.commit()
            notice = "Сбор поставлен в очередь" if queued else "Сбор уже в очереди"
            try:
                await callback.answer(notice)
            finally:
                await kick.kick_tick()
            return
        if callback_data.action != "open":
            log.info("Админ %s: источник %s → %s", callback.from_user.id, s.id, callback_data.action)
        await callback.message.edit_text(await card_text(session, s, config), reply_markup=await source_markup(session, s))
        await callback.answer(notice)

    @router.callback_query(Src.filter(F.action == "delete"))
    async def delete_ask(callback: CallbackQuery, callback_data: Src) -> None:
        await callback.message.edit_reply_markup(
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        _btn("🗑 Да, удалить вместе с вакансиями", "delete_yes", callback_data.id),
                        _btn("↩️ Нет", "open", callback_data.id),
                    ]
                ]
            )
        )
        await callback.answer()

    @router.callback_query(Src.filter(F.action == "delete_yes"))
    async def delete_yes(callback: CallbackQuery, callback_data: Src, session: AsyncSession) -> None:
        await sources_repo.delete(session, callback_data.id)
        log.info("Админ %s удалил источник %s", callback.from_user.id, callback_data.id)
        await session.flush()
        await show_list(callback.message, session, edit=True)
        await callback.answer("Источник удалён")

    # --- Добавление ---

    @router.callback_query(Src.filter(F.action == "add"))
    async def add_choose(callback: CallbackQuery) -> None:
        await callback.message.edit_text(
            "Какой источник подключаем?",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [_btn("🔎 Поиск на hh.ru", "add_kind", arg="hh")],
                    [_btn("📰 RSS-лента сайта", "add_kind", arg="rss")],
                    [_btn("✈️ Telegram-канал", "add_kind", arg="telegram")],
                    [_btn("🌍 Threads по странам", "threads_countries")],
                    [_btn("🔎 Поиск в Threads", "add_kind", arg="threads_search")],
                    [_btn("🧵 Аккаунт Threads", "add_kind", arg="threads")],
                    [_btn("« Назад", "list")],
                ]
            ),
        )
        await callback.answer()

    @router.callback_query(Src.filter(F.action == "threads_countries"))
    async def country_menu(callback: CallbackQuery, session: AsyncSession) -> None:
        current = {s.params["country"]: s for s in await sources_repo.list_all(session)
                   if s.kind == "threads" and "country" in s.params}
        buttons = []
        for code, (name, *_) in COUNTRIES.items():
            source = current.get(code)
            if source:
                buttons.append(_btn(("✅ " if source.enabled else "⏸ ") + name, "open", source.id))
            else:
                buttons.append(_btn("＋ " + name, "threads_country", arg=code))
        rows = [buttons[i:i+2] for i in range(0, len(buttons), 2)]
        rows.append([_btn("« К списку", "list")])
        text = "Threads · выберите страну. Поиск по словам в публикациях, точное место работы определяется при разборе."
        if get_adapter("threads").not_ready_reason():
            text += "\n⚠️ На сервере нет THREADS_ACCESS_TOKEN. Нужен доступ threads_keyword_search."
        await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        await callback.answer()

    @router.callback_query(Src.filter(F.action == "threads_country"))
    async def country_preview(callback: CallbackQuery, callback_data: Src, state: FSMContext) -> None:
        await callback.answer("Проверяю доступ к Threads…")
        await preview(callback.message, state, "threads", {"country": callback_data.arg})

    @router.callback_query(Src.filter(F.action == "add_kind"))
    async def add_kind(callback: CallbackQuery, callback_data: Src, state: FSMContext) -> None:
        state_and_prompt = {
            "hh": (
                AddSource.hh_text,
                "🔎 Пришли поисковый запрос, например «бухгалтер» или «Python developer».\nИщу в названиях вакансий.",
            ),
            "rss": (AddSource.rss_url, "📰 Пришли ссылку на RSS-ленту, например https://career.habr.com/vacancies/rss"),
            "telegram": (
                AddSource.tg_channel,
                "✈️ Пришли публичный канал: @username или ссылку t.me/username.\n"
                "Читаю через веб-превью t.me/s/, поэтому закрытые каналы пока не подойдут.",
            ),
            "threads_search": (AddSource.threads_search, "🔎 Введи один запрос для поиска свежих постов Threads, например «вакансии Тбилиси». Не отправляй токен в чат."),
            "threads": (AddSource.threads_user, "🧵 Пришли аккаунт Threads: @username или ссылку threads.net/@username"),
        }
        new_state, prompt = state_and_prompt[callback_data.arg]
        await state.set_state(new_state)
        await callback.message.answer(prompt, reply_markup=kb.cancel_menu())
        await callback.answer()

    @router.message(StateFilter(AddSource), F.text == kb.BTN_CANCEL)
    async def add_cancel_text(message: Message, state: FSMContext) -> None:
        await state.clear()
        await send_admin_menu(message, kind)

    @router.message(AddSource.hh_text, F.text)
    async def add_hh_text(message: Message, state: FSMContext) -> None:
        await state.update_data(kind="hh", params={"text": message.text.strip()})
        await state.set_state(AddSource.hh_area)
        rows = [[_btn(name, "area", arg=code)] for code, name in AREAS.items()]
        rows.append([_btn("Все регионы", "area", arg="all")])
        await message.answer(
            "Где искать? Выбери регион или пришли его номер из https://api.hh.ru/areas",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )

    async def preview(message: Message, state: FSMContext, kind: str, params: dict) -> None:
        adapter = get_adapter(kind)
        try:
            params = adapter.clean_params(params)
            reason = adapter.not_ready_reason()
            items = [] if reason else await adapter.fetch(params, limit=PREVIEW_LIMIT)
        except SourceError as e:
            await message.answer(f"⚠️ {escape(str(e))}\nПопробуй ещё раз или нажми «Отмена».")
            return
        await state.update_data(kind=kind, params=params)
        await state.set_state(AddSource.confirm)
        if reason:
            text = (
                f"⚠️ {escape(reason)}.\n\nИсточник можно подключить уже сейчас: сбор начнётся, "
                "когда всё будет настроено, а до тех пор ошибка видна в карточке источника. Подключаем?"
            )
        elif items:
            examples = "\n".join(f"• {escape(item.title)}" for item in items)
            text = f"Проверил источник, вот что там сейчас:\n{examples}\n\nПодключаем?"
        else:
            text = "Источник отвечает, но свежих записей сейчас нет. Всё равно подключить?"
        await message.answer(
            text,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("✅ Подключить", "save"), _btn("❌ Отмена", "cancel_add")]]
            ),
        )

    @router.callback_query(AddSource.hh_area, Src.filter(F.action == "area"))
    async def add_hh_area_button(callback: CallbackQuery, callback_data: Src, state: FSMContext) -> None:
        data = await state.get_data()
        areas = [] if callback_data.arg == "all" else [callback_data.arg]
        await callback.answer("Проверяю…")
        await preview(callback.message, state, "hh", {**data["params"], "areas": areas})

    @router.message(AddSource.hh_area, F.text)
    async def add_hh_area_text(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        areas = [a for a in message.text.replace(",", " ").split() if a]
        await preview(message, state, "hh", {**data["params"], "areas": areas})

    @router.message(AddSource.rss_url, F.text)
    async def add_rss_url(message: Message, state: FSMContext) -> None:
        await preview(message, state, "rss", {"url": message.text.strip()})

    @router.message(AddSource.tg_channel, F.text)
    async def add_tg_channel(message: Message, state: FSMContext) -> None:
        await preview(message, state, "telegram", {"channel": message.text})

    @router.message(AddSource.threads_search, F.text)
    async def search_threads(message: Message, state: FSMContext) -> None:
        await preview(message, state, "threads", {"query": message.text})

    @router.message(AddSource.threads_user, F.text)
    async def add_threads_user(message: Message, state: FSMContext) -> None:
        await preview(message, state, "threads", {"username": message.text})

    @router.callback_query(AddSource.confirm, Src.filter(F.action == "save"))
    async def add_save(
        callback: CallbackQuery, state: FSMContext, session: AsyncSession, config: Config
    ) -> None:
        data = await state.get_data()
        await state.clear()
        adapter = get_adapter(data["kind"])
        title = f"{adapter.name}: {adapter.describe(data['params'])}"[:256]
        if data["kind"] == "threads" and "country" in data["params"]:
            for current in await sources_repo.list_all(session):
                if current.kind == "threads" and current.params == data["params"]:
                    await callback.answer("Страна уже подключена. Откройте её в списке источников.", show_alert=True)
                    return
        s = await sources_repo.create(session, data["kind"], title, data["params"], callback.from_user.id)
        await ensure_task(session, COLLECT, {"source_id": s.id})
        if s.kind == "threads":
            if "country" in s.params:
                s.interval_minutes = 360
            await session.commit()
            if not adapter.not_ready_reason():
                await kick.kick_tick()
        log.info("Админ %s подключил источник %s (%s)", callback.from_user.id, s.id, title)
        await callback.message.edit_text(f"✅ Источник подключён, первый сбор в очереди{_when(config)}.")
        await callback.message.answer(await card_text(session, s, config), reply_markup=await source_markup(session, s))
        await send_admin_menu(callback.message, kind)
        await callback.answer()

    @router.callback_query(Src.filter(F.action == "cancel_add"))
    async def add_cancel(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.message.edit_text("Подключение отменено.")
        await send_admin_menu(callback.message, kind)
        await callback.answer()

    # --- Вакансии ---

    @router.message(F.text == kb.BTN_VACANCIES)
    async def vacancies_summary(message: Message, session: AsyncSession) -> None:
        data = await vacancies_repo.stats(session)
        lines = [
            "💼 <b>Вакансии</b>\n",
            f"Уникальных: <b>{data['unique']}</b> (новых за 24 ч: {data['unique_1d']})",
            f"Склеено дублей: {data['duplicates']}",
            f"Ждут разбора: {data['pending']} · не вакансии: {data['not_vacancy']} · ошибок: {data['errors']}",
            f"Разобрано за 24 ч: {data['parsed_1d']} постов, ${data['cost_1d']:.2f}",
            f"Адаптаций CV за 24 ч: {data['ai_jobs_1d']}, ${data['ai_cost_1d']:.2f}",
        ]
        if data["by_category"]:
            cats = ", ".join(f"{CATEGORY_TITLES.get(c, c)} {n}" for c, n in data["by_category"])
            lines.append(f"По категориям: {cats}")
        await message.answer("\n".join(lines))
        latest = await vacancies_repo.latest(session)
        if latest:
            await message.answer(
                "Последние:\n\n" + "\n\n".join(short(v) for v in latest),
                disable_web_page_preview=True,
            )

    return router
