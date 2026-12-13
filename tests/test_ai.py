"""AI-адаптация CV: проверки фактов, повтор с подсказкой, путь от кнопки до файлов, лимит."""

from types import SimpleNamespace

import pytest
from aiogram.methods import AnswerCallbackQuery, SendDocument, SendMessage
from sqlalchemy import select

from app.ai import render, tailor
from app.ai.claude import Usage
from app.ai.schemas import (
    Contacts,
    CVProfile,
    EducationItem,
    ExperienceItem,
    TailoredCV,
    TailoredExperience,
    TailoredSkill,
)
from app.core.models import AiJob, BotKind, CVFile, Task, Vacancy
from app.jobs import cv as cv_jobs
from app.jobs import tick
from app.seeker import handlers as h
from app.seeker.keyboards import SeekerCb
from app.pipeline import geo
from tests.conftest import ADMIN, ALICE, joined
from tests.test_filters import add
from tests.test_pipeline import card
from tests.test_seeker import doc

PROFILE = CVProfile(
    language="ru", full_name="Алиса Иванова", headline="Бухгалтер", location="Москва",
    contacts=Contacts(email="alice@example.com", phone=None, telegram="@alice", links=[]),
    summary="Бухгалтер с опытом 6 лет",
    experience=[
        ExperienceItem(company="ООО Ромашка", role="Бухгалтер", period="2019 — н.в.", location="Москва",
                       achievements=["Вела учёт 3 юрлиц в 1С", "Сократила закрытие месяца до 5 дней"]),
    ],
    education=[EducationItem(institution="РЭУ", degree="Бакалавр", period="2013–2017")],
    skills=["1С", "Excel", "МСФО"], languages=["Английский — B1"], certifications=[],
)


def result(**overrides) -> TailoredCV:
    data = dict(
        language="ru", full_name="Алиса Иванова", location="Москва",
        headline="Главный бухгалтер", summary="Шесть лет веду учёт в 1С.",
        skills=[TailoredSkill(index=0, name="1С"), TailoredSkill(index=2, name="МСФО")],
        experience=[TailoredExperience(index=0, role="Бухгалтер", period="2019 — н.в.", bullets=["Вела учёт 3 юрлиц в 1С"])],
        education=["РЭУ, бакалавр, 2013–2017"], languages=["Английский — B1"],
        cover_letter="Откликаюсь на позицию главного бухгалтера. Шесть лет веду учёт в 1С. Готова обсудить детали.",
    )
    data.update(overrides)
    return TailoredCV(**data)


def vacancy() -> Vacancy:
    return Vacancy(**geo.card_fields(card(title="Главный бухгалтер", requirements="Опыт от 5 лет")))


def test_problems_and_sanitize():
    bad = result(
        skills=[TailoredSkill(index=0, name="1C"), TailoredSkill(index=9, name="SAP")],
        experience=[
            TailoredExperience(index=0, role="Бухгалтер", period="2015 — н.в.",
                               bullets=["Вела учёт 3 юрлиц", "Сэкономила 40% бюджета"]),
            TailoredExperience(index=7, role="Директор", period=None, bullets=["Руководил"]),
        ],
        cover_letter="Работаю 6 лет. Увеличила прибыль на 25%. Готова обсудить.",
    )
    found = tailor.problems(bad, PROFILE, vacancy())
    assert any("40" in p for p in found) and any("25" in p for p in found) and any("index=7" in p for p in found)
    assert any("skills[1].index=9" in p for p in found)
    assert not any("['6']" in p for p in found), "6 лет есть в резюме — это не выдумка"

    clean = tailor.sanitize(bad, PROFILE, vacancy())
    assert [s.name for s in clean.skills] == ["1C"], "SAP нет в резюме; 1C латиницей — тот же навык по номеру"
    assert [e.index for e in clean.experience] == [0]
    assert clean.experience[0].bullets == ["Вела учёт 3 юрлиц"]
    assert clean.experience[0].period == "2019 — н.в.", "период с выдуманным годом заменён исходным"
    assert "25%" not in clean.cover_letter and "Готова обсудить" in clean.cover_letter


class FakeClaude:
    """Отвечает по схеме запроса: CVProfile — распознавание, TailoredCV — адаптация."""

    def __init__(self, tailored: list[TailoredCV]):
        self.tailored = list(tailored)
        self.calls: list[dict] = []
        self.beta = SimpleNamespace(messages=self)

    async def parse(self, **kwargs):
        self.calls.append(kwargs)
        schema = kwargs["output_format"]
        assert kwargs["model"] == "claude-opus-5" and kwargs["fallbacks"] == "default"
        parsed = PROFILE if schema is CVProfile else self.tailored.pop(0)
        usage = SimpleNamespace(input_tokens=2000, output_tokens=1000, cache_creation_input_tokens=0,
                                cache_read_input_tokens=0)
        return SimpleNamespace(stop_reason="end_turn", parsed_output=parsed, usage=usage)


async def test_tailor_retries_once_with_feedback():
    claude = FakeClaude([result(cover_letter="Увеличила прибыль на 25%."), result()])
    usage = Usage()
    out = await tailor.tailor(claude, PROFILE, vacancy(), usage)
    assert len(claude.calls) == 2
    feedback = claude.calls[1]["messages"][0]["content"][-1]["text"]
    assert "не прошёл проверку" in feedback and "25" in feedback
    assert out.cover_letter.startswith("Откликаюсь") and usage.cost_usd > 0


