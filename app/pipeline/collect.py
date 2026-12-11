"""Сбор из источников и расписание сборов."""

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import RawPost, Source, Task, utcnow
from app.core.repo import tasks
from app.sources.base import SourceError
from app.sources.registry import get_adapter

log = logging.getLogger(__name__)

COLLECT = "collect_source"
NORMALIZE = "normalize"


async def collect_source(session: AsyncSession, source_id: int) -> int:
    """Забирает свежие записи источника и сохраняет новые. Возвращает число новых."""
    source = await session.get(Source, source_id)
    if source is None:
        return 0
    source.last_run_at = utcnow()
    try:
        items = await get_adapter(source.kind).fetch(source.params)
    except SourceError as e:
        source.last_error = str(e)[:500]
        log.warning("Источник %s (%s): %s", source.id, source.title, e)
        return 0

    known = set(
        await session.scalars(
            select(RawPost.external_id).where(
                RawPost.source_id == source.id,
                RawPost.external_id.in_([item.external_id[:256] for item in items]),
            )
        )
    )
    new = 0
    for item in items:
        external_id = item.external_id[:256]
        if external_id in known:
            continue
        known.add(external_id)
        session.add(
            RawPost(
                source_id=source.id,
                external_id=external_id,
                url=item.url,
                text=item.text,
                payload=item.payload,
                posted_at=item.posted_at,
                status="new",
            )
        )
        new += 1
    source.last_ok_at = utcnow()
    source.last_new = new
    source.last_error = None
    log.info("Источник %s (%s): получено %s, новых %s", source.id, source.title, len(items), new)
    if new:
        await ensure_task(session, NORMALIZE, {})
    return new


async def ensure_task(session: AsyncSession, kind: str, payload: dict) -> bool:
    """Ставит задачу, если такой же ещё нет в очереди. Возвращает, поставлена ли."""
    existing = await session.scalars(
        select(Task).where(Task.kind == kind, Task.status.in_(("pending", "running")))
    )
    if any(t.payload == payload for t in existing):
        return False
    await tasks.enqueue(session, kind, payload)
    return True


async def schedule_due(session: AsyncSession) -> int:
    """Ставит сбор для включённых источников, у которых подошло время."""
    now = utcnow()
    scheduled = 0
    for source in await session.scalars(select(Source).where(Source.enabled.is_(True))):
        due = source.last_run_at is None or source.last_run_at + timedelta(minutes=source.interval_minutes) <= now
        if due and await ensure_task(session, COLLECT, {"source_id": source.id}):
            scheduled += 1
    return scheduled
