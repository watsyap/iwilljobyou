"""Модерация вакансий работодателей (админка бота работодателей)."""

import logging
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import keyboards as kb
from app.core.config import Config
from app.core.middlewares import IsAdmin
from app.core.models import Employer, Vacancy
from app.core.repo import employer as repo
from app.core.utils import fmt_date
from app.core.vacancy_text import full
from app.employer import channel
from app.seeker import spheres

log = logging.getLogger(__name__)

REASONS = [
    "Нет зарплаты или условий работы",
    "Похоже на спам или мошенничество",
    "Нарушает правила сервиса",
]


class Mod(CallbackData, prefix="mod"):
    action: str  # approve | reject | reason | custom
    id: int
    arg: int = 0


class RejectReason(StatesGroup):
    text = State()


def moderation_markup(vacancy_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Опубликовать", callback_data=Mod(action="approve", id=vacancy_id).pack()),
                InlineKeyboardButton(text="❌ Отклонить", callback_data=Mod(action="reject", id=vacancy_id).pack()),
            ]
        ]
    )


def moderation_card(vacancy: Vacancy, employer: Employer | None) -> str:
    who = "работодатель не найден"
    if employer:
        who = f"{escape(employer.company or '—')} · {escape(employer.contact_name or '—')} · {escape(employer.contact or '—')}"
        if employer.username:
            who += f" · @{escape(employer.username)}"
    return f"🗂 <b>Вакансия на модерации</b>\nОт: {who}\n\n{full(vacancy)}"


async def _pending_vacancy(callback: CallbackQuery, session: AsyncSession, vacancy_id: int) -> Vacancy | None:
    vacancy = await session.get(Vacancy, vacancy_id)
    if vacancy is None or vacancy.status != "pending":
        await callback.answer("Эту вакансию уже обработали", show_alert=True)
        await callback.message.edit_reply_markup(reply_markup=None)
        return None
    return vacancy


async def _notify(bot: Bot, user_id: int, text: str) -> None:
    try:
        await bot.send_message(user_id, text, disable_web_page_preview=True)
    except TelegramAPIError as e:
        log.info("Работодатель %s не получил уведомление: %s", user_id, e)


async def reject(session: AsyncSession, bot: Bot, vacancy: Vacancy, admin_id: int, reason: str) -> None:
    vacancy.status, vacancy.reject_reason, vacancy.moderated_by = "rejected", reason[:500], admin_id
    await session.commit()
    log.info("Админ %s отклонил вакансию %s: %s", admin_id, vacancy.id, reason)
    await _notify(
        bot,
        vacancy.employer_id,
        f"❌ Вакансия «{escape(vacancy.title)}» не прошла модерацию: {escape(reason)}.\n"
        "Исправьте её в «📋 Мои вакансии» и отправьте снова.",
    )


def make_moderation_router() -> Router:
    router = Router(name="admin-moderation")
    router.message.filter(IsAdmin())
    router.callback_query.filter(IsAdmin())

    @router.message(F.text == kb.BTN_MODERATION)
    async def queue(message: Message, state: FSMContext, session: AsyncSession) -> None:
        await state.clear()
        items = await repo.pending(session)
        if not items:
            await message.answer("🗂 Очередь модерации пуста.")
            return
        await message.answer(f"🗂 На модерации: {len(items)}")
        for v in items:
            employer = await session.get(Employer, v.employer_id)
            await message.answer(
                moderation_card(v, employer), reply_markup=moderation_markup(v.id), disable_web_page_preview=True
            )

    @router.callback_query(Mod.filter(F.action == "approve"))
    async def approve(
        callback: CallbackQuery, callback_data: Mod, session: AsyncSession, config: Config, bot: Bot
    ) -> None:
        vacancy = await _pending_vacancy(callback, session, callback_data.id)
        if vacancy is None:
            return
        repo.publish(vacancy, callback.from_user.id, config.vacancy_days)
        vacancy.channel_message_id = await channel.publish(
            bot, config, vacancy, await spheres.title_of(session, vacancy.sphere_id)
        )
        await session.commit()
        log.info("Админ %s опубликовал вакансию %s", callback.from_user.id, vacancy.id)

        link = channel.post_url(config, vacancy)
        if vacancy.channel_message_id:
            note = f'✅ Опубликовано в канале: <a href="{link}">пост</a>' if link else "✅ Опубликовано в канале"
        elif config.channel_id:
            note = "✅ Одобрено, но в канал не ушло — проверьте, что бот админ канала. Вакансия уже в подборках."
        else:
            note = "✅ Одобрено. Канал не настроен (CHANNEL_ID), вакансия только в подборках."
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(note, disable_web_page_preview=True)
        await callback.answer("Опубликовано")

        text = (
            f"✅ Вакансия «{escape(vacancy.title)}» опубликована и будет показываться соискателям "
            f"до {fmt_date(vacancy.expires_at, config.tz)}."
        )
        if link:
            text += f'\n<a href="{link}">Пост в канале</a>'
        await _notify(bot, vacancy.employer_id, text)

    @router.callback_query(Mod.filter(F.action == "reject"))
    async def reject_ask(callback: CallbackQuery, callback_data: Mod, session: AsyncSession) -> None:
        if await _pending_vacancy(callback, session, callback_data.id) is None:
            return
        rows = [
            [InlineKeyboardButton(text=r, callback_data=Mod(action="reason", id=callback_data.id, arg=i).pack())]
            for i, r in enumerate(REASONS)
        ]
        rows.append(
            [InlineKeyboardButton(text="✍️ Своя причина", callback_data=Mod(action="custom", id=callback_data.id).pack())]
        )
        await callback.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        await callback.answer()

    @router.callback_query(Mod.filter(F.action == "reason"))
    async def reject_preset(callback: CallbackQuery, callback_data: Mod, session: AsyncSession, bot: Bot) -> None:
        vacancy = await _pending_vacancy(callback, session, callback_data.id)
        if vacancy is None:
            return
        await reject(session, bot, vacancy, callback.from_user.id, REASONS[callback_data.arg])
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer("❌ Отклонено, работодатель получил причину.")
        await callback.answer()

    @router.callback_query(Mod.filter(F.action == "custom"))
    async def reject_custom(callback: CallbackQuery, callback_data: Mod, state: FSMContext, session: AsyncSession) -> None:
        if await _pending_vacancy(callback, session, callback_data.id) is None:
            return
        await state.set_state(RejectReason.text)
        await state.update_data(vacancy_id=callback_data.id)
        await callback.message.answer("Напишите причину — её получит работодатель.", reply_markup=kb.cancel_menu())
        await callback.answer()

    @router.message(RejectReason.text, F.text == kb.BTN_CANCEL)
    async def reject_cancel(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("Отменил.", reply_markup=kb.admin_menu(True))

    @router.message(RejectReason.text, F.text)
    async def reject_text(message: Message, state: FSMContext, session: AsyncSession, bot: Bot) -> None:
        data = await state.get_data()
        await state.clear()
        vacancy = await session.get(Vacancy, data.get("vacancy_id", 0))
        if vacancy is None or vacancy.status != "pending":
            await message.answer("Эту вакансию уже обработали.", reply_markup=kb.admin_menu(True))
            return
        await reject(session, bot, vacancy, message.from_user.id, message.text.strip())
        await message.answer("❌ Отклонено, работодатель получил причину.", reply_markup=kb.admin_menu(True))

    return router
