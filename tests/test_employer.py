"""Бот работодателей: регистрация, вакансия, модерация, канал, отклик кандидата."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendDocument, SendMessage
from aiogram.types import User
from sqlalchemy import select

from app.admin import keyboards as admin_kb
from app.admin.moderation import Mod
from app.core.models import Application, BotKind, Employer, Seeker, Task, Vacancy, utcnow
from app.core.repo import employer as repo
from app.employer import handlers as eh
from app.employer.handlers import EmpCb
from app.jobs import cv as cv_jobs
from app.jobs import employer as employer_jobs
from app.jobs import tick
from app.seeker import handlers as sh
from app.seeker.keyboards import SeekerCb
from tests.conftest import ADMIN, ALICE, CHANNEL, PASSWORD, joined
from tests.test_pipeline import card
from tests.test_seeker import doc

EMP = BotKind.EMPLOYER
HR = User(id=500, is_bot=False, first_name="Анна", username="anna_hr")

VACANCY_TEXT = "Ищем главного бухгалтера в Москву, офис, от 150 000 ₽. Опыт от 5 лет, 1С, МСФО."


@pytest.fixture
def fake_parse(monkeypatch):
    async def parse(text, employer):
        if "бухгалтер" not in text:
            return None
        return card(title="Главный бухгалтер", company=None, city="Москва", work_format="office",
                    salary_min=150000, salary_currency="RUB")

    monkeypatch.setattr(eh, "parse_vacancy", parse)


async def register(harness, user=HR):
    sent = await harness.say(user, "/start", EMP)
    assert "работодатель или кадровое агентство" in joined(sent)
    await harness.click(user, EmpCb(action="org", arg="employer").pack(), EMP)
    await harness.say(user, "ООО Ромашка", EMP)
    await harness.say(user, "Анна, HR", EMP)
    await harness.say(user, "+7 900 000-00-00", EMP)
    sent = await harness.click(user, EmpCb(action="no_site").pack(), EMP)
    assert "Теперь можно размещать вакансии" in joined(sent)


async def post_vacancy(harness, user=HR) -> int:
    await harness.say(user, eh.BTN_POST, EMP)
    sent = await harness.say(user, VACANCY_TEXT, EMP)
    assert "Главный бухгалтер" in joined(sent)
    async with harness.sessionmaker() as session:
        vacancy = await session.scalar(select(Vacancy).order_by(Vacancy.id.desc()))
        return vacancy.id


async def vacancy(harness, vacancy_id) -> Vacancy:
    async with harness.sessionmaker() as session:
        return await session.get(Vacancy, vacancy_id)


async def admin_login(harness):
    # Админ должен открыть бота работодателей, чтобы получать вакансии на модерацию
    await harness.say(ADMIN, "/admin", EMP)
    await harness.say(ADMIN, PASSWORD, EMP)


async def test_registration_and_draft(harness, fake_parse):
    await register(harness)
    async with harness.sessionmaker() as session:
        e = await session.get(Employer, HR.id)
        assert (e.org_type, e.company, e.contact) == ("employer", "ООО Ромашка", "+7 900 000-00-00")
        assert e.registered_at is not None

    vacancy_id = await post_vacancy(harness)
    v = await vacancy(harness, vacancy_id)
    assert v.status == "draft" and v.company == "ООО Ромашка", "компания из профиля, если в тексте нет"
    assert v.original_text == VACANCY_TEXT

    await harness.click(HR, EmpCb(action="field", id=vacancy_id, arg="salary").pack(), EMP)
    await harness.say(HR, "180 000 - 220 000", EMP)
    v = await vacancy(harness, vacancy_id)
    assert (v.salary_min, v.salary_max) == (180000, 220000)

    sent = await harness.say(HR, "просто привет, это не вакансия совсем, а длинное сообщение", EMP)
    assert "Главный бухгалтер" not in joined(sent)


async def test_not_registered_cannot_post(harness, fake_parse):
    sent = await harness.say(HR, eh.BTN_POST, EMP)
    assert "работодатель или кадровое агентство" in joined(sent)


async def test_moderation_approve_publishes_to_channel(harness, fake_parse):
    await admin_login(harness)
    await register(harness)
    vacancy_id = await post_vacancy(harness)

    employer_bot = harness.bots[EMP]
    employer_bot.sent.clear()
    await harness.click(HR, EmpCb(action="submit", id=vacancy_id).pack(), EMP)
    assert (await vacancy(harness, vacancy_id)).status == "pending"
    to_admins = [m for m in employer_bot.sent if isinstance(m, SendMessage) and m.chat_id == ADMIN.id]
    assert to_admins and "на модерации" in to_admins[0].text

    sent = await harness.say(ADMIN, admin_kb.BTN_MODERATION, EMP)
    assert "Главный бухгалтер" in joined(sent)

    employer_bot.sent.clear()
    await harness.click(ADMIN, Mod(action="approve", id=vacancy_id).pack(), EMP)
    v = await vacancy(harness, vacancy_id)
    assert v.status == "published" and v.channel_message_id and v.expires_at > utcnow() + timedelta(days=29)
    [post] = [m for m in employer_bot.sent if isinstance(m, SendMessage) and m.chat_id == CHANNEL]
    assert post.reply_markup.inline_keyboard[0][0].url.endswith(f"?start=vac_{vacancy_id}")
    assert any(m.chat_id == HR.id and "опубликована" in m.text for m in employer_bot.sent if isinstance(m, SendMessage))

    sent = await harness.click(ADMIN, Mod(action="approve", id=vacancy_id).pack(), EMP)
    assert any(isinstance(m, AnswerCallbackQuery) and "уже обработали" in m.text for m in sent)

    # Опубликованная вакансия появилась в ленте соискателя
    sent = await harness.say(ALICE, sh.BTN_VACANCIES)
    assert "Главный бухгалтер" in joined(sent)


async def test_moderation_reject_with_custom_reason(harness, fake_parse):
    await admin_login(harness)
    await register(harness)
    vacancy_id = await post_vacancy(harness)
    await harness.click(HR, EmpCb(action="submit", id=vacancy_id).pack(), EMP)

    sent = await harness.say(ALICE, sh.BTN_VACANCIES)
    assert "Главный бухгалтер" not in joined(sent), "на модерации — не в ленте"

    await harness.click(ADMIN, Mod(action="reject", id=vacancy_id).pack(), EMP)
    await harness.click(ADMIN, Mod(action="custom", id=vacancy_id).pack(), EMP)
    employer_bot = harness.bots[EMP]
    employer_bot.sent.clear()
    await harness.say(ADMIN, "Уточните график", EMP)
    v = await vacancy(harness, vacancy_id)
    assert v.status == "rejected" and v.reject_reason == "Уточните график"
    assert any(m.chat_id == HR.id and "Уточните график" in m.text for m in employer_bot.sent if isinstance(m, SendMessage))

    # Исправил и отправил снова
    await harness.click(HR, EmpCb(action="submit", id=vacancy_id).pack(), EMP)
    assert (await vacancy(harness, vacancy_id)).status == "pending"


async def test_active_limit(harness, fake_parse):
    await register(harness)
    for _ in range(5):
        vacancy_id = await post_vacancy(harness)
        await harness.click(HR, EmpCb(action="submit", id=vacancy_id).pack(), EMP)
    sent = await harness.say(HR, eh.BTN_POST, EMP)
    assert "это максимум" in joined(sent)


async def publish(harness, vacancy_id):
    async with harness.sessionmaker() as session:
        v = await session.get(Vacancy, vacancy_id)
        repo.publish(v, ADMIN.id, 30)
        v.channel_message_id = 77
        await session.commit()


async def test_seeker_applies_and_employer_gets_candidate(harness, fake_parse, monkeypatch):
    await register(harness)
    vacancy_id = await post_vacancy(harness)
    await publish(harness, vacancy_id)

    sent = await harness.say(ALICE, f"/start vac_{vacancy_id}")
    assert "Главный бухгалтер" in joined(sent), "переход из канала открывает вакансию"

    await harness.say(ALICE, sh.BTN_CV)
    await harness.say(ALICE, None, document=doc("alice_cv.pdf"))
    sent = await harness.click(ALICE, SeekerCb(action="apply", id=vacancy_id).pack())
    text = joined(sent)
    assert "Отправить отклик" in text and "@alice" in text and "alice_cv.pdf" in text

    await harness.click(ALICE, SeekerCb(action="apply_send", id=vacancy_id).pack())
    async with harness.sessionmaker() as session:
        [application] = await session.scalars(select(Application))
        assert application.status == "sent"

    async def fake_fetch(bot, file_id):
        return b"%PDF-1.4 alice"

    monkeypatch.setattr(cv_jobs, "fetch_file", fake_fetch)
    ctx = tick.Context(harness.sessionmaker, config=harness.config)
    ctx._bots = dict(harness.bots)
    harness.bots[EMP].sent.clear()
    assert await tick.run_once(ctx)
    to_hr = [m for m in harness.bots[EMP].sent if getattr(m, "chat_id", None) == HR.id]
    assert any(isinstance(m, SendMessage) and "Новый отклик" in m.text and "@alice" in m.text for m in to_hr)
    assert any(isinstance(m, SendDocument) and m.document.filename == "alice_cv.pdf" for m in to_hr)
    async with harness.sessionmaker() as session:
        assert (await session.get(Application, application.id)).status == "delivered"

    sent = await harness.say(HR, eh.BTN_RESPONSES, EMP)
    assert "Alice" in joined(sent) and "Главный бухгалтер" in joined(sent)


async def test_apply_requires_contacts(harness, fake_parse):
    await register(harness)
    vacancy_id = await post_vacancy(harness)
    await publish(harness, vacancy_id)
    nameless = User(id=777, is_bot=False, first_name="Без ника")
    await harness.say(nameless, "/start")
    sent = await harness.click(nameless, SeekerCb(action="apply", id=vacancy_id).pack())
    assert "укажи хотя бы один контакт" in joined(sent)

    # Только телефон — отклик проходит, работодатель видит номер, мессенджеры и кнопку WhatsApp
    async with harness.sessionmaker() as session:
        seeker = await session.get(Seeker, nameless.id)
        seeker.phone, seeker.phone_apps = "+79991234567", ["whatsapp", "max"]
        seeker.other_contacts = [{"label": "VK", "value": "vk.com/nameless"}]
        await session.commit()
    sent = await harness.click(nameless, SeekerCb(action="apply", id=vacancy_id).pack())
    assert "Телефон: +79991234567 (WhatsApp, MAX)" in joined(sent) and "VK: vk.com/nameless" in joined(sent)
    async with harness.sessionmaker() as session:
        seeker = await session.get(Seeker, nameless.id)
        card = employer_jobs.candidate_card(seeker, await session.get(Vacancy, vacancy_id))
        assert "Телефон: +79991234567 (WhatsApp, MAX)" in card and "VK: vk.com/nameless" in card
        [[button]] = employer_jobs.contact_markup(seeker).inline_keyboard
        assert button.url == "https://wa.me/79991234567"

async def test_close_and_expire(harness, fake_parse):
    await register(harness)
    first = await post_vacancy(harness)
    second = await post_vacancy(harness)
    await publish(harness, first)
    await publish(harness, second)

    harness.bots[EMP].sent.clear()
    await harness.click(HR, EmpCb(action="close", id=first).pack(), EMP)
    assert (await vacancy(harness, first)).status == "closed"
    [edit] = [m for m in harness.bots[EMP].sent if isinstance(m, EditMessageText)]
    assert edit.chat_id == CHANNEL and edit.message_id == 77 and "закрыта" in edit.text

    async with harness.sessionmaker() as session:
        v = await session.get(Vacancy, second)
        v.expires_at = utcnow() - timedelta(minutes=1)
        await session.commit()
        assert await repo.expire(session) == 1
        await session.commit()
    assert (await vacancy(harness, second)).status == "expired"

    sent = await harness.say(ALICE, f"/start vac_{second}")
    assert "уже закрыта" in joined(sent)
