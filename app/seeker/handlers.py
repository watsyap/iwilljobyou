import logging
import re
from html import escape
from pathlib import PurePath

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Document, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.views import send_admin_menu
from app.core.config import Config
from app.core.handlers import PROFANE, cmd_myid, profanity_reply
from app.core.models import BotKind, CVFile, Seeker, Vacancy, utcnow
from app.core.repo import seeker as repo
from app.core.utils import display_name, fmt_date, fmt_dt
from app.core.vacancy_text import full, how_to_apply
from app.jobs import cv as cv_jobs
from app.jobs import employer as employer_jobs
from app.jobs import kick
from app.pipeline import match
from app.seeker import contacts, filters
from app.seeker.keyboards import (
    BTN_ABOUT,
    BTN_APPLICATIONS,
    BTN_CANCEL,
    BTN_CONTACTS,
    BTN_CV,
    BTN_FILTERS,
    BTN_PROFILE,
    BTN_VACANCIES,
    SeekerCb,
    btn,
    cancel_menu,
    inline,
    user_menu,
    vacancy_markup,
)

log = logging.getLogger(__name__)

CV_EXTENSIONS = {".pdf", ".doc", ".docx"}
CV_MAX_BYTES = 20 * 1024 * 1024  # больше бот не сможет скачать из Telegram
FEED_PAGE = 5
APPS_PAGE = 10

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
TG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")


class CVUpload(StatesGroup):
    waiting = State()
    confirm = State()


class Contacts(StatesGroup):
    email = State()
    telegram = State()
    phone = State()
    other = State()


async def show_home(message: Message, is_admin: bool) -> None:
    if is_admin:
        await send_admin_menu(message, BotKind.SEEKER)
        return
    await message.answer(
        f"Привет, {escape(message.from_user.first_name)}! 👋\n\n"
        "Здесь свежие вакансии из каналов и с сайтов.\n"
        f"• {BTN_VACANCIES} — лента, откликайся прямо из неё\n"
        f"• {BTN_CV} — загрузи резюме\n"
        f"• {BTN_CONTACTS} — email и Telegram для работодателей",
        reply_markup=user_menu(),
    )


async def cmd_start(
    message: Message,
    state: FSMContext,
    is_admin: bool,
    db_user: Seeker,
    config: Config,
    session: AsyncSession,
    command: CommandObject,
) -> None:
    await state.clear()
    # Переход из канала: t.me/<бот>?start=vac_123
    if command.args and command.args.startswith("vac_") and command.args[4:].isdigit():
        await show_vacancy(message, session, int(command.args[4:]))
        return
    await show_home(message, is_admin)
    # Новичку (и тем, кто зарегистрировался до появления фильтров) — короткая анкета
    if not is_admin and db_user.onboarded_at is None:
        await filters.start_wizard(message, state, db_user, config, session)


async def cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Отменил.", reply_markup=user_menu())


# --- Профиль ---


def _cv_label(cv: CVFile, config: Config) -> str:
    return f"{escape(cv.file_name or 'файл')} от {fmt_date(cv.uploaded_at, config.tz)}"


async def profile(
    message: Message, state: FSMContext, session: AsyncSession, db_user: Seeker, config: Config
) -> None:
    await state.clear()
    cv = await repo.current_cv(session, db_user.tg_id)
    applied = await repo.applications_count(session, db_user.tg_id)
    trial = (
        f"активен до {fmt_dt(db_user.trial_until, config.tz)}"
        if db_user.trial_until > utcnow()
        else "закончился"
    )
    await message.answer(
        "👤 <b>Мой профиль</b>\n\n"
        f"Имя: {display_name(db_user.full_name, db_user.username)}\n"
        f"Контакты: {escape(contacts.summary(db_user)) or 'не указаны'}\n"
        f"CV: {_cv_label(cv, config) if cv else 'не загружено'}\n"
        f"Откликов: {applied}\n"
        f"С нами с: {fmt_date(db_user.created_at, config.tz)}\n"
        f"Пробный период ({config.trial_days} дн.): {trial}\n"
        f"Фильтры и время подборки — в «{BTN_FILTERS}»"
    )


# --- CV ---


