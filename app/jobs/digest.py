"""Ежедневная подборка вакансий по фильтрам соискателя."""

import logging
from datetime import datetime, time, timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Config
from app.core.models import Delivery, Seeker, utcnow
from app.core.vacancy_text import full
from app.pipeline import match
from app.pipeline.collect import ensure_task
from app.seeker.keyboards import BTN_FILTERS, BTN_VACANCIES, vacancy_markup

log = logging.getLogger(__name__)

DIGEST = "digest"
# Подборку отправляем в течение этого окна после выбранного часа (тик бывает раз в 15 минут)
SEND_WINDOW_HOURS = 3
# Карточек в одном сообщении-подборке; остальные — в ленте «💼 Вакансии»
DIGEST_CARDS = 10
# В первую подборку — вакансии не старше
FIRST_DIGEST_DAYS = 3


def _today_start_utc(config: Config, now: datetime) -> datetime:
    local = now.astimezone(config.tz)
    return datetime.combine(local.date(), time.min, tzinfo=config.tz)


async def schedule_digests(session: AsyncSession, config: Config) -> int:
    """Ставит задачу подборки тем, у кого наступил выбранный час и сегодня подборки ещё не было."""
    now = utcnow()
    hour = now.astimezone(config.tz).hour
    today = _today_start_utc(config, now)
    due = await session.scalars(
        select(Seeker.tg_id).where(
            Seeker.digest_hour.is_not(None),
            Seeker.digest_hour <= hour,
            Seeker.digest_hour > hour - SEND_WINDOW_HOURS,
            Seeker.deleted_at.is_(None),
            Seeker.blocked_at.is_(None),
            (Seeker.last_digest_at.is_(None)) | (Seeker.last_digest_at < today),
        )
    )
    scheduled = 0
    for seeker_id in due:
        scheduled += await ensure_task(session, DIGEST, {"seeker_id": seeker_id})
    return scheduled


async def send_digest(session: AsyncSession, bot: Bot, config: Config, seeker_id: int) -> int:
    """Отправляет подборку. Возвращает, сколько вакансий в ней было."""
    seeker = await session.get(Seeker, seeker_id)
    now = utcnow()
    if (
        seeker is None
        or seeker.digest_hour is None
        or seeker.deleted_at
        or seeker.blocked_at
        or (seeker.last_digest_at and seeker.last_digest_at >= _today_start_utc(config, now))
    ):
        return 0

    since = now - timedelta(days=FIRST_DIGEST_DAYS)
    if seeker.last_digest_at and seeker.last_digest_at > since:
        since = seeker.last_digest_at
    items = await match.matching(session, seeker, since=since, exclude_delivered=True, limit=match.SCAN_LIMIT)
    if config.digest_limit_after_trial and seeker.trial_until <= now:
        items = items[: config.digest_limit_after_trial]

    # Отмечаем до отправки: лучше пропустить подборку при сбое, чем прислать её дважды
    seeker.last_digest_at = now
    await session.commit()
    if not items:
        return 0

    cards = items[:DIGEST_CARDS]
    try:
        header = f"☀️ <b>Подборка на сегодня</b>: {len(items)} новых вакансий по твоим фильтрам."
        if not match.has_filters(seeker):
            header += f"\nФильтры не настроены, поэтому здесь всё подряд. Настрой их в «{BTN_FILTERS}»."
        await bot.send_message(seeker_id, header)
        for v in cards:
            await bot.send_message(seeker_id, full(v), reply_markup=vacancy_markup(v.id), disable_web_page_preview=True)
            session.add(Delivery(seeker_id=seeker_id, vacancy_id=v.id, sent_at=utcnow()))
        if len(items) > len(cards):
            await bot.send_message(seeker_id, f"Ещё {len(items) - len(cards)} — в «{BTN_VACANCIES}».")
    except TelegramForbiddenError:
        # Человек заблокировал бота — больше не пытаемся
        seeker.digest_hour = None
        log.info("Соискатель %s заблокировал бота, подборка выключена", seeker_id)
    except TelegramAPIError as e:
        log.warning("Подборка для %s не отправлена: %s", seeker_id, e)
    await session.commit()
    return len(items)
