import pytest
from sqlalchemy import select

from app.admin.sources import Src
from app.core.models import Source
from app.sources.base import SourceError
from app.sources.telegram import parse_channel, parse_page
from app.sources.threads import ThreadsAdapter, parse_posts, parse_username
from tests.conftest import ADMIN, joined
from tests.test_admin import login

CHANNEL_HTML = """
<div class="tgme_channel_info"></div>
<div class="tgme_widget_message" data-post="jobs_ru/10">
  <div class="tgme_widget_message_text">Ищем бухгалтера<br>Пишите <a href="https://forms.example.com/1">сюда</a></div>
  <a class="tgme_widget_message_date"><time datetime="2026-12-09T10:00:00+00:00"></time></a>
</div>
<div class="tgme_widget_message" data-post="jobs_ru/11">
  <div class="tgme_widget_message_photo"></div>
</div>
<a class="tme_messages_more" data-before="10" href="/s/jobs_ru?before=10"></a>
"""


@pytest.mark.parametrize("raw", ["@jobs_ru", "jobs_ru", "t.me/jobs_ru", "https://t.me/s/jobs_ru", "https://t.me/jobs_ru/10"])
def test_channel_formats(raw):
    assert parse_channel(raw) == "jobs_ru"


def test_invite_links_are_rejected():
    with pytest.raises(SourceError, match="приглашение"):
        parse_channel("https://t.me/+AbCdEf123")


def test_channel_page_is_parsed():
    items, before, is_channel = parse_page(CHANNEL_HTML)
    assert is_channel and before == "10"
    [item] = items  # пост без текста пропущен
    assert item.external_id == "jobs_ru/10" and item.url == "https://t.me/jobs_ru/10"
    assert "Ищем бухгалтера" in item.text and "сюда → https://forms.example.com/1" in item.text


def test_threads_parsing():
    assert parse_username("https://www.threads.net/@hr.agency") == "hr.agency"
    items = parse_posts({"data": [
        {"id": "1", "text": "Вакансия: дизайнер", "permalink": "https://threads.net/p/1", "timestamp": "2026-12-09T10:00:00+0000"},
        {"id": "2", "text": ""},
    ]})
    assert [i.external_id for i in items] == ["1"] and items[0].posted_at is not None


def test_threads_needs_token(monkeypatch):
    monkeypatch.delenv("THREADS_ACCESS_TOKEN", raising=False)
    assert "THREADS_ACCESS_TOKEN" in ThreadsAdapter().not_ready_reason()


async def test_threads_source_can_be_added_without_token(harness, monkeypatch):
    monkeypatch.delenv("THREADS_ACCESS_TOKEN", raising=False)
    await login(harness)
    await harness.click(ADMIN, Src(action="add_kind", arg="threads").pack())
    sent = await harness.say(ADMIN, "@hr.agency")
    assert "THREADS_ACCESS_TOKEN" in joined(sent) and "можно подключить" in joined(sent)
    await harness.click(ADMIN, Src(action="save").pack())
    async with harness.sessionmaker() as session:
        [source] = await session.scalars(select(Source))
        assert source.kind == "threads" and source.params == {"username": "hr.agency"}


async def test_threads_search_admin(harness, monkeypatch):
    monkeypatch.delenv("THREADS_ACCESS_TOKEN", raising=False)
    await login(harness)
    await harness.click(ADMIN, Src(action="add_kind", arg="threads_search").pack())
    sent = await harness.say(ADMIN, "  вакансии   Тбилиси ")
    assert "THREADS_ACCESS_TOKEN" in joined(sent)
    await harness.click(ADMIN, Src(action="save").pack())
    async with harness.sessionmaker() as session:
        [source] = await session.scalars(select(Source))
        assert source.params == {"query": "вакансии Тбилиси"} and source.enabled


async def test_threads_recent_search(monkeypatch):
    from unittest.mock import MagicMock
    from app.sources import threads

    http = MagicMock()
    response = http.get.return_value.__aenter__.return_value
    response.status = 200
    response.json.return_value = {"data": [{"id": "23", "text": "Hiring", "permalink": "https://threads.com/p/23"}]}
    monkeypatch.setattr(threads, "http_session", lambda: http)
    http.__aenter__.return_value = http
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "secret-value")
    [item] = await ThreadsAdapter().fetch({"query": "Hiring"}, limit=5)
    assert item.external_id == "23"
    args, kwargs = http.get.call_args
    assert args[0].endswith("/keyword_search")
    assert kwargs["params"]["search_type"] == "RECENT" and kwargs["params"]["q"] == "Hiring"
    assert "access_token" not in kwargs["params"]
    assert kwargs["headers"]["Authorization"] == "Bearer secret-value"
    response.status = 403
    response.json.return_value = {"error": {"message": "secret-value"}}
    with pytest.raises(SourceError, match="threads_keyword_search") as exc:
        await ThreadsAdapter().fetch({"query": "Hiring"})
    assert "secret-value" not in str(exc.value)


async def test_threads_bootstrap_once(harness, monkeypatch):
    from app.pipeline.collect import setup_threads
    from app.sources.threads import COUNTRIES

    async with harness.sessionmaker() as session:
        monkeypatch.delenv("THREADS_ACCESS_TOKEN", raising=False)
        await setup_threads(session)
        assert not list(await session.scalars(select(Source)))
        monkeypatch.setenv("THREADS_ACCESS_TOKEN", "mock")
        await setup_threads(session)
        await session.commit()
        rows = list(await session.scalars(select(Source)))
        assert len(rows) == len(COUNTRIES) == 11
        assert all(s.interval_minutes == 360 and s.enabled for s in rows)
        rows[0].enabled = False
        await session.delete(rows[1])
        await session.commit()
        await setup_threads(session)
        assert len(list(await session.scalars(select(Source)))) == 10 and not rows[0].enabled


async def test_threads_country_search(monkeypatch):
    from unittest.mock import MagicMock
    from app.sources import threads

    http = MagicMock()
    http.__aenter__.return_value = http
    response = http.get.return_value.__aenter__.return_value
    response.status = 200
    response.json.return_value = {"data": [
        {"id": str(i), "text": "Вакансия", "permalink": f"https://threads.com/p/{i}"} for i in range(8)
    ]}
    monkeypatch.setattr(threads, "http_session", lambda: http)
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "mock")
    items = await ThreadsAdapter().fetch({"country": "GE"}, known={"0"})
    assert [item.external_id for item in items] == ["1", "2", "3", "4", "5"]
    assert http.get.call_count == len(threads.country_queries("GE"))
