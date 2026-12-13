from datetime import timedelta

from aiogram.types import User as TgUser
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import AiJob, Application, CVFile, Delivery, Employer, Seeker, UserModel, utcnow


async def touch(session: AsyncSession, model: UserModel, tg_user: TgUser, trial_days: int):
    """Создаёт пользователя при первом визите и обновляет имя, ник и время активности."""
    user = await session.get(model, tg_user.id)
    now = utcnow()
    if user is None:
        user = model(tg_id=tg_user.id, created_at=now)
        if model is Seeker:
            user.trial_until = now + timedelta(days=trial_days)
        session.add(user)
        try:
            await session.flush()
        except IntegrityError:
            # Два апдейта от нового пользователя пришли одновременно
            await session.rollback()
            user = await session.get(model, tg_user.id)
    user.username = tg_user.username
    user.full_name = tg_user.full_name
    user.last_seen_at = now
    # Вернулся после удаления: данные снова сохраняем, пробный период не продлеваем
    user.deleted_at = None
    return user


async def get(session: AsyncSession, model: UserModel, tg_id: int):
    return await session.get(model, tg_id)


async def find(session: AsyncSession, model: UserModel, query: str):
    q = query.strip()
    if q.lstrip("-").isdigit():
        return await session.get(model, int(q))
    username = q.removeprefix("https://t.me/").lstrip("@").lower()
    return await session.scalar(select(model).where(func.lower(model.username) == username))


async def recent(session: AsyncSession, model: UserModel, limit: int = 10):
    result = await session.scalars(
        select(model).where(model.deleted_at.is_(None)).order_by(model.created_at.desc()).limit(limit)
    )
    return list(result)


async def set_blocked(session: AsyncSession, model: UserModel, tg_id: int, admin_id: int | None):
    user = await session.get(model, tg_id)
    if user is None:
        return None
    if admin_id is None:
        user.blocked_at = None
        user.blocked_by = None
    else:
        user.blocked_at = utcnow()
        user.blocked_by = admin_id
    return user


async def wipe(session: AsyncSession, model: UserModel, tg_id: int):
    """Стирает личные данные, фильтры, CV, отклики, адаптации и историю подборок. Блокировка и дата пробного периода сохраняются."""
    user = await session.get(model, tg_id)
    if user is None:
        return None
    user.username = None
    user.full_name = None
    user.deleted_at = utcnow()
    if isinstance(user, Seeker):
        user.email = None
        user.contact_telegram = None
        user.phone, user.phone_apps, user.other_contacts = None, [], []
        user.categories, user.work_formats, user.seniorities, user.keywords = [], [], [], []
        user.spheres, user.positions, user.schedules = [], [], []
        user.city, user.salary_min, user.salary_currency = None, None, None
        await session.execute(delete(CVFile).where(CVFile.seeker_id == tg_id))
        await session.execute(delete(Delivery).where(Delivery.seeker_id == tg_id))
        await session.execute(delete(AiJob).where(AiJob.seeker_id == tg_id))
        await session.execute(delete(Application).where(Application.seeker_id == tg_id))
    return user


async def stats(session: AsyncSession, model: UserModel) -> dict[str, int]:
    now = utcnow()

    async def count(*conditions) -> int:
        query = select(func.count()).select_from(model).where(model.deleted_at.is_(None), *conditions)
        return await session.scalar(query)

    result = {
        "total": await count(),
        "new_1d": await count(model.created_at >= now - timedelta(days=1)),
        "new_7d": await count(model.created_at >= now - timedelta(days=7)),
        "blocked": await count(model.blocked_at.is_not(None)),
    }
    if model is Seeker:
        result["on_trial"] = await count(Seeker.trial_until > now)
    return result


async def broadcast_batch(session: AsyncSession, model: UserModel, after_id: int, limit: int) -> list[int]:
    """Получатели рассылки по порядку ID — так рассылку можно продолжить с места остановки."""
    result = await session.scalars(
        select(model.tg_id)
        .where(model.deleted_at.is_(None), model.blocked_at.is_(None), model.tg_id > after_id)
        .order_by(model.tg_id)
        .limit(limit)
    )
    return list(result)
