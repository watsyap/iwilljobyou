"""Сбор из источников и расписание сборов."""

import logging
import os
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import RawPost, Source, Task, utcnow
from app.core.repo import kv, tasks
from app.pipeline.dedup import url_key
from app.sources import relevance
from app.sources.base import SourceError
from app.sources.registry import get_adapter
from app.sources.threads import COUNTRIES

log = logging.getLogger(__name__)

COLLECT = "collect_source"
NORMALIZE = "normalize"
MAX_NEW_PER_RUN = 100


async def collect_source(session: AsyncSession, source_id: int) -> int:
    """Забирает свежие записи источника и сохраняет новые. Возвращает число новых.

    Для всех источников: фильтр профессий из params (title_filter / title_keywords), дедупликация по URL
    между источниками и не больше MAX_NEW_PER_RUN новых за раз. Для источников из каталога ссылка
    обязательно https.
    """
    source = await session.get(Source, source_id)
    if source is None:
        return 0
    source.last_run_at = utcnow()
    try:
        title_ok = relevance.make_check(source.params)
        known = set(await session.scalars(select(RawPost.external_id).where(RawPost.source_id == source.id)))
        items = await get_adapter(source.kind).fetch(source.params, known=known, title_ok=title_ok)
    except (SourceError, KeyError) as e:
        mark_health(source, "error", str(e))
        source.last_new = 0
        source.last_error = str(e)[:500]
        log.warning("Источник %s (%s): %s", source.id, source.title, e)
        return 0

    urls = {item.url for item in items if item.url} | {url_key(item.url) for item in items if item.url}
    seen_urls = {url_key(u) for u in await session.scalars(select(RawPost.url).where(RawPost.url.in_(urls)))}
    new = skipped = 0
    for item in items:
        external_id = item.external_id[:256]
        if external_id in known:
            continue
        if title_ok and not title_ok(item.title):
            skipped += 1
            continue
        if source.catalog_key and not (item.url or "").startswith("https://"):
            skipped += 1
            continue
        if item.url and url_key(item.url) in seen_urls:
            # Та же вакансия уже пришла из другого источника
            skipped += 1
            continue
        if new >= MAX_NEW_PER_RUN:
            break
        known.add(external_id)
        if item.url:
            seen_urls.add(url_key(item.url))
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
    mark_health(source, "ok" if items else "empty", None if items else "сейчас подходящих вакансий нет")
    log.info(
        "Источник %s (%s): получено %s, новых %s, отсеяно %s", source.id, source.title, len(items), new, skipped
    )
    if new:
        await ensure_task(session, NORMALIZE, {})
    return new


def mark_health(source: Source, health: str, note: str | None) -> None:
    source.health = health
    source.health_note = note[:500] if note else None
    source.health_checked_at = utcnow()


async def ensure_task(session: AsyncSession, kind: str, payload: dict) -> bool:
    """Ставит задачу, если такой же ещё нет в очереди. Возвращает, поставлена ли."""
    existing = await session.scalars(
        select(Task).where(Task.kind == kind, Task.status.in_(("pending", "running")))
    )
    if any(t.payload == payload for t in existing):
        return False
    await tasks.enqueue(session, kind, payload)
    return True


async def setup_threads(session: AsyncSession) -> None:
    """Один раз при появлении токена. Выбор админа после запуска не перезаписываем."""
    key = "threads_regions_v1"
    if not os.getenv("THREADS_ACCESS_TOKEN", "").strip() or await kv.get(session, key):
        return
    existing = {s.params.get("country") for s in await session.scalars(select(Source).where(Source.kind == "threads"))}
    for code, (name, *_) in COUNTRIES.items():
        if code not in existing:
            session.add(Source(kind="threads", title=f"Threads: {name}", params={"country": code},
                               interval_minutes=360, enabled=True, publish_to_channel=False))
    await kv.put(session, key, "ready")
    await session.flush()


async def schedule_due(session: AsyncSession) -> int:
    """Ставит сбор для включённых источников, у которых подошло время."""
    await setup_threads(session)
    now = utcnow()
    scheduled = 0
    for source in await session.scalars(select(Source).where(Source.enabled.is_(True))):
        due = source.last_run_at is None or source.last_run_at + timedelta(minutes=source.interval_minutes) <= now
        if due and await ensure_task(session, COLLECT, {"source_id": source.id}):
            scheduled += 1
    return scheduled