async def ask_cv(message: Message, state: FSMContext) -> None:
    await state.set_state(CVUpload.waiting)
    await message.answer("📄 Пришли резюме файлом: PDF или DOCX, до 20 МБ.", reply_markup=cancel_menu())


async def cv_menu(
    message: Message, state: FSMContext, session: AsyncSession, db_user: Seeker, config: Config
) -> None:
    await state.clear()
    cv = await repo.current_cv(session, db_user.tg_id)
    if cv is None:
        await ask_cv(message, state)
        return
    versions = await repo.cv_count(session, db_user.tg_id)
    caption = f"📄 Твоё текущее CV: {_cv_label(cv, config)}"
    if versions > 1:
        caption += f"\nПредыдущих версий в истории: {versions - 1}"
    await message.answer_document(
        cv.file_id, caption=caption, reply_markup=inline([btn("🔄 Загрузить новое CV", "cv_new")])
    )


async def cv_new(callback: CallbackQuery, state: FSMContext) -> None:
    await ask_cv(callback.message, state)
    await callback.answer()


def _cv_problem(doc: Document) -> str | None:
    if PurePath(doc.file_name or "").suffix.lower() not in CV_EXTENSIONS:
        return "Нужен файл PDF или DOCX."
    if doc.file_size and doc.file_size > CV_MAX_BYTES:
        return "Файл больше 20 МБ, такой бот не примет. Сожми PDF и пришли ещё раз."
    return None


async def _save_cv(session: AsyncSession, seeker_id: int, doc: dict) -> None:
    await repo.save_cv(
        session,
        seeker_id,
        file_id=doc["file_id"],
        file_unique_id=doc["file_unique_id"],
        file_name=doc.get("file_name"),
        mime_type=doc.get("mime_type"),
        file_size=doc.get("file_size"),
    )
    log.info("Соискатель %s загрузил CV %s", seeker_id, doc.get("file_name"))


async def cv_received(message: Message, state: FSMContext, session: AsyncSession, db_user: Seeker) -> None:
    problem = _cv_problem(message.document)
    if problem:
        await message.answer(problem)
        return
    await _save_cv(session, db_user.tg_id, message.document.model_dump())
    await state.clear()
    await message.answer(
        f"✅ CV сохранено. Посмотреть или заменить его можно в «{BTN_CV}».", reply_markup=user_menu()
    )


async def cv_not_a_file(message: Message) -> None:
    await message.answer("Пришли резюме именно файлом (PDF или DOCX) или нажми «Отмена».")


async def loose_document(message: Message, state: FSMContext) -> None:
    """Файл прислали без нажатия кнопки — уточняем, что это CV."""
    problem = _cv_problem(message.document)
    if problem:
        await message.answer(f"{problem} Если это резюме, загрузи его через «{BTN_CV}».")
        return
    await state.set_state(CVUpload.confirm)
    await state.update_data(document=message.document.model_dump())
    await message.answer(
        "Сохранить этот файл как твоё CV?",
        reply_markup=inline([btn("✅ Да, это CV", "cv_confirm"), btn("Нет", "cv_reject")]),
    )


async def cv_confirm(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: Seeker
) -> None:
    data = await state.get_data()
    await state.clear()
    if "document" not in data:
        await callback.answer("Файл уже не найден, пришли его ещё раз", show_alert=True)
        return
    await _save_cv(session, db_user.tg_id, data["document"])
    await callback.message.edit_text("✅ CV сохранено.")
    await callback.answer()


