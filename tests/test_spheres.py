"""Сферы и должности соискателя, свои сферы через Claude, запрет мата, сфера у работодателя и в админке."""

from types import SimpleNamespace

import pytest
from aiogram.methods import AnswerCallbackQuery, SendMessage
from sqlalchemy import select

from app.admin import keyboards as admin_kb
from app.admin.spheres import SphereCb
from app.core.models import Seeker, Sphere, Vacancy
from app.core.moderation import has_profanity
from app.employer import channel
from app.employer.handlers import EmpCb
from app.pipeline import geo
from app.seeker import spheres
from app.seeker.filters import FilterCb
from app.seeker.keyboards import BTN_FILTERS, BTN_VACANCIES
from tests.conftest import ADMIN, ALICE, BOB, joined
from tests.test_admin import login
from tests.test_employer import EMP, HR, fake_parse, post_vacancy, register  # noqa: F401 — фикстура
from tests.test_filters import add, seeker, set_filters, sphere_id
from tests.test_pipeline import card


@pytest.mark.parametrize("text", ["хуй", "Пиздец", "заебал", "бля", "х.у.й", "xyй", "fuck", "охуенно", "п и з д а"])
def test_profanity_caught(text):
    assert has_profanity(text)


@pytest.mark.parametrize(
    "text", ["оскорблять", "небо", "употреблять", "сукно", "Кухонный работник", "хулиган", "корабля", "мандарин", "Хабаровск"]
)
def test_profanity_no_false_positives(text):
    assert not has_profanity(text)


def markups(sent) -> str:
    return " ".join(str(getattr(m, "reply_markup", "")) for m in sent)


