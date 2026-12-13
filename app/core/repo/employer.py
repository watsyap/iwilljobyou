"""Вакансии работодателей: черновики, модерация, публикация, отклики."""

from datetime import timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import Application, Employer, Seeker, Vacancy, utcnow
from app.pipeline import geo
from app.pipeline.schema import VacancyCard
from app.seeker import spheres

STATUS_TITLES = {
    "draft": "📝 черновик",
    "pending": "⏳ на модерации",
    "published": "✅ опубликована",
    "rejected": "❌ отклонена",
    "closed": "🔒 закрыта",
    "expired": "⌛️ срок истёк",
}


def _active():
    now = utcnow()
    return or_(
        Vacancy.status == "pending",
        (Vacancy.status == "published") & (or_(Vacancy.expires_at.is_(None), Vacancy.expires_at > now)),
    )


async def active_count(session: AsyncSession, employer_id: int) -> int:
    return await session.scalar(
        select(func.count()).select_from(Vacancy).where(Vacancy.employer_id == employer_id, _active())
    )


async def create_draft(session: AsyncSession, employer: Employer, card: VacancyCard, text: str) -> Vacancy:
    data = geo.card_fields(card)
    data["company"] = data.get("company") or employer.company
    vacancy = Vacancy(
        employer_id=employer.tg_id,
        status="draft",
        original_text=text,
        posted_at=utcnow(),
        created_at=utcnow(),
        dedup_checked=True,
        idx=0,
        **data,
    )
    vacancy.sphere_id = spheres.guess_sphere_id(vacancy, await spheres.builtin_patterns(session))
    session.add(vacancy)
    await session.flush()
    return vacancy


async def own(session: AsyncSession, employer_id: int, vacancy_id: int) -> Vacancy | None:
    vacancy = await session.get(Vacancy, vacancy_id)
    return vacancy if vacancy and vacancy.employer_id == employer_id else None


async def list_for(session: AsyncSession, employer_id: int, limit: int = 20) -> list[Vacancy]:
    return list(
        await session.scalars(
            select(Vacancy)
            .where(Vacancy.employer_id == employer_id)
            .order_by(Vacancy.created_at.desc())
            .limit(limit)
        )
    )


async def pending(session: AsyncSession, limit: int = 10) -> list[Vacancy]:
    return list(
        await session.scalars(
            select(Vacancy).where(Vacancy.status == "pending").order_by(Vacancy.created_at).limit(limit)
        )
    )


def publish(vacancy: Vacancy, admin_id: int, days: int) -> None:
    now = utcnow()
    vacancy.status = "published"
    vacancy.moderated_by = admin_id
    vacancy.reject_reason = None
    vacancy.published_at = now
    vacancy.posted_at = now
    vacancy.expires_at = now + timedelta(days=days)


async def expire(session: AsyncSession) -> int:
    result = await session.execute(
        update(Vacancy)
        .where(Vacancy.employer_id.is_not(None), Vacancy.status == "published", Vacancy.expires_at < utcnow())
        .values(status="expired")
    )
    return result.rowcount


async def applications_counts(session: AsyncSession, vacancy_ids: list[int]) -> dict[int, int]:
    if not vacancy_ids:
        return {}
    rows = await session.execute(
        select(Application.vacancy_id, func.count())
        .where(Application.vacancy_id.in_(vacancy_ids))
        .group_by(Application.vacancy_id)
    )
    return dict(rows.all())


async def applications_for(
    session: AsyncSession, employer_id: int, limit: int = 15, vacancy_id: int | None = None
) -> list[tuple[Application, Vacancy, Seeker]]:
    query = (
        select(Application, Vacancy, Seeker)
        .join(Vacancy, Vacancy.id == Application.vacancy_id)
        .join(Seeker, Seeker.tg_id == Application.seeker_id)
        .where(Vacancy.employer_id == employer_id)
        .order_by(Application.created_at.desc())
        .limit(limit)
    )
    if vacancy_id is not None:
        query = query.where(Vacancy.id == vacancy_id)
    return [tuple(row) for row in (await session.execute(query)).all()]