async def cv_reject(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.message.edit_text("Хорошо, файл не сохраняю.")
    await callback.answer()


# --- Контакты ---


def _contacts_text(user: Seeker) -> str:
    rows = contacts.html_lines(user, with_username=False)
    for label, field in (("Email", user.email), ("Telegram", user.contact_telegram), ("Телефон", user.phone)):
        if not field:
            rows.append(f"{label}: не указан")
    return "✉️ <b>Контакты для работодателей</b>\n\n" + "\n".join(rows)


def _contacts_markup(user: Seeker) -> InlineKeyboardMarkup:
    rows = [
        [btn("✉️ Email", "email"), btn("💬 Telegram", "telegram")],
        [btn("📱 Телефон", "phone"), btn("➕ Другой контакт", "other")],
    ]
    if user.phone:
        rows.append([btn("WhatsApp / MAX / Viber", "phone_apps"), btn("🗑 Телефон", "phone_del")])
    for i, item in enumerate(user.other_contacts or []):
        rows.append([btn(f"🗑 {item['label']}", "other_del", i)])
    return inline(*rows)


async def _show_contacts(message: Message, user: Seeker) -> None:
    await message.answer(_contacts_text(user), reply_markup=_contacts_markup(user))


async def contacts_menu(message: Message, state: FSMContext, db_user: Seeker) -> None:
    await state.clear()
    await _show_contacts(message, db_user)


async def ask_email(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Contacts.email)
    await callback.message.answer("Пришли email, например name@mail.ru", reply_markup=cancel_menu())
    await callback.answer()


async def email_received(message: Message, state: FSMContext, db_user: Seeker) -> None:
    email = message.text.strip()
    if len(email) > 256 or not EMAIL_RE.match(email):
        await message.answer("Это не похоже на email. Пример: name@mail.ru")
        return
    db_user.email = email
    await state.clear()
    await message.answer("✅ Email сохранён.", reply_markup=user_menu())
    await _show_contacts(message, db_user)


async def ask_telegram(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Contacts.telegram)
    await callback.message.answer("Пришли Telegram для связи, например @username", reply_markup=cancel_menu())
    if callback.from_user.username:
        await callback.message.answer(
            "Или используй ник этого аккаунта:",
            reply_markup=inline([btn(f"Взять @{callback.from_user.username}", "tg_mine")]),
        )
    await callback.answer()


def normalize_telegram(text: str) -> str | None:
    handle = text.strip().removeprefix("https://").removeprefix("http://").removeprefix("t.me/").lstrip("@")
    return f"@{handle}" if TG_RE.match(handle) else None


async def _save_telegram(message: Message, state: FSMContext, db_user: Seeker, handle: str) -> None:
    db_user.contact_telegram = handle
    await state.clear()
    await message.answer("✅ Telegram сохранён.", reply_markup=user_menu())
    await _show_contacts(message, db_user)


async def telegram_received(message: Message, state: FSMContext, db_user: Seeker) -> None:
    handle = normalize_telegram(message.text)
    if not handle:
        await message.answer("Ник в Telegram — от 5 символов: латиница, цифры и _. Пример: @ivan_petrov")
        return
    await _save_telegram(message, state, db_user, handle)


async def telegram_mine(callback: CallbackQuery, state: FSMContext, db_user: Seeker) -> None:
    handle = normalize_telegram(callback.from_user.username or "")
    if not handle:
        await callback.answer("У этого аккаунта нет ника в Telegram", show_alert=True)
        return
    await _save_telegram(callback.message, state, db_user, handle)
    await callback.answer()


BTN_SHARE_PHONE = "📱 Поделиться номером"


async def ask_phone(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Contacts.phone)
    keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_SHARE_PHONE, request_contact=True)], [KeyboardButton(text=BTN_CANCEL)]],
        resize_keyboard=True,
    )
    await callback.message.answer(
        "Пришли номер телефона, например +7 999 123-45-67, или нажми «Поделиться номером».",
        reply_markup=keyboard,
    )
    await callback.answer()


def _apps_markup(user: Seeker) -> InlineKeyboardMarkup:
    chosen = user.phone_apps or []
    row = [
        btn(f"{'✅' if key in chosen else '☐'} {name}", "phone_app", i)
        for i, (key, name) in enumerate(contacts.APPS.items())
    ]
    return inline(row, [btn("✔️ Готово", "phone_done", style=ButtonStyle.SUCCESS)])


async def _save_phone(message: Message, state: FSMContext, db_user: Seeker, phone: str) -> None:
    db_user.phone = phone
    await state.clear()
    await message.answer(f"✅ Телефон {escape(phone)} сохранён.", reply_markup=user_menu())
    await message.answer("В каких мессенджерах ты на связи по этому номеру?", reply_markup=_apps_markup(db_user))


