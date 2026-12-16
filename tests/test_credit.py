from datetime import timedelta
from unittest.mock import AsyncMock

import anthropic
import httpx
from sqlalchemy import select

from app.core.models import RawPost, utcnow
from app.core.repo import kv
from app.jobs import tick
from app.pipeline import credit, normalize
from app.pipeline.schema import PostAnalysis
from tests.test_pipeline import FakeClaude, add_source


def no_credit():
    response = httpx.Response(400, request=httpx.Request("POST", "https://example.org"))
    return anthropic.BadRequestError("Your credit balance is too low", response=response, body={})


async def test_credit_pause_probe_and_recovery(harness, monkeypatch):
    sm = harness.sessionmaker
    sid = await add_source(sm, enabled=False)
    async with sm() as session:
        for i in range(8):
            session.add(RawPost(source_id=sid, external_id=str(i), text="Sample"))
        await session.commit()
    client = AsyncMock()
    client.messages.parse.side_effect = no_credit()
    ctx = tick.Context(sm, _claude=client)
    notify = AsyncMock()
    monkeypatch.setattr(tick, "notify_credit", notify)
    assert await tick.run_once(ctx)
    assert not await tick.run_once(ctx)
    assert client.messages.parse.await_count == normalize.CONCURRENCY
    notify.assert_awaited_once_with(ctx, credit.PAUSED)
    async with sm() as session:
        assert await normalize.pending_count(session) == 8
    async def advance():
        async with sm() as session:
            (await kv.get(session, credit.KEY)).updated_at = utcnow() - timedelta(minutes=31)
            await session.commit()
    await advance()
    assert await tick.run_once(ctx)
    assert client.messages.parse.await_count == normalize.CONCURRENCY + 1
    assert notify.await_count == 1
    await advance()
    ctx._claude = FakeClaude({"Sample": PostAnalysis(post_type="not_vacancy", not_vacancy_reason="test", vacancies=[])})
    assert await tick.run_once(ctx)
    notify.assert_awaited_with(ctx, credit.ACTIVE)
    async with sm() as session:
        assert await normalize.pending_count(session) == 7
    assert await tick.run_once(ctx)
    assert not await tick.run_once(ctx)
    async with sm() as session:
        assert await normalize.pending_count(session) == 0


async def test_restore_only_recent_credit_failures(harness):
    sm = harness.sessionmaker
    sid = await add_source(sm, enabled=False)
    async with sm() as session:
        for i, reason in enumerate(["Credit balance too low", "invalid schema", "credit balance"]):
            session.add(RawPost(source_id=sid, external_id=str(i), text="x", status="error", note=reason,
                                collected_at=utcnow() - timedelta(days=20 if i == 2 else 1)))
        await session.commit()
        assert await credit.prepare(session, 14)
        await session.commit()
        assert list(await session.scalars(select(RawPost.status).order_by(RawPost.id))) == ["new", "error", "error"]
        assert await credit.begin(session) == credit.PROBE
        await session.commit()
        assert await credit.begin(session) is None
