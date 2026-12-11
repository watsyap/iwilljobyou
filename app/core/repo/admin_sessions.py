from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import AdminSession, BotKind, utcnow


async def _get_or_create(session: AsyncSession, tg_id: int, kind: BotKind) -> AdminSession:
    row = await session.get(AdminSession, (tg_id, kind.value))
    if row is None:
        row = AdminSession(tg_id=tg_id, bot_kind=kind.value, failed_attempts=0)
        session.add(row)
    return row


async def is_active(session: AsyncSession, tg_id: int, kind: BotKind) -> bool:
    row = await session.get(AdminSession, (tg_id, kind.value))
    return bool(row and row.expires_at and row.expires_at > utcnow())


async def locked_until(session: AsyncSession, tg_id: int, kind: BotKind) -> datetime | None:
    row = await session.get(AdminSession, (tg_id, kind.value))
    if row and row.locked_until and row.locked_until > utcnow():
        return row.locked_until
    return None


async def register_failure(
    session: AsyncSession, tg_id: int, kind: BotKind, max_attempts: int, lockout_minutes: int
) -> int:
    """Считает неверную попытку. Возвращает, сколько попыток осталось; 0 — вход заблокирован."""
    row = await _get_or_create(session, tg_id, kind)
    row.failed_attempts += 1
    if row.failed_attempts >= max_attempts:
        row.failed_attempts = 0
        row.locked_until = utcnow() + timedelta(minutes=lockout_minutes)
        return 0
    return max_attempts - row.failed_attempts


async def start(session: AsyncSession, tg_id: int, kind: BotKind, hours: int) -> None:
    row = await _get_or_create(session, tg_id, kind)
    row.expires_at = utcnow() + timedelta(hours=hours)
    row.failed_attempts = 0
    row.locked_until = None


async def end(session: AsyncSession, tg_id: int, kind: BotKind) -> None:
    row = await session.get(AdminSession, (tg_id, kind.value))
    if row:
        row.expires_at = None


async def active_ids(session: AsyncSession, kind: BotKind) -> set[int]:
    result = await session.scalars(
        select(AdminSession.tg_id).where(
            AdminSession.bot_kind == kind.value, AdminSession.expires_at > utcnow()
        )
    )
    return set(result)