async def phone_contact(message: Message, state: FSMContext, db_user: Seeker) -> None:
    if message.contact.user_id != message.from_user.id:
        await message.answer("Можно поделиться только своим номером. Или пришли номер текстом.")
        return
    phone = contacts.normalize_phone(message.contact.phone_number)
    if not phone:
        await message.answer("Не получилось прочитать номер. Пришли его текстом, например +7 999 123-45-67")
        return
    await _save_phone(message, state, db_user, phone)


async def phone_received(message: Message, state: FSMContext, db_user: Seeker) -> None:
    phone = contacts.normalize_phone(message.text)
    if not phone:
        await message.answer("Это не похоже на номер. Пример: +7 999 123-45-67 или +995 555 12 34 56")
        return
    await _save_phone(message, state, db_user, phone)


async def phone_apps(callback: CallbackQuery, db_user: Seeker) -> None:
    if not db_user.phone:
        await callback.answer("Сначала укажи телефон", show_alert=True)
        return
    await callback.message.answer("В каких мессенджерах ты на связи по этому номеру?", reply_markup=_apps_markup(db_user))
    await callback.answer()


async def phone_app_toggle(callback: CallbackQuery, callback_data: SeekerCb, db_user: Seeker) -> None:
    keys = list(contacts.APPS)
    if not db_user.phone or not 0 <= callback_data.id < len(keys):
        await callback.answer()
        return
    key = keys[callback_data.id]
    chosen = list(db_user.phone_apps or [])
    chosen.remove(key) if key in chosen else chosen.append(key)
    db_user.phone_apps = [k for k in keys if k in chosen]
    await callback.message.edit_reply_markup(reply_markup=_apps_markup(db_user))
    await callback.answer()


async def phone_done(callback: CallbackQuery, db_user: Seeker) -> None:
    await callback.message.edit_text(_contacts_text(db_user), reply_markup=_contacts_markup(db_user))
    await callback.answer("Сохранено")


async def phone_delete(callback: CallbackQuery, db_user: Seeker) -> None:
    db_user.phone, db_user.phone_apps = None, []
    await callback.message.edit_text(_contacts_text(db_user), reply_markup=_contacts_markup(db_user))
    await callback.answer("Телефон удалён")


async def ask_other(callback: CallbackQuery, state: FSMContext, db_user: Seeker) -> None:
    if len(db_user.other_contacts or []) >= contacts.MAX_OTHER:
        await callback.answer(f"Можно до {contacts.MAX_OTHER} других контактов — удали лишний", show_alert=True)
        return
    await state.set_state(Contacts.other)
    await callback.message.answer(
        "Пришли название и контакт одной строкой, например:\nVK vk.com/ivan\nInstagram @ivan\nSignal +7 999 123-45-67",
        reply_markup=cancel_menu(),
    )
    await callback.answer()


async def other_received(message: Message, state: FSMContext, db_user: Seeker) -> None:
    parsed = contacts.parse_other(message.text)
    if not parsed:
        await message.answer(
            f"Нужно название (до {contacts.LABEL_MAX} символов) и контакт через пробел. Пример: VK vk.com/ivan"
        )
        return
    label, value = parsed
    db_user.other_contacts = [*(db_user.other_contacts or []), {"label": label, "value": value}][: contacts.MAX_OTHER]
    await state.clear()
    await message.answer(f"✅ {escape(label)} сохранён.", reply_markup=user_menu())
    await _show_contacts(message, db_user)


async def other_delete(callback: CallbackQuery, callback_data: SeekerCb, db_user: Seeker) -> None:
    items = list(db_user.other_contacts or [])
    if 0 <= callback_data.id < len(items):
        items.pop(callback_data.id)
        db_user.other_contacts = items
    await callback.message.edit_text(_contacts_text(db_user), reply_markup=_contacts_markup(db_user))
    await callback.answer()


# --- Лента и отклики ---


