"""Доставка отклика работодателю: карточка кандидата и резюме в бот работодателей.

Файлы у каждого бота свои: резюме скачиваем ботом соискателей и загружаем заново ботом работодателей.
"""

import logging
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import render
from app.ai.schemas import CVProfile, TailoredCV
from app.core.models import Application, CVFile, Seeker, Vacancy
from app.jobs import cv as cv_jobs
from app.pipeline.collect import ensure_task

log = logging.getLogger(__name__)

DELIVER = "deliver_application"


async def request_delivery(session: AsyncSession, application_id: int) -> None:
    await ensure_task(session, DELIVER, {"application_id": application_id})


def candidate_card(seeker: Seeker, vacancy: Vacancy) -> str:
    telegram = seeker.contact_telegram or (f"@{seeker.username}" if seeker.username else None)
    lines = [f"👤 <b>Новый отклик</b> на «{escape(vacancy.title)}»", "", f"<b>{escape(seeker.full_name or 'Без имени')}</b>"]
    if telegram:
        lines.append(f"Telegram: {escape(telegram)}")
    if seeker.email:
        lines.append(f"Email: {escape(seeker.email)}")
    if seeker.city:
        lines.append(f"Город: {escape(seeker.city)}")
    return "\n".join(lines)


def contact_markup(seeker: Seeker) -> InlineKeyboardMarkup | None:
    handle = (seeker.contact_telegram or (f"@{seeker.username}" if seeker.username else "")).lstrip("@")
    if not handle:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="💬 Написать кандидату", url=f"https://t.me/{handle}")]]
    )


async def deliver(session: AsyncSession, seeker_bot: Bot, employer_bot: Bot, application_id: int) -> bool:
    application = await session.get(Application, application_id)
    if application is None or application.status != "sent":
        return False
    seeker = await session.get(Seeker, application.seeker_id)
    vacancy = await session.get(Vacancy, application.vacancy_id) if application.vacancy_id else None
    if seeker is None or vacancy is None or vacancy.employer_id is None:
        return False

    employer_id = vacancy.employer_id
    try:
        await employer_bot.send_message(employer_id, candidate_card(seeker, vacancy), reply_markup=contact_markup(seeker))
        tailored = await cv_jobs.done_for(session, seeker.tg_id, vacancy.id)
        cv = await session.get(CVFile, tailored.cv_file_id if tailored else application.cv_file_id or 0)
        if tailored and tailored.result and cv and cv.profile:
            # Резюме под вакансию: собираем PDF заново из сохранённого результата
            result, profile = TailoredCV.model_validate(tailored.result), CVProfile.model_validate(cv.profile)
            name = render.file_stem(result.full_name, vacancy.company)
            await employer_bot.send_document(
                employer_id,
                BufferedInputFile(render.pdf_bytes(result, profile), f"{name}.pdf"),
                caption="Резюме, адаптированное под вашу вакансию",
            )
            if result.cover_letter:
                await employer_bot.send_message(
                    employer_id, f"✉️ <b>Сопроводительное письмо</b>\n\n{escape(result.cover_letter)}"
                )
        elif cv:
            data = await cv_jobs.fetch_file(seeker_bot, cv.file_id)
            await employer_bot.send_document(employer_id, BufferedInputFile(data, cv.file_name or "cv.pdf"))
    except TelegramAPIError as e:
        # Работодатель заблокировал бота или ещё не открывал его — отклик остаётся в кабинете
        log.warning("Отклик %s не доставлен работодателю %s: %s", application.id, employer_id, e)
        return False
    application.status = "delivered"
    await session.commit()
    return True
