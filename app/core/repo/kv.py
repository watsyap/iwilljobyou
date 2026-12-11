from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import KV, utcnow

WORKER_HEARTBEAT = "worker_heartbeat"


async def get(session: AsyncSession, key: str) -> KV | None:
    return await session.get(KV, key)


async def put(session: AsyncSession, key: str, value: str) -> None:
    row = await session.get(KV, key)
    if row is None:
        session.add(KV(key=key, value=value, updated_at=utcnow()))
    else:
        row.value = value
        row.updated_at = utcnow()


async def worker_last_seen(session: AsyncSession) -> datetime | None:
    row = await session.get(KV, WORKER_HEARTBEAT)
    return row.updated_at if row else None
