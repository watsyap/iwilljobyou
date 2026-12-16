"""Фильтры соискателя, анкета, лента по фильтрам и ежедневная подборка."""

import dataclasses
from datetime import datetime, timedelta, timezone

import pytest
from aiogram.methods import SendMessage
from sqlalchemy import select

from app.core.models import BotKind, Delivery, RawPost, Seeker, Source, Sphere, Task, Vacancy, utcnow
from app.jobs import digest
from app.pipeline import match
from app.seeker import keyboards as kb
from app.seeker import spheres
from app.seeker.filters import FilterCb, parse_keywords, parse_salary
from app.pipeline import geo
from tests.conftest import ALICE, joined
from tests.test_pipeline import card

# --- Правила подбора ---


def v(**overrides) -> Vacancy:
    return Vacancy(**{**geo.card_fields(card()), **overrides})


@pytest.mark.parametrize(
    "vacancy, city, ok",
    [
        (dict(work_format="remote", city=None), "Москва", True),
        (dict(work_format="office", city="Москва"), "москва", True),
        (dict(work_format="office", city="Москва"), "мск", True),
        (dict(work_format="office", city="Казань"), "Москва", False),
        (dict(work_format="office", city="Казань"), "Москва, Казань", True),
        (dict(work_format="office", city=None), "Москва", False),
        (dict(work_format="office", city="Казань"), None, True),
    ],
)
def test_place(vacancy, city, ok):
    assert match.place_ok(v(**vacancy), city) is ok


@pytest.mark.parametrize(
    "schedule, chosen, ok",
    [
        ("shift", [], True),
        ("shift", ["shift", "rotation"], True),
        ("daily", ["rotation"], False),
        ("unknown", ["rotation"], True),
    ],
)
def test_schedule(schedule, chosen, ok):
    assert match.schedule_ok(v(schedule=schedule), chosen) is ok


def test_salary_and_keywords():
    assert match.salary_ok(v(salary_min=None, salary_max=None), 150000, "RUB"), "без зарплаты не отсеиваем"
    assert not match.salary_ok(v(salary_min=80000, salary_max=100000, salary_currency="RUR"), 150000, "RUB")
    assert match.salary_ok(v(salary_max=200000, salary_currency="RUB"), 150000, "RUB")
    assert match.salary_ok(v(salary_max=2000, salary_currency="USD"), 150000, "RUB"), "разные валюты не сравниваем"
    assert match.keywords_ok(v(skills=["1С", "Excel"]), ["excel"])
    assert not match.keywords_ok(v(skills=["1С"]), ["figma"])


def test_parsers():
    assert parse_salary("150 000") == (150000, "RUB")
    assert parse_salary("150к") == (150000, "RUB")
    assert parse_salary("$2000") == (2000, "USD")
    assert parse_salary("3000 eur") == (3000, "EUR")
    assert parse_salary("много") is None
    assert parse_keywords("Figma, дизайн-система;  ,UX") == ["Figma", "дизайн-система", "UX"]


# --- Анкета ---


async def seeker(harness, user=ALICE) -> Seeker:
    async with harness.sessionmaker() as session:
        return await session.get(Seeker, user.id)


async def sphere_id(harness, key: str) -> int:
    async with harness.sessionmaker() as session:
        await spheres.ensure(session)
        await session.commit()
        return await session.scalar(select(Sphere.id).where(Sphere.key == key))


async def test_wizard(harness):
    sent = await harness.say(ALICE, "/start")
    assert "Какая сфера" in joined(sent) and "Кухня и питание" in str(sent[-1].reply_markup)
    assert "IT" not in str(sent[-1].reply_markup), "только наши сферы"
    kitchen, logistics = await sphere_id(harness, "kitchen"), await sphere_id(harness, "logistics")

    await harness.click(ALICE, FilterCb(action="toggle", value=str(logistics)).pack())
    await harness.click(ALICE, FilterCb(action="toggle", value=str(kitchen)).pack())
    sent = await harness.click(ALICE, FilterCb(action="done").pack())
    assert "На какие должности" in joined(sent) and "Кладовщик" in str(sent[-1].reply_markup)

    await harness.click(ALICE, FilterCb(action="toggle", value="0").pack())  # Повар — первая должность кухни
    sent = await harness.click(ALICE, FilterCb(action="done").pack())
    assert "Какой формат" in joined(sent)

    await harness.click(ALICE, FilterCb(action="toggle", value="rotation").pack())
    await harness.click(ALICE, FilterCb(action="toggle", value="shift").pack())
    sent = await harness.click(ALICE, FilterCb(action="done").pack())
    assert "В каком городе" in joined(sent)
    assert "Тбилиси" not in str(sent[-1].reply_markup), "без кнопок с готовыми городами"

    sent = await harness.say(ALICE, "Москва, Казань")
    assert "Зарплата от" in joined(sent)
    sent = await harness.say(ALICE, "150к")
    assert "Во сколько присылать" in joined(sent)
    sent = await harness.click(ALICE, FilterCb(action="hour", value="8").pack())
    assert "Готово" in joined(sent) and "Должности: Повар" in joined(sent)

    s = await seeker(harness)
    assert s.spheres == [kitchen, logistics], "порядок как в списке сфер"
    assert [p["title"] for p in s.positions] == ["Повар"] and s.positions[0]["sphere_id"] == kitchen
    assert s.schedules == ["shift", "rotation"] and s.city == "Москва, Казань"
    assert (s.salary_min, s.salary_currency, s.digest_hour) == (150000, "RUB", 8)
    assert s.onboarded_at is not None

    sent = await harness.say(ALICE, "/start")
    assert "Какая сфера" not in joined(sent), "анкета только один раз"


