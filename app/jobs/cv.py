"""Адаптация CV и письма под вакансию: заявка из бота → фоновая задача → файлы человеку."""

import io
import logging
from html import escape

import anthropic
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import extract, render, tailor
from app.ai.claude import AiError, Usage, model_name
from app.ai.schemas import CVProfile
from app.core.config import Config
from app.core.models import AiJob, CVFile, Vacancy, utcnow
from app.core.utils import local_day_start
from app.core.vacancy_text import how_to_apply
from app.pipeline.collect import ensure_task

log = logging.getLogger(__name__)

TAILOR = "tailor_cv"


async def used_today(session: AsyncSession, seeker_id: int, config: Config) -> int:
    """Сколько адаптаций человек заказал сегодня. Неудачные не считаются."""
    return await session.scalar(
        select(func.count()).select_from(AiJob).where(
            AiJob.seeker_id == seeker_id,
            AiJob.status != "failed",
            AiJob.created_at >= local_day_start(config.tz, utcnow()),
        )
    )


async def in_progress(session: AsyncSession, seeker_id: int, vacancy_id: int) -> bool:
    return bool(
        await session.scalar(
            select(func.count()).select_from(AiJob).where(
                AiJob.seeker_id == seeker_id,
                AiJob.vacancy_id == vacancy_id,
                AiJob.status.in_(("pending", "running")),
            )
        )
    )


async def done_for(session: AsyncSession, seeker_id: int, vacancy_id: int) -> AiJob | None:
    """Последняя готовая адаптация CV человека под эту вакансию."""
    return await session.scalar(
        select(AiJob)
        .where(AiJob.seeker_id == seeker_id, AiJob.vacancy_id == vacancy_id, AiJob.status == "done")
        .order_by(AiJob.id.desc())
        .limit(1)
    )


async def request(session: AsyncSession, seeker_id: int, vacancy_id: int, cv_file_id: int) -> AiJob:
    job = AiJob(
        seeker_id=seeker_id, vacancy_id=vacancy_id, cv_file_id=cv_file_id, kind=TAILOR,
        status="pending", input_tokens=0, output_tokens=0, cost_usd=0.0,
    )
    session.add(job)
    await session.flush()
    await ensure_task(session, TAILOR, {"job_id": job.id})
    return job


async def fetch_file(bot: Bot, file_id: str) -> bytes:
    buffer = await bot.download(file_id, destination=io.BytesIO())
    return buffer.getvalue()


async def _fail(session: AsyncSession, bot: Bot, job: AiJob, reason: str) -> None:
    job.status, job.error, job.finished_at = "failed", reason[:500], utcnow()
    await session.commit()
    try:
        await bot.send_message(
            job.seeker_id,
            f"😔 Не получилось подготовить CV: {escape(reason)}.\nЭта попытка не считается в дневной лимит.",
        )
    except TelegramAPIError:
        pass


async def run(session: AsyncSession, bot: Bot, client: anthropic.AsyncAnthropic, job_id: int) -> None:
    job = await session.get(AiJob, job_id)
    # Задачу могли повторить после обрыва — уже готовое не делаем заново
    if job is None or job.status in ("done", "failed"):
        return
    job.status, job.model = "running", model_name()
    await session.commit()

    vacancy = await session.get(Vacancy, job.vacancy_id) if job.vacancy_id else None
    cv = await session.get(CVFile, job.cv_file_id) if job.cv_file_id else None
    if vacancy is None or cv is None:
        await _fail(session, bot, job, "вакансия или резюме больше недоступны")
        return

    usage = Usage()
    try:
        if cv.profile is None:
            data = await fetch_file(bot, cv.file_id)
            cv.profile = (await extract.extract_profile(client, cv.file_name, data, usage)).model_dump()
            await session.commit()
        profile = CVProfile.model_validate(cv.profile)
        result = await tailor.tailor(client, profile, vacancy, usage)
        pdf, docx = render.pdf_bytes(result, profile), render.docx_bytes(result, profile)
    except AiError as e:
        job.input_tokens, job.output_tokens, job.cost_usd = usage.input_tokens, usage.output_tokens, usage.cost_usd
        await _fail(session, bot, job, str(e))
        return
    except anthropic.APIError as e:
        log.warning("Адаптация %s: ошибка Claude API: %s", job.id, e)
        job.input_tokens, job.output_tokens, job.cost_usd = usage.input_tokens, usage.output_tokens, usage.cost_usd
        await _fail(session, bot, job, "сервис ИИ сейчас недоступен, попробуй чуть позже")
        return

    stem = render.file_stem(profile.full_name, vacancy.company)
    company = f" ({escape(vacancy.company)})" if vacancy.company else ""
    await bot.send_document(
        job.seeker_id,
        BufferedInputFile(pdf, f"{stem}.pdf"),
        caption=f"✨ CV под вакансию «{escape(vacancy.title)}»{company}",
    )
    await bot.send_document(job.seeker_id, BufferedInputFile(docx, f"{stem}.docx"), caption="То же в Word — можно поправить")
    letter = f"✉️ <b>Сопроводительное письмо</b>\n\n{escape(result.cover_letter)}"
    contacts = how_to_apply(vacancy)
    if contacts:
        letter += f"\n\n<b>Куда отправить:</b>\n{contacts}"
    letter += "\n\nПроверь текст перед отправкой: ИИ мог что-то понять не так."
    await bot.send_message(job.seeker_id, letter, disable_web_page_preview=True)

    job.status, job.finished_at = "done", utcnow()
    job.input_tokens, job.output_tokens, job.cost_usd = usage.input_tokens, usage.output_tokens, usage.cost_usd
    job.result = result.model_dump()
    await session.commit()
    log.info("Адаптация %s готова: $%.3f", job.id, usage.cost_usd)

