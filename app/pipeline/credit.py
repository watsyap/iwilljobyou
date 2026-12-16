"""Общее состояние разбора вакансий между вызовами Vercel. Время хранится в UTC."""
from datetime import timedelta

from sqlalchemy import func, select, update

from app.core.models import KV, RawPost, Vacancy, utcnow
from app.core.repo import kv

KEY = "normalizer_credit_v1"
INTERVAL = timedelta(minutes=30)
PAUSED = "paused"
PROBE = "probe"
ACTIVE = "active"


async def prepare(session, max_age_days: int) -> bool:
    """Один раз вернуть старые ошибки баланса. Затем будить очередь даже без свежего сбора."""
    state = await kv.get(session, KEY)
    now = utcnow()
    if state is None:
        result = await session.execute(
            update(RawPost).where(
                RawPost.status == "error",
                RawPost.note.ilike("%credit balance%"),
                func.coalesce(RawPost.posted_at, RawPost.collected_at) >= now - timedelta(days=max_age_days),
                ~select(Vacancy.id).where(Vacancy.raw_post_id == RawPost.id).exists(),
            ).values(status="new", note=None, normalized_at=None).execution_options(synchronize_session=False)
        )
        session.add(KV(key=KEY, value=PROBE if result.rowcount else ACTIVE, updated_at=now-INTERVAL))
        await session.flush()
    elif state.updated_at > now - INTERVAL:
        return False
    pending = await session.scalar(select(RawPost.id).where(RawPost.status == "new").limit(1))
    if pending is None:
        return False
    # Пауза резервируется только при фактическом запуске проверки.
    state = await kv.get(session, KEY)
    if state.value == ACTIVE:
        state.updated_at = now
    return True


async def begin(session) -> str | None:
    """Резервируем единственную пробу на интервал, даже при одновременных вызовах."""
    state = await kv.get(session, KEY)
    if state is None or state.value == ACTIVE:
        return ACTIVE
    now = utcnow()
    claimed = await session.execute(
        update(KV).where(KV.key == KEY, KV.value == state.value, KV.updated_at <= now - INTERVAL)
        .values(updated_at=now).execution_options(synchronize_session=False)
    )
    return state.value if claimed.rowcount else None


async def transition(session, value: str) -> bool:
    state = await session.get(KV, KEY, with_for_update=True, populate_existing=True)
    if state and state.value == value:
        return False
    await kv.put(session, KEY, value)
    return True