async def send_feed(message: Message, session: AsyncSession, user: Seeker, offset: int) -> None:
    items = await repo.feed(session, user, offset, FEED_PAGE)
    if not items:
        if offset:
            text = "Это все вакансии на сейчас."
        elif match.has_filters(user):
            text = f"По твоим фильтрам пока ничего нет. Загляни позже или расширь фильтры в «{BTN_FILTERS}»."
        else:
            text = "Пока новых вакансий нет, загляни позже."
        await message.answer(text)
        return
    for v in items:
        await message.answer(
            full(v),
            reply_markup=vacancy_markup(v.id),
            disable_web_page_preview=True,
        )
    if len(items) == FEED_PAGE:
        await message.answer(
            "Ещё вакансии?", reply_markup=inline([btn("Показать ещё", "feed", offset + FEED_PAGE)])
        )


async def vacancies(message: Message, state: FSMContext, session: AsyncSession, db_user: Seeker) -> None:
    await state.clear()
    await send_feed(message, session, db_user, 0)


async def show_matching(callback: CallbackQuery, session: AsyncSession, db_user: Seeker) -> None:
    await callback.answer()
    await send_feed(callback.message, session, db_user, 0)


async def feed_more(
    callback: CallbackQuery, callback_data: SeekerCb, session: AsyncSession, db_user: Seeker
) -> None:
    await callback.message.edit_reply_markup(reply_markup=None)
    await send_feed(callback.message, session, db_user, callback_data.id)
    await callback.answer()


async def show_vacancy(message: Message, session: AsyncSession, vacancy_id: int) -> None:
    vacancy = await session.get(Vacancy, vacancy_id)
    if not _is_open(vacancy):
        await message.answer("Эта вакансия уже закрыта. Загляни в «💼 Вакансии» — там свежие.", reply_markup=user_menu())
        return
    await message.answer("Вакансия из нашего канала:", reply_markup=user_menu())
    await message.answer(full(vacancy), reply_markup=vacancy_markup(vacancy.id), disable_web_page_preview=True)


def _is_open(vacancy: Vacancy | None) -> bool:
    return (
        vacancy is not None
        and vacancy.status == "published"
        and (vacancy.expires_at is None or vacancy.expires_at > utcnow())
    )


async def apply_to_employer(
    callback: CallbackQuery, session: AsyncSession, seeker: Seeker, vacancy: Vacancy
) -> None:
    """Вакансия с нашей платформы: показываем, что уйдёт работодателю, и ждём подтверждения."""
    if not contacts.has_any(seeker):
        await callback.answer()
        await callback.message.answer(
            f"Чтобы работодатель мог с тобой связаться, укажи хотя бы один контакт в «{BTN_CONTACTS}»."
        )
        return
    cv = await repo.current_cv(session, seeker.tg_id)
    tailored = await cv_jobs.done_for(session, seeker.tg_id, vacancy.id)
    lines = [f"Отправить отклик на «{escape(vacancy.title)}» работодателю?", "", "Он получит:"]
    lines.append(f"• имя: {escape(seeker.full_name or 'без имени')}")
    lines += [f"• {line}" for line in contacts.html_lines(seeker)]
    if tailored:
        lines.append("• резюме, адаптированное под эту вакансию")
    elif cv:
        lines.append(f"• резюме: {escape(cv.file_name or 'файл')}")
    else:
        lines.append(f"• без резюме — его можно загрузить в «{BTN_CV}»")
    await callback.message.answer(
        "\n".join(lines),
        reply_markup=inline([btn("✅ Отправить", "apply_send", vacancy.id), btn("Отмена", "noop")]),
    )
    await callback.answer()


async def apply_send(
    callback: CallbackQuery, callback_data: SeekerCb, session: AsyncSession, db_user: Seeker
) -> None:
    vacancy = await session.get(Vacancy, callback_data.id)
    if not _is_open(vacancy):
        await callback.answer("Эта вакансия уже закрыта", show_alert=True)
        return
    application = await repo.apply(session, db_user.tg_id, vacancy, status="sent")
    if application is None:
        await callback.answer("Ты уже откликался на эту вакансию", show_alert=True)
        return
    await employer_jobs.request_delivery(session, application.id)
    # Коммитим до запуска тика, иначе он может не увидеть задачу
    await session.commit()
    log.info("Соискатель %s откликнулся на вакансию работодателя %s", db_user.tg_id, vacancy.id)
    await callback.message.edit_text(f"✅ Отклик на «{escape(vacancy.title)}» отправлен работодателю.")
    await callback.answer()
    await kick.kick_tick()