class FakeClaude:
    """Отвечает по первому совпавшему ключу; считает вызовы."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.calls = 0
        self.messages = self

    async def parse(self, **kwargs):
        self.calls += 1
        text = kwargs["messages"][0]["content"]
        for key, answer in self.answers.items():
            if key in text:
                return SimpleNamespace(parsed_output=answer, stop_reason="end_turn")
        raise AssertionError(f"неожиданный запрос: {text}")


@pytest.fixture
def claude(monkeypatch):
    fake = FakeClaude({
        "Пекарня": spheres.SphereCheck(
            acceptable=True, reason=None, title="Пекарни и кондитерские",
            positions=[
                spheres.PositionTerms(title="Пекарь-тестовод", terms=["тестовод", "dough maker"]),
                spheres.PositionTerms(title="Формовщик теста", terms=["формовщ"]),
            ],
        ),
        "асдфгх": spheres.SphereCheck(acceptable=False, reason="Это не похоже на сферу работы.", title=None, positions=[]),
        "Пиццайоло": spheres.PositionCheck(
            acceptable=True, reason=None, sphere="Кухня и питание",
            position=spheres.PositionTerms(title="Пиццайоло", terms=["пиццайоло", "pizzaiolo"]),
        ),
        "Дегустатор": spheres.PositionCheck(
            acceptable=True, reason=None, sphere=None,
            position=spheres.PositionTerms(title="Дегустатор", terms=["дегустатор", "taster"]),
        ),
    })
    monkeypatch.setattr(spheres, "client", lambda: fake)
    return fake


async def open_spheres(harness, user=ALICE):
    await harness.say(user, "/start")
    await harness.click(user, FilterCb(action="skipall").pack())
    await harness.say(user, BTN_FILTERS)
    return await harness.click(user, FilterCb(action="edit", value="spheres").pack())


async def test_existing_sphere_found_without_claude(harness, claude):
    await open_spheres(harness)
    sent = await harness.say(ALICE, "кухня")
    assert "Нашёл сферу «Кухня и питание»" in joined(sent) and claude.calls == 0
    await harness.click(ALICE, FilterCb(action="done").pack())
    assert (await seeker(harness)).spheres == [await sphere_id(harness, "kitchen")]


async def test_custom_sphere_created_and_shared(harness, claude):
    await open_spheres(harness)
    sent = await harness.say(ALICE, "Пекарня")
    assert "Добавил сферу «Пекарни и кондитерские»" in joined(sent) and "Пекарь-тестовод" in joined(sent)
    await harness.click(ALICE, FilterCb(action="done").pack())
    async with harness.sessionmaker() as session:
        sphere = await session.scalar(select(Sphere).where(Sphere.title == "Пекарни и кондитерские"))
        assert sphere.created_by == ALICE.id and not sphere.builtin
        assert sphere.positions[0]["terms"][:2] == ["пекарь-тестовод", "тестовод"]
    assert (await seeker(harness)).spheres == [sphere.id]

    # Другой соискатель видит новую сферу в списке и находит её без Claude
    sent = await open_spheres(harness, BOB)
    assert "Пекарни и кондитерские" in markups(sent)
    await harness.say(BOB, "пекарни и кондитерские")
    assert claude.calls == 1


async def test_trash_and_profanity_rejected(harness, claude):
    await open_spheres(harness)
    sent = await harness.say(ALICE, "асдфгх")
    assert "не похоже на сферу" in joined(sent)
    sent = await harness.say(ALICE, "пиздатая работа")
    assert "Без мата" in joined(sent) and claude.calls == 1, "мат не доходит до Claude"
    async with harness.sessionmaker() as session:
        assert await session.scalar(select(Sphere).where(Sphere.builtin.is_(False))) is None


async def test_daily_limit(harness, claude, monkeypatch):
    monkeypatch.setattr(spheres, "AI_CHECKS_PER_DAY", 1)
    await open_spheres(harness)
    await harness.say(ALICE, "асдфгх")
    sent = await harness.say(ALICE, "Пекарня")
    assert "лимит" in joined(sent) and claude.calls == 1


async def test_positions_custom_and_all(harness, claude):
    await harness.say(ALICE, "/start")
    await harness.click(ALICE, FilterCb(action="skipall").pack())
    kitchen = await sphere_id(harness, "kitchen")
    await set_filters(harness, spheres=[kitchen])
    await harness.say(ALICE, BTN_FILTERS)
    await harness.click(ALICE, FilterCb(action="edit", value="positions").pack())
    sent = await harness.say(ALICE, "Пиццайоло, Дегустатор, Повар")
    assert "Отметил: Пиццайоло, Дегустатор, Повар" in joined(sent)
    await harness.click(ALICE, FilterCb(action="done").pack())
    s = await seeker(harness)
    assert [p["title"] for p in s.positions] == ["Повар", "Пиццайоло", "Дегустатор"]
    assert s.positions[1]["sphere_id"] == kitchen and s.positions[2]["sphere_id"] is None
    async with harness.sessionmaker() as session:
        sphere = await session.get(Sphere, kitchen)
        assert any(p["title"] == "Пиццайоло" for p in sphere.positions), "своя должность добавлена в сферу"
        # Синхронизация конфига не стирает должности, добавленные людьми
        await spheres.sync_builtin(session)
        assert any(p["title"] == "Пиццайоло" for p in sphere.positions)

    await harness.click(ALICE, FilterCb(action="edit", value="positions").pack())
    await harness.click(ALICE, FilterCb(action="pos_all").pack())
    assert [p["title"] for p in (await seeker(harness)).positions] == ["Дегустатор"], "своя без сферы остаётся"


def vac(title: str, **extra) -> Vacancy:
    return Vacancy(**{**geo.card_fields(card(title=title)), **extra})


async def test_matcher_rules(harness):
    async with harness.sessionmaker() as session:
        await spheres.ensure(session)
        by_key = {s.key: s for s in await session.scalars(select(Sphere))}
    kitchen, ships, logistics = by_key["kitchen"], by_key["ships"], by_key["logistics"]

    def matcher(sphere_list, positions=()):
        return spheres.build_matcher(Seeker(spheres=[s.id for s in sphere_list], positions=list(positions)), sphere_list)

    everything = matcher([])
    assert everything.ok(vac("Бухгалтер"))

    m = matcher([kitchen])
    assert m.ok(vac("Повар горячего цеха")) and m.ok(vac("Sous Chef")) and m.ok(vac("Кухонный работник"))
    assert not m.ok(vac("Бухгалтер")) and m.ok(vac("Менеджер", sphere_id=kitchen.id)), "сфера работодателя"

    cook = {**kitchen.positions[0], "sphere_id": kitchen.id}
    m = matcher([kitchen, logistics], [cook])
    assert m.ok(vac("Повар")) and not m.ok(vac("Кондитер")), "в кухне — только выбранная должность"
    assert m.ok(vac("Кладовщик")), "в логистике должности не выбраны — вся сфера"

    m = matcher([ships])
    assert m.ok(vac("Housekeeping Supervisor", on_ship=True)) and not m.ok(vac("Housekeeping Supervisor"))
    waiter = {**ships.positions[2], "sphere_id": ships.id, "ship": True}
    m = matcher([ships], [waiter])
    assert m.ok(vac("Assistant Waiter", on_ship=True)) and not m.ok(vac("Bartender", on_ship=True))
    assert not m.ok(vac("Waiter")), "официант на берегу — не судно"

    own = {"title": "Дегустатор", "terms": ["дегустатор"], "sphere_id": None}
    assert matcher([], [own]).ok(vac("Дегустатор вин")) and not matcher([], [own]).ok(vac("Повар"))


async def test_multiple_cities(harness):
    await harness.say(ALICE, "/start")
    await add(harness, title="Повар в Казани", city="Казань")
    await add(harness, title="Повар в Самаре", city="Самара")
    await set_filters(harness, city="Москва, Казань")
    text = joined(await harness.say(ALICE, BTN_VACANCIES))
    assert "Повар в Казани" in text and "Повар в Самаре" not in text


async def test_profanity_guard_in_states(harness, fake_parse):
    await harness.say(ALICE, "/start")
    await harness.click(ALICE, FilterCb(action="skipall").pack())
    await harness.say(ALICE, BTN_FILTERS)
    await harness.click(ALICE, FilterCb(action="edit", value="city").pack())
    sent = await harness.say(ALICE, "Москва, ебучий город")
    assert "Без мата" in joined(sent)
    await harness.say(ALICE, "Тбилиси")
    assert (await seeker(harness)).city == "Тбилиси", "состояние сохранилось, можно переписать"

    await register(harness)
    from app.employer import handlers as eh

    await harness.say(HR, eh.BTN_POST, EMP)
    sent = await harness.say(HR, "Нужен бухгалтер, нахуй опыт не нужен", EMP)
    assert "Без мата" in joined(sent)
    async with harness.sessionmaker() as session:
        assert await session.scalar(select(Vacancy)) is None


async def test_employer_sphere_and_channel_tag(harness, fake_parse):
    await register(harness)
    vacancy_id = await post_vacancy(harness)
    quality = await sphere_id(harness, "quality")
    sent = await harness.click(HR, EmpCb(action="field", id=vacancy_id, arg="category").pack(), EMP)
    assert "Качество и пищевая безопасность" in markups(sent) and "IT" not in markups(sent)
    await harness.click(HR, EmpCb(action="set", id=vacancy_id, arg=f"sphere={quality}").pack(), EMP)
    await harness.click(HR, EmpCb(action="set", id=vacancy_id, arg="schedule=rotation").pack(), EMP)
    async with harness.sessionmaker() as session:
        vacancy = await session.get(Vacancy, vacancy_id)
        assert vacancy.sphere_id == quality and vacancy.schedule == "rotation"
        title = await spheres.title_of(session, vacancy.sphere_id)
    assert channel.post_text(vacancy, title).endswith("#Качество_и_пищевая_безопасность")


async def test_admin_hides_custom_sphere(harness, claude):
    await open_spheres(harness)
    await harness.say(ALICE, "Пекарня")
    await harness.click(ALICE, FilterCb(action="done").pack())
    async with harness.sessionmaker() as session:
        sphere = await session.scalar(select(Sphere).where(Sphere.builtin.is_(False)))

    await login(harness)
    sent = await harness.say(ADMIN, admin_kb.BTN_SPHERES)
    assert "Пекарни и кондитерские" in joined(sent) and "выбрали 1" in joined(sent)
    sent = await harness.click(ADMIN, SphereCb(action="hide", id=sphere.id).pack())
    assert any(isinstance(m, AnswerCallbackQuery) and "скрыта" in (m.text or "") for m in sent)
    assert (await seeker(harness)).spheres == []

    kitchen = await sphere_id(harness, "kitchen")
    sent = await harness.click(ADMIN, SphereCb(action="hide", id=kitchen).pack())
    assert any(isinstance(m, AnswerCallbackQuery) and m.show_alert for m in sent), "встроенную скрыть нельзя"


async def test_sync_migrates_legacy_categories(harness):
    await harness.say(ALICE, "/start")
    await set_filters(harness, categories=["hospitality", "it"])
    async with harness.sessionmaker() as session:
        await spheres.sync_builtin(session)
        assert await spheres.migrate_categories(session) == 1
        await session.commit()
    s = await seeker(harness)
    assert s.spheres == [await sphere_id(harness, "service")] and s.categories == []
