from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import RawPost, Source, Vacancy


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
