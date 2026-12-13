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
from app.core.models import BotKind, Source
from app.core.repo import sources as sources_repo
from app.core.repo import vacancies as vacancies_repo
from app.core.utils import fmt_dt
from app.core.vacancy_text import CATEGORY_TITLES, short
from app.pipeline.collect import COLLECT, ensure_task
from app.sources.base import SourceError
from app.sources.hh import AREAS
from app.sources.registry import get_adapter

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
    confirm = State()


def _btn(text: str, action: str, id: int = 0, arg: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=Src(action=action, id=id, arg=arg).pack())


def _when(config: Config) -> str:
    """Когда фоновая задача начнёт выполняться: на Vercel — на ближайшем тике."""
    return f", начнётся в течение ~{config.tick_interval_minutes} мин" if config.tick_interval_minutes else ""


def _interval_text(minutes: int) -> str:
    return f"{minutes} мин" if minutes < 60 else f"{minutes // 60} ч"


def list_markup(items: list[Source]) -> InlineKeyboardMarkup:
    rows = [[_btn(f"{'✅' if s.enabled else '⏸'} {s.title}"[:60], "open", s.id)] for s in items]
    rows.append([_btn("➕ Добавить источник", "add")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def card_markup(s: Source) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn("⏸ Выключить" if s.enabled else "▶️ Включить", "toggle", s.id),
                _btn("🔄 Собрать сейчас", "run", s.id),
            ],
            [
                _btn(f"⏱ Каждые {_interval_text(s.interval_minutes)}", "interval", s.id),
                _btn(f"📣 В канал: {'да' if s.publish_to_channel else 'нет'}", "channel", s.id),
            ],
            [_btn("🗑 Удалить", "delete", s.id), _btn("« К списку", "list")],
        ]
    )


async def card_text(session: AsyncSession, s: Source, config: Config) -> str:
    adapter = get_adapter(s.kind)
    totals = await sources_repo.totals(session, s.id)
    lines = [
        f"🔌 <b>{escape(s.title)}</b>",
        f"Тип: {adapter.name} · {escape(adapter.describe(s.params))}",
        f"Статус: {'✅ включён' if s.enabled else '⏸ выключен'}",
        f"Сбор: каждые {_interval_text(s.interval_minutes)}",
    ]
    if s.last_run_at:
        lines.append(f"Последний сбор: {fmt_dt(s.last_run_at, config.tz)}, новых {s.last_new}")
    else:
        lines.append("Последний сбор: ещё не было")
    if s.last_error:
        lines.append(f"⚠️ Ошибка: {escape(s.last_error)}")
    lines.append(f"Собрано: {totals['posts']} записей → {totals['unique']} уникальных вакансий")
    lines.append(f"Публикация в канал: {'да' if s.publish_to_channel else 'нет'} (канал подключим на этапе 5)")
    return "\n".join(lines)


def make_sources_router(kind: BotKind) -> Router:
    router = Router(name=f"admin-sources-{kind.value}")
    router.message.filter(IsAdmin())
    router.callback_query.filter(IsAdmin())

    async def show_list(target: Message, session: AsyncSession, edit: bool = False) -> None:
        items = await sources_repo.list_all(session)
        text = "🔌 <b>Источники вакансий</b>\n\n"
        text += "Нажми на источник, чтобы настроить его." if items else "Пока ни одного источника."
        if edit:
            await target.edit_text(text, reply_markup=list_markup(items))
        else:
            await target.answer(text, reply_markup=list_markup(items))

    @router.message(F.text == kb.BTN_SOURCES)
    async def sources_menu(message: Message, state: FSMContext, session: AsyncSession) -> None:
        await state.clear()
        await show_list(message, session)

    @router.callback_query(Src.filter(F.action == "list"))
    async def back_to_list(callback: CallbackQuery, session: AsyncSession) -> None:
        await show_list(callback.message, session, edit=True)
        await callback.answer()

    @router.callback_query(Src.filter(F.action.in_({"open", "toggle", "interval", "channel", "run"})))
    async def source_action(
        callback: CallbackQuery, callback_data: Src, session: AsyncSession, config: Config
    ) -> None:
        s = await sources_repo.get(session, callback_data.id)
        if s is None:
            await callback.answer("Источник уже удалён", show_alert=True)
            return
        notice = None
        if callback_data.action == "toggle":
            s.enabled = not s.enabled
            notice = "Включён" if s.enabled else "Выключен"
        elif callback_data.action == "interval":
            i = INTERVALS.index(s.interval_minutes) if s.interval_minutes in INTERVALS else -1
            s.interval_minutes = INTERVALS[(i + 1) % len(INTERVALS)]
        elif callback_data.action == "channel":
            s.publish_to_channel = not s.publish_to_channel
        elif callback_data.action == "run":
            queued = await ensure_task(session, COLLECT, {"source_id": s.id})
            notice = ("Сбор поставлен в очередь" if queued else "Сбор уже в очереди") + _when(config)
        if callback_data.action != "open":
            log.info("Админ %s: источник %s → %s", callback.from_user.id, s.id, callback_data.action)
        await callback.message.edit_text(await card_text(session, s, config), reply_markup=card_markup(s))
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
                    [_btn("🧵 Аккаунт Threads", "add_kind", arg="threads")],
                    [_btn("« Назад", "list")],
                ]
            ),
        )
        await callback.answer()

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
        s = await sources_repo.create(session, data["kind"], title, data["params"], callback.from_user.id)
        await ensure_task(session, COLLECT, {"source_id": s.id})
        log.info("Админ %s подключил источник %s (%s)", callback.from_user.id, s.id, title)
        await callback.message.edit_text(f"✅ Источник подключён, первый сбор в очереди{_when(config)}.")
        await callback.message.answer(await card_text(session, s, config), reply_markup=card_markup(s))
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