async def test_formats_are_schedules(harness):
    await harness.say(ALICE, "/start")
    await harness.click(ALICE, FilterCb(action="skip").pack())
    sent = await harness.click(ALICE, FilterCb(action="skip").pack())
    assert "Какой формат" in joined(sent)
    buttons = " ".join(str(getattr(m, "reply_markup", "")) for m in sent)
    assert all(t in buttons for t in ("Посменно", "Вахта", "Ежедневно"))
    assert "Удалёнка" not in buttons and "Офис" not in buttons
    await harness.click(ALICE, FilterCb(action="toggle", value="daily").pack())
    sent = await harness.click(ALICE, FilterCb(action="done").pack())
    assert "В каком городе" in joined(sent)
    assert (await seeker(harness)).schedules == ["daily"]


async def test_skip_all(harness):
    await harness.say(ALICE, "/start")
    sent = await harness.click(ALICE, FilterCb(action="skipall").pack())
    assert "Пока покажу все вакансии" in joined(sent)
    s = await seeker(harness)
    assert s.onboarded_at is not None and not match.has_filters(s) and s.digest_hour == 10


async def test_edit_from_menu(harness):
    await harness.say(ALICE, "/start")
    await harness.click(ALICE, FilterCb(action="skipall").pack())
    await harness.say(ALICE, kb.BTN_FILTERS)
    await harness.click(ALICE, FilterCb(action="edit", value="keywords").pack())
    sent = await harness.say(ALICE, "Excel, 1С")
    assert "Ключевые слова: Excel, 1С" in joined(sent), "после правки — снова меню фильтров"
    await harness.click(ALICE, FilterCb(action="edit", value="levels").pack())
    await harness.click(ALICE, FilterCb(action="toggle", value="senior").pack())
    await harness.click(ALICE, FilterCb(action="done").pack())
    s = await seeker(harness)
    assert s.keywords == ["Excel", "1С"] and s.seniorities == ["senior"]

    await harness.click(ALICE, FilterCb(action="reset").pack())
    assert not match.has_filters(await seeker(harness))


# --- Лента и подборка ---


async def add(harness, **fields) -> int:
    async with harness.sessionmaker() as session:
        source = await session.scalar(select(Source))
        if source is None:
            source = Source(kind="rss", title="t", params={}, enabled=True, publish_to_channel=False,
                            interval_minutes=60, last_new=0)
            session.add(source)
            await session.flush()
        post = RawPost(source_id=source.id, external_id=str(utcnow().timestamp()) + fields.get("title", ""),
                       text="x", payload={}, status="vacancy")
        session.add(post)
        await session.flush()
        created = fields.pop("created_at", utcnow())
        vacancy = Vacancy(raw_post_id=post.id, idx=0, source_id=source.id, posted_at=created, created_at=created,
                          **{**geo.card_fields(card()), **fields})
        session.add(vacancy)
        await session.commit()
        return vacancy.id


async def set_filters(harness, **fields) -> None:
    async with harness.sessionmaker() as session:
        s = await session.get(Seeker, ALICE.id)
        for key, value in fields.items():
            setattr(s, key, value)
        s.onboarded_at = s.onboarded_at or utcnow()
        await session.commit()


async def test_feed_uses_filters(harness):
    await harness.say(ALICE, "/start")
    await add(harness, title="Бухгалтер", category="finance")
    await add(harness, title="Повар горячего цеха", category="hospitality")
    await set_filters(harness, spheres=[await sphere_id(harness, "kitchen")])
    sent = await harness.say(ALICE, kb.BTN_VACANCIES)
    assert "Повар горячего цеха" in joined(sent) and "Бухгалтер" not in joined(sent)

    await set_filters(harness, spheres=[await sphere_id(harness, "quality")])
    sent = await harness.say(ALICE, kb.BTN_VACANCIES)
    assert "По твоим фильтрам пока ничего" in joined(sent)


