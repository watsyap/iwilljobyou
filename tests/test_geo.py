"""География: кого показываем соискателям и классификация уже собранных вакансий."""

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.models import RawPost, Source, Vacancy, utcnow
from app.pipeline import geo
from app.pipeline.schema import GeoInfo
from app.seeker import keyboards as kb
from app.tools import geo as geo_tool
from tests.conftest import ALICE, joined
from tests.test_filters import add
from tests.test_pipeline import card


@pytest.mark.parametrize(
    "code, on_ship, visa, ok",
    [
        ("KZ", False, "unknown", True),       # СНГ
        ("RU", False, "required", True),      # СНГ — всегда
        ("GE", False, "unknown", True),       # безвиз для РФ
        ("TH", False, "unknown", True),
        (None, False, "unknown", True),       # страна не указана
        ("US", False, "employer_provides", False),
        ("CA", False, "not_required", False),
        ("DE", False, "unknown", False),
        ("RS", False, "unknown", False),      # Европа, хоть и безвиз
        ("AE", False, "unknown", False),      # Персидский залив
        ("QA", False, "employer_provides", False),
        ("IN", False, "unknown", False),      # нужна виза
        ("IN", False, "employer_provides", True),
        ("SG", False, "not_required", True),
        (None, True, "unknown", True),        # судно без требований к визе
        (None, True, "employer_provides", True),
        (None, True, "required", False),      # судно, нужна C1/D или шенген
        ("us", False, "unknown", False),      # регистр не важен
    ],
)
def test_allowed(code, on_ship, visa, ok):
    assert geo.allowed(code, on_ship, visa) is ok


def test_card_fields_normalizes_code():
    data = geo.card_fields(card(country_code=" ge ", country="Грузия"))
    assert data["country_code"] == "GE" and data["geo_ok"] is True
    assert geo.card_fields(card(country_code="USA"))["country_code"] is None


async def test_feed_hides_blocked_countries(harness):
    await harness.say(ALICE, "/start")
    await add(harness, **geo.card_fields(card(title="Повар в Тбилиси", country_code="GE")))
    await add(harness, **geo.card_fields(card(title="Повар в Нью-Йорке", country_code="US")))
    await add(harness, **geo.card_fields(card(title="Повар в Дубае", country_code="AE")))
    await add(harness, **geo.card_fields(card(title="Повар на лайнере", country_code=None, on_ship=True)))
    await add(harness, **geo.card_fields(card(title="Стюард, нужна C1/D", country_code=None, on_ship=True, visa="required")))
    await add(harness, title="Повар без классификации", geo_ok=None)
    text = joined(await harness.say(ALICE, kb.BTN_VACANCIES))
    assert "Повар в Тбилиси" in text and "Повар на лайнере" in text
    for hidden in ("Нью-Йорке", "Дубае", "C1/D", "без классификации"):
        assert hidden not in text


class FakeGeoClaude:
    def __init__(self, answers: dict[str, GeoInfo]):
        self.answers = answers
        self.messages = self

    async def parse(self, **kwargs):
        text = kwargs["messages"][0]["content"]
        for key, info in self.answers.items():
            if key in text:
                return SimpleNamespace(
                    stop_reason="end_turn",
                    parsed_output=info,
                    usage=SimpleNamespace(input_tokens=500, output_tokens=30,
                                          cache_creation_input_tokens=0, cache_read_input_tokens=0),
                )
        raise AssertionError(text)


async def test_classify_existing_and_recompute(harness, monkeypatch):
    sm = harness.sessionmaker
    async with sm() as session:
        source = Source(kind="rss", title="t", params={}, enabled=True, publish_to_channel=False,
                        interval_minutes=60, last_new=0)
        session.add(source)
        await session.flush()
        for i, title in enumerate(["Cook in Austin", "Повар в Алматы", "Waiter on cruise ship"]):
            post = RawPost(source_id=source.id, external_id=str(i), text=f"{title} — full text", payload={},
                           status="vacancy")
            session.add(post)
            await session.flush()
            data = card(title=title).model_dump()
            session.add(Vacancy(raw_post_id=post.id, idx=0, source_id=source.id, posted_at=utcnow(), **data))
        await session.commit()

    claude = FakeGeoClaude({
        "Austin": GeoInfo(country_code="US", on_ship=False, visa="unknown"),
        "Алматы": GeoInfo(country_code="kz", on_ship=False, visa="unknown"),
        "cruise": GeoInfo(country_code=None, on_ship=True, visa="not_required"),
    })
    result = await geo_tool.classify(sm, claude)
    assert result["classified"] == 3 and result["errors"] == 0
    async with sm() as session:
        rows = {v.title: v for v in await session.scalars(select(Vacancy))}
        assert rows["Cook in Austin"].geo_ok is False
        assert rows["Повар в Алматы"].country_code == "KZ" and rows["Повар в Алматы"].geo_ok is True
        assert rows["Waiter on cruise ship"].on_ship and rows["Waiter on cruise ship"].geo_ok is True
        # Второй запуск ничего не трогает
        assert (await geo_tool.classify(sm, claude))["classified"] == 0

        # Правка списков стран → пересчёт без Claude
        monkeypatch.setattr(geo, "config", lambda: {"cis": set(), "blocked": {"KZ"}, "visa_free": set()})
        assert await geo_tool.recompute(session) == 1
        assert (await session.get(Vacancy, rows["Повар в Алматы"].id)).geo_ok is False


async def test_schedule_backfill(harness):
    from app.tools import schedule as schedule_tool

    sm = harness.sessionmaker
    async with sm() as session:
        source = Source(kind="rss", title="t", params={}, enabled=True, publish_to_channel=False,
                        interval_minutes=60, last_new=0)
        session.add(source)
        await session.flush()
        for i, title in enumerate(["Повар 2/2", "Монтажник вахта"]):
            post = RawPost(source_id=source.id, external_id=str(i), text=title, payload={}, status="vacancy")
            session.add(post)
            await session.flush()
            data = card(title=title, schedule="unknown").model_dump()
            session.add(Vacancy(raw_post_id=post.id, idx=0, source_id=source.id, posted_at=utcnow(), **data))
        await session.commit()

    claude = FakeGeoClaude({
        "2/2": schedule_tool.ScheduleInfo(schedule="shift"),
        "вахта": schedule_tool.ScheduleInfo(schedule="rotation"),
    })
    result = await schedule_tool.classify(sm, claude)
    assert result["found"] == {"shift": 1, "rotation": 1}
    async with sm() as session:
        assert {v.title: v.schedule for v in await session.scalars(select(Vacancy))} == {
            "Повар 2/2": "shift", "Монтажник вахта": "rotation"
        }
