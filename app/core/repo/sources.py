from datetime import timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import RawPost, Source, Vacancy, utcnow
from app.core.repo.seeker import FEED_DAYS
from app.pipeline.match import feed_conditions


async def list_all(session: AsyncSession) -> list[Source]:
    return list(await session.scalars(select(Source).order_by(Source.id)))


async def get(session: AsyncSession, source_id: int) -> Source | None:
    return await session.get(Source, source_id)


async def create(
    session: AsyncSession, kind: str, title: str, params: dict[str, Any], created_by: int
) -> Source:
    source = Source(
        kind=kind,
        title=title,
        params=params,
        created_by=created_by,
        enabled=True,
        publish_to_channel=False,
        interval_minutes=60,
        last_new=0,
    )
    session.add(source)
    await session.flush()
    return source


async def delete(session: AsyncSession, source_id: int) -> None:
    source = await session.get(Source, source_id)
    if source:
        # Посты и вакансии источника удалит база (ON DELETE CASCADE)
        await session.delete(source)


async def totals(session: AsyncSession, source_id: int) -> dict[str, int]:
    posts = await session.scalar(
        select(func.count()).select_from(RawPost).where(RawPost.source_id == source_id)
    )
    cards = await session.scalar(
        select(func.count()).select_from(Vacancy).where(Vacancy.source_id == source_id)
    )
    unique = await session.scalar(
        select(func.count()).select_from(Vacancy).where(
            Vacancy.source_id == source_id, Vacancy.duplicate_of.is_(None)
        )
    )
    return {"posts": posts, "cards": cards, "unique": unique}


async def activity(session: AsyncSession, ids: list[int]) -> dict[int, dict[str, int]]:
    """Два групповых запроса на страницу, без размножения постов при нескольких карточках."""
    now = utcnow()
    day = now - timedelta(days=1)
    data = {i: dict(received=0, waiting=0, errors=0, visible=0, geo=0, duplicates=0) for i in ids}
    if not ids:
        return data
    posts = select(
        RawPost.source_id,
        func.count().filter(RawPost.collected_at >= day),
        func.count().filter(RawPost.status == "new"),
        func.count().filter(RawPost.status == "error", RawPost.collected_at >= day),
    ).where(RawPost.source_id.in_(ids)).group_by(RawPost.source_id)
    for sid, received, waiting, errors in await session.execute(posts):
        data[sid].update(received=received, waiting=waiting, errors=errors)
    cards = select(
        Vacancy.source_id,
        func.count().filter(*feed_conditions(now)),
        func.count().filter(Vacancy.duplicate_of.is_(None), Vacancy.geo_ok.is_not(True)),
        func.count().filter(Vacancy.duplicate_of.is_not(None)),
    ).where(Vacancy.source_id.in_(ids), Vacancy.created_at >= now - timedelta(days=FEED_DAYS)).group_by(Vacancy.source_id)
    for sid, visible, geo, duplicates in await session.execute(cards):
        data[sid].update(visible=visible, geo=geo, duplicates=duplicates)
    return data


def _recent_failure(source_id: int):
    return (
        RawPost.source_id == source_id,
        RawPost.status == "error",
        RawPost.collected_at >= utcnow() - timedelta(days=1),
        ~select(Vacancy.id).where(Vacancy.raw_post_id == RawPost.id).exists(),
    )


async def latest_failure(session: AsyncSession, source_id: int):
    return (await session.execute(
        select(RawPost.id, RawPost.note).where(*_recent_failure(source_id))
        .order_by(RawPost.normalized_at.desc(), RawPost.id.desc()).limit(1)
    )).first()


async def retry_failure(session: AsyncSession, source_id: int, post_id: int) -> bool:
    result = await session.execute(
        update(RawPost).where(RawPost.id == post_id, *_recent_failure(source_id))
        .values(status="new", normalized_at=None, note=None)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1