async def apply(
    callback: CallbackQuery, callback_data: SeekerCb, session: AsyncSession, db_user: Seeker
) -> None:
    vacancy = await session.get(Vacancy, callback_data.id)
    if not _is_open(vacancy):
        await callback.answer("Эта вакансия уже недоступна", show_alert=True)
        return
    if vacancy.employer_id:
        await apply_to_employer(callback, session, db_user, vacancy)
        return
    application = await repo.apply(session, db_user.tg_id, vacancy)
    if application is None:
        await callback.answer("Ты уже откликался на эту вакансию", show_alert=True)
        return
    log.info("Соискатель %s откликнулся на вакансию %s", db_user.tg_id, vacancy.id)
    await callback.message.edit_reply_markup(reply_markup=vacancy_markup(vacancy.id, applied=True))
    text = f"✅ Отклик на «{escape(vacancy.title)}» сохранён в «{BTN_APPLICATIONS}»."
    contacts = how_to_apply(vacancy)
    if contacts:
        text += f"\n\nЭта вакансия из внешнего источника, поэтому напиши работодателю напрямую:\n{contacts}"
    if application.cv_file_id is None:
        text += f"\n\n💡 Загрузи резюме в «{BTN_CV}», чтобы оно было под рукой."
    await callback.message.answer(text, disable_web_page_preview=True)
    await callback.answer()


async def tailor_request(
    callback: CallbackQuery,
    callback_data: SeekerCb,
    state: FSMContext,
    session: AsyncSession,
    db_user: Seeker,
    config: Config,
    admin_candidate: bool,
) -> None:
    vacancy = await session.get(Vacancy, callback_data.id)
    if vacancy is None:
        await callback.answer("Эта вакансия уже недоступна", show_alert=True)
        return
    cv = await repo.current_cv(session, db_user.tg_id)
    if cv is None:
        await callback.answer()
        await callback.message.answer("Сначала загрузи своё резюме — я подгоню его под эту вакансию.")
        await ask_cv(callback.message, state)
        return
    if await cv_jobs.in_progress(session, db_user.tg_id, vacancy.id):
        await callback.answer("Уже готовлю CV под эту вакансию, скоро пришлю", show_alert=True)
        return
    limit = config.cv_tailor_daily_limit
    if not admin_candidate and limit and await cv_jobs.used_today(session, db_user.tg_id, config) >= limit:
        await callback.answer(f"Сегодня уже {limit} адаптации — это лимит на день. Завтра можно снова.", show_alert=True)
        return

    await cv_jobs.request(session, db_user.tg_id, vacancy.id, cv.id)
    # Коммитим до запуска тика, иначе он может не увидеть задачу
    await session.commit()
    log.info("Соискатель %s заказал адаптацию CV под вакансию %s", db_user.tg_id, vacancy.id)
    first = " Первый раз чуть дольше: сначала разберу твоё резюме." if cv.profile is None else ""
    await callback.message.answer(
        f"⏳ Готовлю CV и сопроводительное письмо под «{escape(vacancy.title)}». Обычно это 1–2 минуты.{first}"
    )
    await callback.answer()
    await kick.kick_tick()


async def noop(callback: CallbackQuery) -> None:
    await callback.answer()


async def send_applications(
    message: Message, session: AsyncSession, user: Seeker, config: Config, offset: int
) -> None:
    total = await repo.applications_count(session, user.tg_id)
    if total == 0:
        await message.answer(
            f"📨 Откликов пока нет. Открой «{BTN_VACANCIES}» и нажми «Откликнуться» под вакансией."
        )
        return
    items = await repo.applications(session, user.tg_id, offset, APPS_PAGE)
    lines = [f"📨 <b>Мои отклики</b> ({total})\n"] if offset == 0 else []
    for i, a in enumerate(items, start=offset + 1):
        title = escape(a.title) + (f" — {escape(a.company)}" if a.company else "")
        if a.url:
            title = f'<a href="{escape(a.url, quote=True)}">{title}</a>'
        lines.append(f"{i}. {fmt_date(a.created_at, config.tz)} · {title}")
    markup = None
    if offset + APPS_PAGE < total:
        markup = inline([btn("Показать ещё", "apps", offset + APPS_PAGE)])
    await message.answer("\n".join(lines), reply_markup=markup, disable_web_page_preview=True)


