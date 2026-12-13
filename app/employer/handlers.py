"""Бот работодателей: регистрация компании, размещение вакансий, кабинет, отклики."""

import logging
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.moderation import moderation_card, moderation_markup
from app.admin.views import send_admin_menu
from app.core.config import Config
from app.core.handlers import PROFANE, cmd_myid, profanity_reply
from app.core.models import BotKind, Employer, Sphere, Vacancy, utcnow
from app.core.repo import employer as repo
from app.core.utils import fmt_date
from app.core.vacancy_text import full
from app.employer import channel
from app.seeker import contacts as seeker_contacts
from app.seeker import spheres
from app.employer.parse import MIN_TEXT, parse_vacancy
from app.seeker.filters import FORMAT_TITLES, parse_salary

log = logging.getLogger(__name__)

BTN_POST = "📝 Разместить вакансию"
BTN_MY = "📋 Мои вакансии"
BTN_RESPONSES = "👥 Отклики"
BTN_COMPANY = "🏢 Компания"
BTN_ABOUT = "ℹ️ О сервисе"
BTN_CANCEL = "❌ Отмена"

ORG_TYPES = {"employer": "Работодатель", "agency": "Кадровое агентство"}
EDIT_FIELDS = {"title": "Должность", "city": "Город", "salary": "Зарплата", "format": "Формат", "category": "Сфера"}


class EmpCb(CallbackData, prefix="emp"):
    action: str
    id: int = 0
    arg: str = ""


class Reg(StatesGroup):
    org_type = State()
    company = State()
    contact_name = State()
    contact = State()
    website = State()


class Post(StatesGroup):
    text = State()
    edit_text = State()


def _btn(text: str, action: str, id: int = 0, arg: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=EmpCb(action=action, id=id, arg=arg).pack())


def _inline(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def user_menu() -> ReplyKeyboardMarkup:
    rows = [[BTN_POST, BTN_MY], [BTN_RESPONSES, BTN_COMPANY], [BTN_ABOUT]]
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t) for t in row] for row in rows], resize_keyboard=True
    )


def cancel_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BTN_CANCEL)]], resize_keyboard=True)


async def show_home(message: Message, is_admin: bool) -> None:
    if is_admin:
        await send_admin_menu(message, BotKind.EMPLOYER)
        return
    await message.answer(
        f"Здравствуйте, {escape(message.from_user.first_name)}! 👋\n\n"
        "Это iwilljobyou для работодателей и агентств. Пришлите текст вакансии — мы разберём его, "
        "проверим и опубликуем в канале и в подборках соискателей. Отклики придут сюда.",
        reply_markup=user_menu(),
    )


# --- Регистрация компании ---


