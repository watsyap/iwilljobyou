from app.core.models import Task
from app.core.repo import kv, tasks
from worker import Context, run_once


async def test_worker_runs_tasks_and_reports_heartbeat(harness):
    ctx = Context(harness.sessionmaker)
    async with harness.sessionmaker() as session:
        ok = await tasks.enqueue(session, "ping", {"n": 1})
        bad = await tasks.enqueue(session, "unknown")
        await session.commit()

    assert await run_once(ctx)
    assert await run_once(ctx)
    assert not await run_once(ctx)

    async with harness.sessionmaker() as session:
        assert (await session.get(Task, ok.id)).status == "done"
        failed = await session.get(Task, bad.id)
        assert failed.status == "failed" and "unknown" in failed.error
        assert await kv.worker_last_seen(session) is not None
