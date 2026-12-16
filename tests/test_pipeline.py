from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.core.models import RawPost, Source, Task, Vacancy, utcnow
from app.core.repo import sources as sources_repo
from app.pipeline import collect, dedup, normalize
from app.pipeline.schema import PostAnalysis, VacancyCard
from app.sources.base import Adapter, Item
from app.sources.hh import parse_items
from app.sources.registry import ADAPTERS
from app.sources.rss import parse_feed

HH_RESPONSE = {
    "pages": 1,
    "items": [
        {
            "id": "101",
            "name": "Бухгалтер",
            "alternate_url": "https://hh.ru/vacancy/101",
            "published_at": "2026-12-10T12:00:00+0300",
            "employer": {"name": "ООО Ромашка"},
            "area": {"name": "Москва"},
            "salary": {"from": 90000, "currency": "RUR"},
            "snippet": {"requirement": "Опыт от <highlighttext>3 лет</highlighttext>"},
        }
    ],
}

RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Python developer</title><link>https://example.com/v/1</link><guid>v1</guid>
<description>&lt;p&gt;Remote, от 3000$&lt;/p&gt;</description><pubDate>Wed, 09 Dec 2026 10:00:00 +0000</pubDate></item>
</channel></rss>"""

ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><id>a1</id><title>Designer</title><link href="https://example.com/a/1"/>
<updated>2026-12-09T10:00:00Z</updated><summary>Office in Tbilisi</summary></entry></feed>"""


def test_hh_items_are_parsed():
    [item] = parse_items(HH_RESPONSE)
    assert item.external_id == "101"
    assert item.url == "https://hh.ru/vacancy/101"
    assert "ООО Ромашка" in item.text and "3 лет" in item.text and "<" not in item.text
    assert item.posted_at == datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)


def test_rss_and_atom_are_parsed():
    [rss] = parse_feed(RSS)
    assert rss.external_id == "v1" and "Remote, от 3000$" in rss.text
    [atom] = parse_feed(ATOM)
    assert atom.url == "https://example.com/a/1" and "Tbilisi" in atom.text


def test_hh_never_requests_a_new_token():
    # Токен общий с job-agent: новый запрос отозвал бы старый
    import inspect

    from app.sources import hh

    assert "api.hh.ru/token" not in inspect.getsource(hh)



async def test_hh_per_page_and_areas(monkeypatch):
    from app.sources import hh

    sent = []

    async def fake_get(self, http, query):
        sent.append(query)
        return {"items": [], "pages": 1}

    monkeypatch.setenv("HH_APP_TOKEN", "test")
    monkeypatch.setattr(hh.HHAdapter, "_get", fake_get)
    adapter = hh.HHAdapter()
    params = adapter.clean_params({"text": "повар", "areas": ["113", "97"], "per_page": 500, "max_pages": 1})
    assert params["per_page"] == 100
    await adapter.fetch({**params, "per_page": 40})
    query = dict(sent[0])
    assert query["per_page"] == "40" and query["search_field"] == "name"
    assert [v for k, v in sent[0] if k == "area"] == ["113", "97"]
    assert adapter.describe(params) == "«повар», Россия, Узбекистан"

class FakeAdapter(Adapter):
    kind = "rss"
    name = "RSS"

    def __init__(self, items):
        self.items = items

    def clean_params(self, params):
        return params

    def describe(self, params):
        return params["url"]

    async def fetch(self, params, limit=None, **_):
        return self.items[:limit] if limit else self.items


@pytest.fixture
def fake_rss(monkeypatch):
    adapter = FakeAdapter(
        [
            Item("a", "https://example.com/a", "Бухгалтер\nООО Ромашка", utcnow()),
            Item("b", "https://example.com/b", "Курьер\nДоставка", utcnow()),
        ]
    )
    monkeypatch.setitem(ADAPTERS, "rss", adapter)
    return adapter


async def add_source(sm, **overrides) -> int:
    async with sm() as session:
        s = await sources_repo.create(session, "rss", "Тест", {"url": "https://example.com/rss"}, 1)
        for key, value in overrides.items():
            setattr(s, key, value)
        await session.commit()
        return s.id


async def test_collect_saves_only_new_items(harness, fake_rss):
    sm = harness.sessionmaker
    source_id = await add_source(sm)
    async with sm() as session:
        assert await collect.collect_source(session, source_id) == 2
        await session.commit()
    async with sm() as session:
        assert await collect.collect_source(session, source_id) == 0
        await session.commit()
        assert await session.scalar(select(func.count()).select_from(RawPost)) == 2
        normalize_tasks = await session.scalars(select(Task).where(Task.kind == collect.NORMALIZE))
        assert len(list(normalize_tasks)) == 1


async def test_schedule_respects_enabled_and_interval(harness):
    sm = harness.sessionmaker
    due = await add_source(sm)
    await add_source(sm, enabled=False)
    await add_source(sm, last_run_at=utcnow() - timedelta(minutes=10), interval_minutes=60)
    async with sm() as session:
        assert await collect.schedule_due(session) == 1
        assert await collect.schedule_due(session) == 0, "повторно ту же задачу не ставим"
        [task] = await session.scalars(select(Task))
        assert task.payload == {"source_id": due}