@pytest.fixture
def clock(monkeypatch):
    """Подменяет «сейчас» для подборки. Время по Москве = UTC+3."""
    now = {"value": datetime(2026, 12, 14, 7, 5, tzinfo=timezone.utc)}  # 10:05 МСК
    monkeypatch.setattr(digest, "utcnow", lambda: now["value"])
    return now


async def digest_tasks(harness) -> list[Task]:
    async with harness.sessionmaker() as session:
        return list(await session.scalars(select(Task).where(Task.kind == digest.DIGEST)))


async def test_digest_scheduling(harness, clock):
    await harness.say(ALICE, "/start")
    await set_filters(harness, digest_hour=10)
    async with harness.sessionmaker() as session:
        assert await digest.schedule_digests(session, harness.config) == 1
        assert await digest.schedule_digests(session, harness.config) == 0, "второй раз не ставим"
        await session.commit()

    await set_filters(harness, digest_hour=12)
    async with harness.sessionmaker() as session:
        await session.execute(Task.__table__.delete())
        assert await digest.schedule_digests(session, harness.config) == 0, "12:00 ещё не наступило"
        await session.commit()


async def test_digest_sends_new_matching_once(harness, clock):
    await harness.say(ALICE, "/start")
    await set_filters(harness, spheres=[await sphere_id(harness, "kitchen")], digest_hour=10)
    await add(harness, title="Повар-универсал", category="hospitality")
    await add(harness, title="Бухгалтер", category="finance")
    bot = harness.bots[BotKind.SEEKER]

    bot.sent.clear()
    async with harness.sessionmaker() as session:
        assert await digest.send_digest(session, bot, harness.config, ALICE.id) == 1
    texts = joined([m for m in bot.sent if isinstance(m, SendMessage)])
    assert "Подборка на сегодня" in texts and "Повар-универсал" in texts and "Бухгалтер" not in texts

    async with harness.sessionmaker() as session:
        assert await digest.send_digest(session, bot, harness.config, ALICE.id) == 0, "сегодня уже было"
        assert len(list(await session.scalars(select(Delivery)))) == 1

    clock["value"] += timedelta(days=1)
    await add(harness, title="Шеф-повар", category="hospitality", created_at=clock["value"])
    bot.sent.clear()
    async with harness.sessionmaker() as session:
        assert await digest.send_digest(session, bot, harness.config, ALICE.id) == 1
    texts = joined([m for m in bot.sent if isinstance(m, SendMessage)])
    assert "Шеф-повар" in texts and "Повар-универсал" not in texts, "без повторов"


async def test_digest_limit_after_trial(harness, clock):
    await harness.say(ALICE, "/start")
    await set_filters(harness, trial_until=clock["value"] - timedelta(days=1))
    for i in range(3):
        await add(harness, title=f"Вакансия {i}")
    config = dataclasses.replace(harness.config, digest_limit_after_trial=2)
    async with harness.sessionmaker() as session:
        assert await digest.send_digest(session, harness.bots[BotKind.SEEKER], config, ALICE.id) == 2


def test_keyword_boundaries_and_normalization():
    assert not match.keywords_ok(v(title="Waiter"), ["IT"])
    assert match.keywords_ok(v(title="IT specialist"), ["it"])
    assert match.keywords_ok(v(title="Требуются повара"), ["повар"])
    assert match.keywords_ok(v(title="Стажёр"), ["стажер"])


async def test_feed_searches_past_first_batch(harness, monkeypatch):
    monkeypatch.setattr(match, "SCAN_LIMIT", 1)
    await harness.say(ALICE, "/start")
    first = await add(harness, title="Курьер", city="Тбилиси", work_format="office")
    second = await add(harness, title="Повар", city="Тбилиси", work_format="office")
    await add(harness, title="Кладовщик", city="Москва", work_format="office")
    await set_filters(harness, city="Tbilisi")
    async with harness.sessionmaker() as session:
        user = await session.get(Seeker, ALICE.id)
        assert [x.id for x in await match.matching(session, user, limit=1)] == [second]
        assert [x.id for x in await match.matching(session, user, offset=1)] == [first]


async def test_source_activity_separates_raw_and_visible(harness):
    from app.core.repo import sources

    vid = await add(harness, title="Повар")
    await add(harness, title="Скрытая", geo_ok=False)
    await add(harness, title="Дубль", duplicate_of=vid)
    await add(harness, title="Старая", created_at=utcnow() - timedelta(days=31))
    async with harness.sessionmaker() as session:
        sid = (await session.get(Vacancy, vid)).source_id
        session.add(RawPost(source_id=sid, external_id="pending", text="x", status="new"))
        session.add(RawPost(source_id=sid, external_id="failed", text="x", status="error"))
        await session.flush()
        stats = await sources.activity(session, [sid, 999])
        assert stats[sid] == dict(received=6, waiting=1, errors=1, visible=1, geo=1, duplicates=1)
        assert not any(stats[999].values())