async def start_registration(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(Reg.org_type)
    await message.answer(
        "Сначала пара вопросов о компании. Вы работодатель или кадровое агентство?",
        reply_markup=_inline([_btn(title, "org", arg=key) for key, title in ORG_TYPES.items()]),
    )


async def reg_org(callback: CallbackQuery, callback_data: EmpCb, state: FSMContext, db_user: Employer) -> None:
    db_user.org_type = callback_data.arg
    await state.set_state(Reg.company)
    await callback.message.edit_text(f"Тип — {ORG_TYPES.get(callback_data.arg, '')}")
    await callback.message.answer("Как называется компания или агентство?", reply_markup=cancel_menu())
    await callback.answer()


async def reg_company(message: Message, state: FSMContext, db_user: Employer) -> None:
    db_user.company = message.text.strip()[:256]
    await state.set_state(Reg.contact_name)
    await message.answer("Как вас зовут? Имя и должность, например «Анна, HR-менеджер».")


async def reg_contact_name(message: Message, state: FSMContext, db_user: Employer) -> None:
    db_user.contact_name = message.text.strip()[:256]
    await state.set_state(Reg.contact)
    await message.answer("Как с вами связаться? Телефон, email или Telegram.")


async def reg_contact(message: Message, state: FSMContext, db_user: Employer) -> None:
    db_user.contact = message.text.strip()[:256]
    await state.set_state(Reg.website)
    await message.answer("Сайт компании, если есть.", reply_markup=_inline([_btn("Сайта нет", "no_site")]))


def company_text(e: Employer) -> str:
    return (
        "🏢 <b>Компания</b>\n\n"
        f"{ORG_TYPES.get(e.org_type or '', 'Тип не указан')}: {escape(e.company or '—')}\n"
        f"Контактное лицо: {escape(e.contact_name or '—')}\n"
        f"Связь: {escape(e.contact or '—')}\n"
        f"Сайт: {escape(e.website or '—')}"
    )


async def _finish_registration(message: Message, state: FSMContext, db_user: Employer) -> None:
    await state.clear()
    db_user.registered_at = db_user.registered_at or utcnow()
    log.info("Работодатель %s зарегистрировал компанию %s", db_user.tg_id, db_user.company)
    await message.answer("✅ Готово! Теперь можно размещать вакансии.", reply_markup=user_menu())
    await message.answer(company_text(db_user))


async def reg_website(message: Message, state: FSMContext, db_user: Employer) -> None:
    db_user.website = message.text.strip()[:512]
    await _finish_registration(message, state, db_user)


async def reg_no_site(callback: CallbackQuery, state: FSMContext, db_user: Employer) -> None:
    db_user.website = None
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer()
    await _finish_registration(callback.message, state, db_user)


# --- Общие ---


async def cmd_start(message: Message, state: FSMContext, is_admin: bool, db_user: Employer) -> None:
    await state.clear()
    await show_home(message, is_admin)
    if not is_admin and db_user.registered_at is None:
        await start_registration(message, state)


async def cancel(message: Message, state: FSMContext, db_user: Employer) -> None:
    await state.clear()
    await message.answer("Отменил.", reply_markup=user_menu())
    if db_user.registered_at is None:
        await message.answer("Чтобы размещать вакансии, расскажите о компании: /start")


async def need_registration(message: Message, state: FSMContext, db_user: Employer) -> bool:
    if db_user.registered_at is not None:
        return False
    await start_registration(message, state)
    return True


# --- Размещение ---


def draft_markup(v: Vacancy) -> InlineKeyboardMarkup:
    return _inline(
        [_btn("📨 Отправить на модерацию", "submit", v.id)],
        [_btn("✏️ Изменить", "edit", v.id), _btn("🗑 Удалить", "delete", v.id)],
    )


async def post_start(
    message: Message, state: FSMContext, session: AsyncSession, db_user: Employer, config: Config
) -> None:
    await state.clear()
    if await need_registration(message, state, db_user):
        return
    if await repo.active_count(session, db_user.tg_id) >= config.employer_active_limit:
        await message.answer(
            f"Сейчас у вас {config.employer_active_limit} активных вакансий — это максимум. "
            f"Закройте одну в «{BTN_MY}», чтобы разместить новую."
        )
        return
    await state.set_state(Post.text)
    await message.answer(
        "Пришлите текст вакансии целиком одним сообщением: должность, задачи, требования, условия, "
        "зарплату и город. Я разберу его и покажу, как вакансия будет выглядеть.",
        reply_markup=cancel_menu(),
    )


async def post_text(message: Message, state: FSMContext, session: AsyncSession, db_user: Employer) -> None:
    text = message.text.strip()
    if len(text) < MIN_TEXT:
        await message.answer("Слишком коротко. Пришлите полный текст вакансии.")
        return
    await message.answer("⏳ Разбираю вакансию…")
    try:
        card = await parse_vacancy(text, db_user)
    except Exception:
        log.exception("Не удалось разобрать вакансию работодателя %s", db_user.tg_id)
        await message.answer("Не получилось разобрать текст, попробуйте ещё раз чуть позже.")
        return
    if card is None:
        await message.answer("Это не похоже на вакансию. Пришлите текст с должностью и условиями.")
        return
    vacancy = await repo.create_draft(session, db_user, card, text)
    await state.clear()
    await message.answer("Так вакансия будет выглядеть:", reply_markup=user_menu())
    await message.answer(full(vacancy), reply_markup=draft_markup(vacancy), disable_web_page_preview=True)


async def notify_admins(bot: Bot, config: Config, vacancy: Vacancy, employer: Employer) -> None:
    for admin_id in config.admin_ids:
        try:
            await bot.send_message(
                admin_id,
                moderation_card(vacancy, employer),
                reply_markup=moderation_markup(vacancy.id),
                disable_web_page_preview=True,
            )
        except TelegramAPIError:
            # Админ ещё не открывал бота работодателей — увидит вакансию в «🗂 Модерация»
            pass


async def submit(
    callback: CallbackQuery,
    callback_data: EmpCb,
    session: AsyncSession,
    db_user: Employer,
    config: Config,
    bot: Bot,
) -> None:
    vacancy = await repo.own(session, db_user.tg_id, callback_data.id)
    if vacancy is None or vacancy.status not in ("draft", "rejected"):
        await callback.answer("Эту вакансию уже нельзя отправить", show_alert=True)
        return
    if await repo.active_count(session, db_user.tg_id) >= config.employer_active_limit:
        await callback.answer("Достигнут лимит активных вакансий", show_alert=True)
        return
    vacancy.status = "pending"
    await session.commit()
    log.info("Вакансия %s отправлена на модерацию", vacancy.id)
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer("📨 Отправили на модерацию. Обычно проверяем в течение дня — сообщим результат.")
    await callback.answer()
    await notify_admins(bot, config, vacancy, db_user)


async def delete(callback: CallbackQuery, callback_data: EmpCb, session: AsyncSession, db_user: Employer) -> None:
    vacancy = await repo.own(session, db_user.tg_id, callback_data.id)
    if vacancy is None or vacancy.status not in ("draft", "rejected", "pending"):
        await callback.answer("Опубликованную вакансию нельзя удалить — закройте её", show_alert=True)
        return
    await session.delete(vacancy)
    await callback.message.edit_text("🗑 Вакансия удалена.")
    await callback.answer()


async def close(
    callback: CallbackQuery,
    callback_data: EmpCb,
    session: AsyncSession,
    db_user: Employer,
    config: Config,
    bot: Bot,
) -> None:
    vacancy = await repo.own(session, db_user.tg_id, callback_data.id)
    if vacancy is None or vacancy.status != "published":
        await callback.answer("Вакансия не опубликована", show_alert=True)
        return
    vacancy.status = "closed"
    await channel.mark_closed(bot, config, vacancy, await spheres.title_of(session, vacancy.sphere_id))
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer("🔒 Вакансия закрыта: она больше не показывается соискателям.")
    await callback.answer()


# --- Правка черновика ---


async def edit_menu(callback: CallbackQuery, callback_data: EmpCb, session: AsyncSession, db_user: Employer) -> None:
    vacancy = await repo.own(session, db_user.tg_id, callback_data.id)
    if vacancy is None or vacancy.status not in ("draft", "rejected"):
        await callback.answer("Эту вакансию уже нельзя изменить", show_alert=True)
        return
    buttons = [_btn(title, "field", vacancy.id, key) for key, title in EDIT_FIELDS.items()]
    await callback.message.edit_reply_markup(reply_markup=_inline(buttons[:3], buttons[3:]))
    await callback.answer()


async def edit_field(
    callback: CallbackQuery, callback_data: EmpCb, state: FSMContext, session: AsyncSession, db_user: Employer
) -> None:
    vacancy = await repo.own(session, db_user.tg_id, callback_data.id)
    if vacancy is None or vacancy.status not in ("draft", "rejected"):
        await callback.answer("Эту вакансию уже нельзя изменить", show_alert=True)
        return
    field = callback_data.arg
    await callback.answer()
    if field == "format":
        buttons = [_btn(title, "set", vacancy.id, f"schedule={key}") for key, title in FORMAT_TITLES.items()]
        await callback.message.answer("Формат работы:", reply_markup=_inline(buttons))
        return
    if field == "category":
        buttons = [_btn(x.title, "set", vacancy.id, f"sphere={x.id}") for x in await spheres.visible(session)]
        rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
        await callback.message.answer("Сфера:", reply_markup=_inline(*rows))
        return
    await state.set_state(Post.edit_text)
    await state.update_data(vacancy_id=vacancy.id, field=field)
    hints = {
        "title": "Новая должность:",
        "city": "Город:",
        "salary": "Зарплата в месяц, например «от 150 000» или «$2000-3000»:",
    }
    await callback.message.answer(hints[field], reply_markup=cancel_menu())


async def edit_text(message: Message, state: FSMContext, session: AsyncSession, db_user: Employer) -> None:
    data = await state.get_data()
    vacancy = await repo.own(session, db_user.tg_id, data.get("vacancy_id", 0))
    if vacancy is None:
        await state.clear()
        return
    value = message.text.strip()
    field = data.get("field")
    if field == "title":
        vacancy.title = value[:512]
    elif field == "city":
        vacancy.city = value[:128]
    elif field == "salary":
        amounts = [a for a in (parse_salary(part) for part in value.replace("—", "-").split("-")) if a]
        if not amounts:
            await message.answer("Не понял сумму. Например «от 150 000» или «$2000-3000».")
            return
        vacancy.salary_min, vacancy.salary_currency = amounts[0]
        vacancy.salary_max = amounts[1][0] if len(amounts) > 1 else None
        vacancy.salary_period = "month"
    await state.clear()
    await message.answer("Сохранил.", reply_markup=user_menu())
    await message.answer(full(vacancy), reply_markup=draft_markup(vacancy), disable_web_page_preview=True)


async def set_choice(callback: CallbackQuery, callback_data: EmpCb, session: AsyncSession, db_user: Employer) -> None:
    vacancy = await repo.own(session, db_user.tg_id, callback_data.id)
    if vacancy is None or vacancy.status not in ("draft", "rejected"):
        await callback.answer("Эту вакансию уже нельзя изменить", show_alert=True)
        return
    # «:» — разделитель callback_data в aiogram, поэтому поле и значение через «=»
    field, _, value = callback_data.arg.partition("=")
    if field == "schedule" and value in FORMAT_TITLES:
        vacancy.schedule = value
    elif field == "sphere" and value.isdigit():
        sphere = await session.get(Sphere, int(value))
        if sphere is None or sphere.hidden:
            await callback.answer("Этой сферы больше нет", show_alert=True)
            return
        vacancy.sphere_id = sphere.id
    await callback.message.edit_text("Сохранил.")
    await callback.message.answer(full(vacancy), reply_markup=draft_markup(vacancy), disable_web_page_preview=True)
    await callback.answer()


# --- Кабинет ---


def vacancy_status(v: Vacancy, config: Config) -> str:
    status = repo.STATUS_TITLES.get(v.status, v.status)
    if v.status == "published" and v.expires_at:
        status += f" до {fmt_date(v.expires_at, config.tz)}"
    if v.status == "rejected" and v.reject_reason:
        status += f": {escape(v.reject_reason)}"
    return status


async def my_vacancies(
    message: Message, state: FSMContext, session: AsyncSession, db_user: Employer, config: Config
) -> None:
    await state.clear()
    if await need_registration(message, state, db_user):
        return
    items = await repo.list_for(session, db_user.tg_id)
    if not items:
        await message.answer(f"Вакансий пока нет. Нажмите «{BTN_POST}».")
        return
    counts = await repo.applications_counts(session, [v.id for v in items])
    lines = ["📋 <b>Мои вакансии</b>\n"]
    for v in items:
        lines.append(f"• {escape(v.title)} — {vacancy_status(v, config)}, откликов: {counts.get(v.id, 0)}")
    rows = [[_btn(v.title[:50], "open", v.id)] for v in items]
    await message.answer("\n".join(lines), reply_markup=_inline(*rows))


def vacancy_actions(v: Vacancy, responses: int) -> InlineKeyboardMarkup | None:
    if v.status in ("draft", "rejected"):
        return draft_markup(v)
    if v.status == "pending":
        return _inline([_btn("🗑 Отозвать", "delete", v.id)])
    if v.status == "published":
        return _inline([_btn(f"👥 Отклики ({responses})", "responses", v.id), _btn("🔒 Закрыть", "close", v.id)])
    if responses:
        return _inline([_btn(f"👥 Отклики ({responses})", "responses", v.id)])
    return None


async def open_vacancy(
    callback: CallbackQuery, callback_data: EmpCb, session: AsyncSession, db_user: Employer, config: Config
) -> None:
    vacancy = await repo.own(session, db_user.tg_id, callback_data.id)
    if vacancy is None:
        await callback.answer("Вакансия не найдена", show_alert=True)
        return
    count = (await repo.applications_counts(session, [vacancy.id])).get(vacancy.id, 0)
    text = f"{vacancy_status(vacancy, config)}\n\n{full(vacancy)}"
    link = channel.post_url(config, vacancy)
    if link:
        text += f'\n\n<a href="{link}">Пост в канале</a>'
    await callback.message.answer(text, reply_markup=vacancy_actions(vacancy, count), disable_web_page_preview=True)
    await callback.answer()


def candidate_line(application, vacancy, seeker, config: Config) -> str:
    name = escape(seeker.full_name or "без имени")
    contacts = seeker_contacts.summary(seeker) or "контакты в карточке"
    return (
        f"• {fmt_date(application.created_at, config.tz)} · <b>{name}</b> — {escape(contacts)}\n"
        f"  на «{escape(vacancy.title)}»"
    )


async def _send_responses(
    message: Message, session: AsyncSession, employer: Employer, config: Config, vacancy_id: int | None
) -> None:
    rows = await repo.applications_for(session, employer.tg_id, vacancy_id=vacancy_id)
    if not rows:
        await message.answer("Откликов пока нет. Как только кто-то откликнется, карточка кандидата придёт сюда.")
        return
    lines = ["👥 <b>Отклики</b>\n"] + [candidate_line(a, v, s, config) for a, v, s in rows]
    lines.append("\nКарточки кандидатов с резюме приходили сюда отдельными сообщениями.")
    await message.answer("\n".join(lines))


async def responses(
    message: Message, state: FSMContext, session: AsyncSession, db_user: Employer, config: Config
) -> None:
    await state.clear()
    if await need_registration(message, state, db_user):
        return
    await _send_responses(message, session, db_user, config, None)


async def vacancy_responses(
    callback: CallbackQuery, callback_data: EmpCb, session: AsyncSession, db_user: Employer, config: Config
) -> None:
    if await repo.own(session, db_user.tg_id, callback_data.id) is None:
        await callback.answer("Вакансия не найдена", show_alert=True)
        return
    await callback.answer()
    await _send_responses(callback.message, session, db_user, config, callback_data.id)


async def company(message: Message, state: FSMContext, db_user: Employer) -> None:
    await state.clear()
    if await need_registration(message, state, db_user):
        return
    await message.answer(company_text(db_user), reply_markup=_inline([_btn("✏️ Изменить", "reg")]))


async def company_edit(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await start_registration(callback.message, state)


async def about(message: Message, state: FSMContext, config: Config) -> None:
    await state.clear()
    text = (
        "ℹ️ <b>iwilljobyou</b>: вакансии проходят модерацию, публикуются в нашем канале и рассылаются "
        "соискателям, которым они подходят. Отклики с резюме кандидатов приходят сюда.\n"
        f"Одновременно можно держать до {config.employer_active_limit} вакансий, каждая висит "
        f"{config.vacancy_days} дней. Сейчас размещение бесплатное."
    )
    if config.channel_url:
        text += f'\n\n<a href="{config.channel_url}">Наш канал</a>'
    await message.answer(text)


async def fallback(message: Message, is_admin: bool) -> None:
    await show_home(message, is_admin)


def make_router() -> Router:
    router = Router(name="employer")
    m, cb = router.message, router.callback_query

    m(CommandStart())(cmd_start)
    m(Command("myid"))(cmd_myid)
    m(StateFilter(Reg, Post), F.text == BTN_CANCEL)(cancel)

    # Кнопки меню работают из любого состояния и сбрасывают его
    m(F.text == BTN_POST)(post_start)
    m(F.text == BTN_MY)(my_vacancies)
    m(F.text == BTN_RESPONSES)(responses)
    m(F.text == BTN_COMPANY)(company)
    m(F.text == BTN_ABOUT)(about)
    m(PROFANE)(profanity_reply)

    m(Reg.company, F.text)(reg_company)
    m(Reg.contact_name, F.text)(reg_contact_name)
    m(Reg.contact, F.text)(reg_contact)
    m(Reg.website, F.text)(reg_website)
    m(Post.text, F.text)(post_text)
    m(Post.edit_text, F.text)(edit_text)

    cb(EmpCb.filter(F.action == "org"))(reg_org)
    cb(EmpCb.filter(F.action == "no_site"))(reg_no_site)
    cb(EmpCb.filter(F.action == "reg"))(company_edit)
    cb(EmpCb.filter(F.action == "submit"))(submit)
    cb(EmpCb.filter(F.action == "delete"))(delete)
    cb(EmpCb.filter(F.action == "close"))(close)
    cb(EmpCb.filter(F.action == "edit"))(edit_menu)
    cb(EmpCb.filter(F.action == "field"))(edit_field)
    cb(EmpCb.filter(F.action == "set"))(set_choice)
    cb(EmpCb.filter(F.action == "open"))(open_vacancy)
    cb(EmpCb.filter(F.action == "responses"))(vacancy_responses)

    # Последним: ловит любое сообщение
    m()(fallback)
    return router