async def applications(
    message: Message, state: FSMContext, session: AsyncSession, db_user: Seeker, config: Config
) -> None:
    await state.clear()
    await send_applications(message, session, db_user, config, 0)


async def applications_more(
    callback: CallbackQuery, callback_data: SeekerCb, session: AsyncSession, db_user: Seeker, config: Config
) -> None:
    await callback.message.edit_reply_markup(reply_markup=None)
    await send_applications(callback.message, session, db_user, config, callback_data.id)
    await callback.answer()


# --- Прочее ---


async def about(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "ℹ️ <b>iwilljobyou</b> собирает вакансии из Telegram-каналов и с сайтов.\n"
        "Смотри ленту, откликайся и следи за откликами в одном месте."
    )


async def fallback(message: Message, is_admin: bool) -> None:
    await show_home(message, is_admin)


def make_router() -> Router:
    router = Router(name="seeker")
    m, cb = router.message, router.callback_query

    m(CommandStart())(cmd_start)
    m(Command("myid"))(cmd_myid)
    m(StateFilter(CVUpload, Contacts), F.text == BTN_CANCEL)(cancel)

    # Кнопки меню работают из любого состояния и сбрасывают его
    m(F.text == BTN_PROFILE)(profile)
    m(F.text == BTN_VACANCIES)(vacancies)
    m(F.text == BTN_CV)(cv_menu)
    m(F.text == BTN_CONTACTS)(contacts_menu)
    m(F.text == BTN_APPLICATIONS)(applications)
    m(F.text == BTN_ABOUT)(about)
    m(PROFANE)(profanity_reply)
    filters.register(router)

    m(CVUpload.waiting, F.document)(cv_received)
    m(CVUpload.waiting)(cv_not_a_file)
    m(Contacts.email, F.text)(email_received)
    m(Contacts.telegram, F.text)(telegram_received)
    m(Contacts.phone, F.contact)(phone_contact)
    m(Contacts.phone, F.text)(phone_received)
    m(Contacts.other, F.text)(other_received)
    # Файл без кнопки — в любом состоянии, в том числе посреди анкеты фильтров
    m(F.document)(loose_document)

    cb(SeekerCb.filter(F.action == "cv_new"))(cv_new)
    cb(CVUpload.confirm, SeekerCb.filter(F.action == "cv_confirm"))(cv_confirm)
    cb(SeekerCb.filter(F.action == "cv_reject"))(cv_reject)
    cb(SeekerCb.filter(F.action == "email"))(ask_email)
    cb(SeekerCb.filter(F.action == "telegram"))(ask_telegram)
    cb(SeekerCb.filter(F.action == "tg_mine"))(telegram_mine)
    cb(SeekerCb.filter(F.action == "phone"))(ask_phone)
    cb(SeekerCb.filter(F.action == "phone_apps"))(phone_apps)
    cb(SeekerCb.filter(F.action == "phone_app"))(phone_app_toggle)
    cb(SeekerCb.filter(F.action == "phone_done"))(phone_done)
    cb(SeekerCb.filter(F.action == "phone_del"))(phone_delete)
    cb(SeekerCb.filter(F.action == "other"))(ask_other)
    cb(SeekerCb.filter(F.action == "other_del"))(other_delete)
    cb(SeekerCb.filter(F.action == "feed"))(feed_more)
    cb(SeekerCb.filter(F.action == "apply"))(apply)
    cb(SeekerCb.filter(F.action == "apply_send"))(apply_send)
    cb(SeekerCb.filter(F.action == "apps"))(applications_more)
    cb(filters.FilterCb.filter(F.action == "show"))(show_matching)
    cb(SeekerCb.filter(F.action == "tailor"))(tailor_request)
    cb(SeekerCb.filter(F.action == "noop"))(noop)

    # Последним: ловит любое сообщение
    m()(fallback)
    return router
