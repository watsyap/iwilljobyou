"""CV, лента вакансий и отклики соискателя."""

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import Application, CVFile, Vacancy


async def current_cv(session: AsyncSession, seeker_id: int) -> CVFile | None:
    return await session.scalar(
        select(CVFile).where(CVFile.seeker_id == seeker_id, CVFile.is_current.is_(True))
    )


async def cv_count(session: AsyncSession, seeker_id: int) -> int:
    return await session.scalar(
        select(func.count()).select_from(CVFile).where(CVFile.seeker_id == seeker_id)
    )


async def save_cv(
    session: AsyncSession,
    seeker_id: int,
    file_id: str,
    file_unique_id: str,
    file_name: str | None,
    mime_type: str | None,
    file_size: int | None,
) -> CVFile:
    """Новое CV становится текущим, прежние остаются в истории."""
    await session.execute(
        update(CVFile).where(CVFile.seeker_id == seeker_id).values(is_current=False)
    )
    cv = CVFile(
        seeker_id=seeker_id,
        file_id=file_id,
        file_unique_id=file_unique_id,
        file_name=file_name,
        mime_type=mime_type,
        file_size=file_size,
        is_current=True,
    )
    session.add(cv)
    await session.flush()
    return cv


async def feed(session: AsyncSession, seeker_id: int, offset: int, limit: int) -> list[Vacancy]:
    """Свежие уникальные вакансии, на которые человек ещё не откликался."""
    applied = select(Application.vacancy_id).where(
        Application.seeker_id == seeker_id, Application.vacancy_id.is_not(None)
    )
    return list(
        await session.scalars(
            select(Vacancy)
            .where(Vacancy.duplicate_of.is_(None), Vacancy.id.not_in(applied))
            .order_by(Vacancy.posted_at.desc(), Vacancy.id.desc())
            .offset(offset)
            .limit(limit)
        )
    )


async def apply(session: AsyncSession, seeker_id: int, vacancy: Vacancy) -> Application | None:
    """Записывает отклик. None — человек уже откликался на эту вакансию."""
    exists = await session.scalar(
        select(Application).where(Application.seeker_id == seeker_id, Application.vacancy_id == vacancy.id)
    )
    if exists:
        return None
    cv = await current_cv(session, seeker_id)
    application = Application(
        seeker_id=seeker_id,
        vacancy_id=vacancy.id,
        title=vacancy.title,
        company=vacancy.company,
        url=vacancy.url or (vacancy.apply_urls[0] if vacancy.apply_urls else None),
        cv_file_id=cv.id if cv else None,
        status="applied",
    )
    session.add(application)
    try:
        await session.flush()
    except IntegrityError:
        # Двойное нажатие на кнопку
        await session.rollback()
        return None
    return application


async def applications(session: AsyncSession, seeker_id: int, offset: int, limit: int) -> list[Application]:
    return list(
        await session.scalars(
            select(Application)
            .where(Application.seeker_id == seeker_id)
            .order_by(Application.created_at.desc(), Application.id.desc())
            .offset(offset)
            .limit(limit)
        )
    )


async def applications_count(session: AsyncSession, seeker_id: int) -> int:
    return await session.scalar(
        select(func.count()).select_from(Application).where(Application.seeker_id == seeker_id)
    )
