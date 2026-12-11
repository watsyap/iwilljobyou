from sqlalchemy import select

from app.admin import keyboards as kb
from app.admin.sources import Src
from app.core.models import Source, Task
from tests.conftest import ADMIN, ALICE, joined
from tests.test_admin import login
from tests.test_pipeline import fake_rss  # noqa: F401 — фикстура


async def test_add_toggle_and_delete_rss_source(harness, fake_rss):  # noqa: F811
    await login(harness)
    sent = await harness.say(ADMIN, kb.BTN_SOURCES)
    assert "Пока ни одного источника" in joined(sent)

    await harness.click(ADMIN, Src(action="add").pack())
    await harness.click(ADMIN, Src(action="add_kind", arg="rss").pack())
    sent = await harness.say(ADMIN, "https://example.com/rss")
    assert "Бухгалтер" in joined(sent), "предпросмотр показывает свежие записи"

    await harness.click(ADMIN, Src(action="save").pack())
    async with harness.sessionmaker() as session:
        [source] = await session.scalars(select(Source))
        [task] = await session.scalars(select(Task))
        assert source.enabled and task.payload == {"source_id": source.id}

    await harness.click(ADMIN, Src(action="toggle", id=source.id).pack())
    await harness.click(ADMIN, Src(action="interval", id=source.id).pack())
    async with harness.sessionmaker() as session:
        source = await session.get(Source, source.id)
        assert not source.enabled and source.interval_minutes == 180

    await harness.click(ADMIN, Src(action="delete_yes", id=source.id).pack())
    async with harness.sessionmaker() as session:
        assert await session.get(Source, source.id) is None


async def test_sources_hidden_from_users(harness):
    await harness.click(ALICE, Src(action="add").pack())
    sent = await harness.say(ALICE, kb.BTN_SOURCES)
    assert "Источники вакансий" not in joined(sent)