def test_render_files():
    pdf, docx = render.pdf_bytes(result(), PROFILE), render.docx_bytes(result(), PROFILE)
    assert pdf.startswith(b"%PDF") and docx[:2] == b"PK"
    assert render.file_stem(PROFILE.full_name, "ООО Ромашка").startswith("cv_alisa_ivanova")


@pytest.fixture
def ai(harness, monkeypatch):
    claude = FakeClaude([result() for _ in range(5)])
    downloads = []

    async def fake_fetch(bot, file_id):
        downloads.append(file_id)
        return b"%PDF-1.4 fake"

    monkeypatch.setattr(cv_jobs, "fetch_file", fake_fetch)

    async def no_digests(*args):
        return 0

    # Здесь проверяем только адаптацию: сборы источников и подборки не планируем
    monkeypatch.setattr(tick.digest, "schedule_digests", no_digests)
    monkeypatch.setattr(tick.collect, "schedule_due", no_digests)
    ctx = tick.Context(harness.sessionmaker, config=harness.config)
    ctx._claude = claude
    ctx._bots[BotKind.SEEKER] = harness.bots[BotKind.SEEKER]
    return SimpleNamespace(claude=claude, ctx=ctx, downloads=downloads)


async def upload_cv(harness, user=ALICE, name="cv.pdf"):
    await harness.say(user, h.BTN_CV)
    await harness.say(user, None, document=doc(name))


async def test_tailor_end_to_end(harness, ai):
    vacancy_id = await add(harness, title="Главный бухгалтер", company="Ромашка")
    await upload_cv(harness)

    sent = await harness.click(ALICE, SeekerCb(action="tailor", id=vacancy_id).pack())
    assert "Готовлю CV" in joined(sent) and "Первый раз чуть дольше" in joined(sent)
    sent = await harness.click(ALICE, SeekerCb(action="tailor", id=vacancy_id).pack())
    [answer] = [m for m in sent if isinstance(m, AnswerCallbackQuery)]
    assert "Уже готовлю" in answer.text

    bot = harness.bots[BotKind.SEEKER]
    bot.sent.clear()
    assert await tick.run_once(ai.ctx)
    documents = [m for m in bot.sent if isinstance(m, SendDocument)]
    assert [d.document.filename.rsplit(".", 1)[1] for d in documents] == ["pdf", "docx"]
    letter = joined([m for m in bot.sent if isinstance(m, SendMessage)])
    assert "Сопроводительное письмо" in letter and "Откликаюсь на позицию" in letter

    async with harness.sessionmaker() as session:
        [job] = await session.scalars(select(AiJob))
        assert job.status == "done" and job.cost_usd > 0 and job.result["headline"] == "Главный бухгалтер"
        [cv] = await session.scalars(select(CVFile))
        assert cv.profile["full_name"] == "Алиса Иванова"

    # Вторая адаптация: резюме уже распознано, файл не качаем и не распознаём заново
    other = await add(harness, title="Бухгалтер по МСФО")
    await harness.click(ALICE, SeekerCb(action="tailor", id=other).pack())
    calls_before = len(ai.claude.calls)
    assert await tick.run_once(ai.ctx)
    assert len(ai.downloads) == 1 and len(ai.claude.calls) == calls_before + 1


async def test_daily_limit_and_admin_bypass(harness, ai):
    ids = [await add(harness, title=f"Вакансия {i}") for i in range(4)]
    await upload_cv(harness)
    for vacancy_id in ids[:3]:
        await harness.click(ALICE, SeekerCb(action="tailor", id=vacancy_id).pack())
    sent = await harness.click(ALICE, SeekerCb(action="tailor", id=ids[3]).pack())
    [answer] = [m for m in sent if isinstance(m, AnswerCallbackQuery)]
    assert "лимит на день" in answer.text

    await upload_cv(harness, user=ADMIN)
    for vacancy_id in ids:
        await harness.click(ADMIN, SeekerCb(action="tailor", id=vacancy_id).pack())
    async with harness.sessionmaker() as session:
        jobs = list(await session.scalars(select(AiJob).where(AiJob.seeker_id == ADMIN.id)))
        assert len(jobs) == 4, "у админа лимита нет"


async def test_without_cv_asks_to_upload(harness, ai):
    vacancy_id = await add(harness, title="Бухгалтер")
    await harness.say(ALICE, "/start")
    sent = await harness.click(ALICE, SeekerCb(action="tailor", id=vacancy_id).pack())
    assert "Сначала загрузи" in joined(sent) and "Пришли резюме файлом" in joined(sent)


async def test_unreadable_cv_fails_without_using_limit(harness, ai):
    vacancy_id = await add(harness, title="Бухгалтер")
    await upload_cv(harness, name="old.doc")
    await harness.click(ALICE, SeekerCb(action="tailor", id=vacancy_id).pack())
    bot = harness.bots[BotKind.SEEKER]
    bot.sent.clear()
    assert await tick.run_once(ai.ctx)
    assert "сохрани резюме в PDF или DOCX" in joined(bot.sent)
    async with harness.sessionmaker() as session:
        [job] = await session.scalars(select(AiJob))
        assert job.status == "failed"
        assert await cv_jobs.used_today(session, ALICE.id, harness.config) == 0
        assert not list(await session.scalars(select(Task).where(Task.status == "pending")))
