from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import AiJob, RawPost, Vacancy, utcnow


async def stats(session: AsyncSession) -> dict:
    day_ago = utcnow() - timedelta(days=1)

    async def count(model, *conditions) -> int:
        return await session.scalar(select(func.count()).select_from(model).where(*conditions))

    by_category = (
        await session.execute(
            select(Vacancy.category, func.count())
            .where(Vacancy.duplicate_of.is_(None))
            .group_by(Vacancy.category)
            .order_by(func.count().desc())
            .limit(6)
        )
    ).all()
    return {
        "unique": await count(Vacancy, Vacancy.duplicate_of.is_(None)),
        "unique_1d": await count(Vacancy, Vacancy.duplicate_of.is_(None), Vacancy.created_at >= day_ago),
        "duplicates": await count(Vacancy, Vacancy.duplicate_of.is_not(None)),
        "pending": await count(RawPost, RawPost.status == "new"),
        "errors": await count(RawPost, RawPost.status == "error"),
        "not_vacancy": await count(RawPost, RawPost.status == "not_vacancy"),
        "parsed_1d": await count(RawPost, RawPost.normalized_at >= day_ago, RawPost.model.is_not(None)),
        "cost_1d": await session.scalar(
            select(func.coalesce(func.sum(RawPost.cost_usd), 0.0)).where(RawPost.normalized_at >= day_ago)
        ),
        "by_category": by_category,
        "ai_jobs_1d": await count(AiJob, AiJob.created_at >= day_ago, AiJob.status == "done"),
        "ai_cost_1d": await session.scalar(
            select(func.coalesce(func.sum(AiJob.cost_usd), 0.0)).where(AiJob.created_at >= day_ago)
        ),
    }


async def latest(session: AsyncSession, limit: int = 5) -> list[Vacancy]:
    return list(
        await session.scalars(
            select(Vacancy)
            .where(Vacancy.duplicate_of.is_(None))
            .order_by(Vacancy.created_at.desc(), Vacancy.id.desc())
            .limit(limit)
        )
    )