def card(**overrides) -> VacancyCard:
    data = dict(
        title="Бухгалтер", category="finance", seniority="unknown", company="ООО Ромашка",
        country="Россия", city="Москва", country_code="RU", on_ship=False, visa="unknown",
        work_format="office", schedule="daily", geo_restrictions=None,
        employment_type="full_time", salary_min=90000, salary_max=None, salary_currency="RUB",
        salary_period="month", experience_years_min=3, skills=["1С"], responsibilities=None,
        requirements=None, perks=None, emails=[], telegram_contacts=[], apply_urls=[],
        apply_method="unknown", summary="Бухгалтер в Ромашку",
    )
    data.update(overrides)
    return VacancyCard(**data)


class FakeClaude:
    def __init__(self, answers):
        self.answers = answers
        self.messages = self

    async def parse(self, **kwargs):
        text = kwargs["messages"][0]["content"]
        for key, analysis in self.answers.items():
            if key in text:
                return SimpleNamespace(
                    stop_reason="end_turn",
                    parsed_output=analysis,
                    usage=SimpleNamespace(input_tokens=1000, output_tokens=200,
                                          cache_creation_input_tokens=0, cache_read_input_tokens=0),
                )
        raise AssertionError(f"неожиданный пост: {text}")


async def test_normalize_and_dedup(harness, fake_rss):
    sm = harness.sessionmaker
    fake_rss.items.append(Item("c", "https://other.com/c", "Бухгалтер снова\nООО Ромашка", utcnow()))
    source_id = await add_source(sm)
    async with sm() as session:
        await collect.collect_source(session, source_id)
        await session.commit()

    claude = FakeClaude(
        {
            "Бухгалтер снова": PostAnalysis(post_type="vacancy", not_vacancy_reason=None,
                                            vacancies=[card(title="Senior Бухгалтер")]),
            "Бухгалтер": PostAnalysis(post_type="vacancy", not_vacancy_reason=None, vacancies=[card()]),
            "Курьер": PostAnalysis(post_type="not_vacancy", not_vacancy_reason="реклама", vacancies=[]),
        }
    )
    stats = await normalize.run(sm, claude, normalize.Settings())
    assert stats.posts == 3 and stats.vacancies == 2 and stats.cost_usd > 0

    async with sm() as session:
        result = await dedup.run(session)
        await session.commit()
        assert result == {"checked": 2, "duplicates": 1}
        unique = await session.scalar(
            select(func.count()).select_from(Vacancy).where(Vacancy.duplicate_of.is_(None))
        )
        assert unique == 1
        statuses = sorted(await session.scalars(select(RawPost.status)))
        assert statuses == ["not_vacancy", "vacancy", "vacancy"]


async def test_daily_budget_stops_normalization(harness, fake_rss):
    sm = harness.sessionmaker
    source_id = await add_source(sm)
    async with sm() as session:
        await collect.collect_source(session, source_id)
        await session.commit()
    stats = await normalize.run(sm, FakeClaude({}), normalize.Settings(max_posts_per_day=0))
    assert stats.posts == 0


def vacancy(id, raw_post_id, **overrides) -> Vacancy:
    data = card().model_dump()
    data.update(overrides)
    return Vacancy(id=id, raw_post_id=raw_post_id, idx=0, source_id=1, posted_at=utcnow(), **data)


def test_dedup_rules():
    base = vacancy(1, 1)
    assert dedup.find_original(vacancy(2, 2, title="Middle бухгалтер"), [base], set()) is base
    assert dedup.find_original(vacancy(3, 3, city="Казань"), [base], set()) is None
    assert dedup.find_original(vacancy(4, 1), [base], set()) is None, "внутри одного поста не склеиваем"

    linked = vacancy(5, 5, company=None, apply_urls=["https://jobs.example.com/42?utm_source=tg"])
    other = vacancy(6, 6, company="Другая", title="Другая должность",
                    apply_urls=["https://jobs.example.com/42"])
    assert dedup.find_original(other, [linked], set()) is linked


async def test_worker_continues_normalization(harness, fake_rss, monkeypatch):
    from app.jobs import tick

    sm = harness.sessionmaker
    sid = await add_source(sm)
    async with sm() as session:
        assert await collect.collect_source(session, sid) == 2
        await session.commit()
    monkeypatch.setattr(normalize, "BATCH_SIZE", 1)
    skip = PostAnalysis(post_type="not_vacancy", not_vacancy_reason="реклама", vacancies=[])
    ctx = tick.Context(sm, _claude=FakeClaude({"Бухгалтер": skip, "Курьер": skip}))
    assert await tick.run_once(ctx)
    assert await tick.run_once(ctx)
    assert not await tick.run_once(ctx)
    async with sm() as session:
        assert await normalize.pending_count(session) == 0
