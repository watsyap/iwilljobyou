"""Режим Vercel: webhook, тик по расписанию, рассылка порциями, состояния диалогов в базе."""

from datetime import datetime, timedelta

import httpx
import pytest
from aiogram.fsm.storage.base import StorageKey
from aiogram.methods import CopyMessage, SendMessage
from aiogram.types import Chat, Message, Update
from sqlalchemy import select

import asgi
from app.core.fsm_storage import DbStorage
from app.core.models import BotKind, CVFile, Task, utcnow
from app.core.repo import tasks
from app.factory import build_dispatcher
from app.jobs import tick
from app.seeker import handlers as seeker
from tests.conftest import ADMIN, ALICE, BOB, TOKENS
from tests.test_seeker import doc

WEBHOOK_SECRET = "w" * 32
CRON_SECRET = "c" * 32


async def test_db_storage_roundtrip(harness):
    storage = DbStorage(harness.sessionmaker)
    key = StorageKey(bot_id=1, chat_id=2, user_id=2)
    assert await storage.get_state(key) is None and await storage.get_data(key) == {}

    await storage.set_state(key, "CV:waiting")
    await storage.set_data(key, {"document": {"file_id": "x"}})
    assert await storage.get_state(key) == "CV:waiting"
    assert await storage.get_data(key) == {"document": {"file_id": "x"}}

    await storage.set_state(key, None)
    await storage.set_data(key, {})
    assert await storage.get_state(key) is None and await storage.get_data(key) == {}


@pytest.fixture
def vercel(harness, monkeypatch):
    """asgi.app с ботами-заглушками из harness и состояниями в базе."""
    monkeypatch.setenv("WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setenv("CRON_SECRET", CRON_SECRET)
    storage = DbStorage(harness.sessionmaker)
    monkeypatch.setattr(
        asgi,
        "_runtime",
        asgi.Runtime(
            config=harness.config,
            sessionmaker=harness.sessionmaker,
            bots=harness.bots,
            dispatchers={kind: build_dispatcher(kind, harness.sessionmaker, harness.config, storage) for kind in TOKENS},
        ),
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=asgi.app), base_url="https://test")


def _update(update_id: int, user, text=None, **extra) -> dict:
    msg = Message(
        message_id=update_id, date=datetime.now(), chat=Chat(id=user.id, type="private"),
        from_user=user, text=text, **extra,
    )
    return Update(update_id=update_id, message=msg).model_dump(mode="json", exclude_none=True)


async def test_webhook_checks_secret(vercel):
    async with vercel as client:
        r = await client.post("/tg/seeker", json=_update(1, ALICE, "/start"))
        assert r.status_code == 403
        r = await client.post("/tg/nope", json={}, headers={"x-telegram-bot-api-secret-token": WEBHOOK_SECRET})
        assert r.status_code == 404


async def test_webhook_keeps_dialog_state_between_requests(vercel, harness):
    headers = {"x-telegram-bot-api-secret-token": WEBHOOK_SECRET}
    async with vercel as client:
        r = await client.post("/tg/seeker", json=_update(1, ALICE, seeker.BTN_CV), headers=headers)
        assert r.status_code == 200
        sent = harness.bots[BotKind.SEEKER].sent
        assert any("Пришли резюме" in (getattr(m, "text", "") or "") for m in sent)
        # Второй запрос — как будто другой экземпляр функции: состояние «жду файл» берётся из базы
        r = await client.post("/tg/seeker", json=_update(2, ALICE, document=doc("cv.pdf")), headers=headers)
        assert r.status_code == 200
    async with harness.sessionmaker() as session:
        assert len(list(await session.scalars(select(CVFile)))) == 1


async def test_tick_requires_secret_and_runs_tasks(vercel, harness):
    async with harness.sessionmaker() as session:
        await tasks.enqueue(session, "ping", {})
        await tasks.enqueue(session, "ping", {})
        await session.commit()
    async with vercel as client:
        assert (await client.post("/tasks/tick")).status_code == 401
        r = await client.post("/tasks/tick", headers={"authorization": f"Bearer {CRON_SECRET}"})
        assert r.status_code == 200 and r.json() == {"done": 2}


async def test_broadcast_goes_in_batches(harness, monkeypatch):
    for user in (ADMIN, ALICE, BOB):
        await harness.say(user, "/start")
    # Подборки здесь не проверяем: иначе результат зависит от времени запуска теста
    async def no_digests(*args):
        return 0

    monkeypatch.setattr(tick.digest, "schedule_digests", no_digests)
    monkeypatch.setattr(tick, "BROADCAST_BATCH", 2)
    monkeypatch.setattr(tick, "BROADCAST_PAUSE_SECONDS", 0)
    async with harness.sessionmaker() as session:
        await tasks.enqueue(
            session, tasks.BROADCAST,
            {"bot_kind": "seeker", "chat_id": ADMIN.id, "message_id": 1, "admin_id": ADMIN.id},
        )
        await session.commit()

    ctx = tick.Context(harness.sessionmaker, config=harness.config)
    bot = harness.bots[BotKind.SEEKER]
    ctx._bots[BotKind.SEEKER] = bot
    bot.sent.clear()
    assert await tick.run_for(ctx, 30) == 2, "вторая порция — отдельная задача"

    copies = [m for m in bot.sent if isinstance(m, CopyMessage)]
    assert sorted(m.chat_id for m in copies) == sorted([ADMIN.id, ALICE.id, BOB.id])
    [summary] = [m for m in bot.sent if isinstance(m, SendMessage)]
    assert summary.chat_id == ADMIN.id and "Доставлено: 3" in summary.text


async def test_stale_running_tasks_are_retried(harness):
    async with harness.sessionmaker() as session:
        task = await tasks.enqueue(session, "ping", {})
        task.status, task.attempts, task.started_at = "running", 1, utcnow() - timedelta(hours=1)
        await session.commit()
    ctx = tick.Context(harness.sessionmaker, config=harness.config)
    assert await tick.run_once(ctx), "оборванная задача вернулась в очередь и выполнилась"
    async with harness.sessionmaker() as session:
        assert (await session.get(Task, task.id)).status == "done"
