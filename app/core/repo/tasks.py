from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import Task, utcnow

# Рассылка: ставит админка, выполняет worker/тик порциями
BROADCAST = "broadcast"


async def enqueue(session: AsyncSession, kind: str, payload: dict[str, Any] | None = None) -> Task:
    task = Task(kind=kind, payload=payload or {}, status="pending", attempts=0)
    session.add(task)
    await session.flush()
    return task


async def claim_next(session: AsyncSession) -> Task | None:
    """Забирает самую старую задачу. UPDATE с проверкой статуса не даст взять её дважды."""
    task = await session.scalar(
        select(Task).where(Task.status == "pending").order_by(Task.id).limit(1)
    )
    if task is None:
        return None
    result = await session.execute(
        update(Task)
        .where(Task.id == task.id, Task.status == "pending")
        .values(status="running", started_at=utcnow(), attempts=Task.attempts + 1)
    )
    if result.rowcount != 1:
        return None
    await session.refresh(task)
    return task


async def finish(session: AsyncSession, task_id: int, error: str | None = None) -> None:
    await session.execute(
        update(Task)
        .where(Task.id == task_id)
        .values(status="failed" if error else "done", error=error, finished_at=utcnow())
    )


async def requeue_stale(session: AsyncSession, older_than: timedelta, max_attempts: int = 3) -> int:
    """Задачи, оборванные на середине (лимит времени функции, падение процесса), возвращает в очередь."""
    cutoff = utcnow() - older_than
    stale = Task.status == "running", Task.started_at < cutoff
    retried = await session.execute(
        update(Task).where(*stale, Task.attempts < max_attempts).values(status="pending")
    )
    await session.execute(
        update(Task)
        .where(*stale, Task.attempts >= max_attempts)
        .values(status="failed", error="прервана несколько раз подряд", finished_at=utcnow())
    )
    return retried.rowcount
