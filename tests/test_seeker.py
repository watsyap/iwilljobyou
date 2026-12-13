import pytest
from aiogram.methods import AnswerCallbackQuery, SendDocument
from aiogram.types import Contact, Document
from sqlalchemy import select

from app.admin import keyboards as admin_kb
from app.core.models import Application, CVFile, RawPost, Seeker, Source, Vacancy, utcnow
from app.seeker import contacts
from app.seeker import handlers as h
from app.seeker.handlers import SeekerCb
from app.pipeline import geo
from tests.conftest import ADMIN, ALICE, joined
from tests.test_admin import login
from tests.test_pipeline import card


def doc(name: str, uid: str = "u1", size: int = 1000) -> Document:
    return Document(file_id=f"file-{uid}", file_unique_id=uid, file_name=name, file_size=size)


async def cv_rows(harness, user_id: int) -> list[CVFile]:
    async with harness.sessionmaker() as session:
        return list(await session.scalars(select(CVFile).where(CVFile.seeker_id == user_id).order_by(CVFile.id)))


async def test_upload_and_replace_cv(harness):
    sent = await harness.say(ALICE, h.BTN_CV)
    assert "Пришли резюме файлом" in joined(sent)

    sent = await harness.say(ALICE, None, document=doc("resume.pdf", "u1"))
    assert "CV сохранено" in joined(sent)

    sent = await harness.say(ALICE, h.BTN_CV)
    [document] = [m for m in sent if isinstance(m, SendDocument)]
    assert document.document == "file-u1" and "resume.pdf" in document.caption

    await harness.click(ALICE, SeekerCb(action="cv_new").pack())
    await harness.say(ALICE, None, document=doc("resume_v2.docx", "u2"))
    rows = await cv_rows(harness, ALICE.id)
    assert [(r.file_name, r.is_current) for r in rows] == [("resume.pdf", False), ("resume_v2.docx", True)]


async def test_cv_rejects_wrong_files(harness):
    await harness.say(ALICE, h.BTN_CV)
    sent = await harness.say(ALICE, None, document=doc("photo.jpg"))
    assert "PDF или DOCX" in joined(sent)
    sent = await harness.say(ALICE, None, document=doc("huge.pdf", size=25 * 1024 * 1024))
    assert "больше 20 МБ" in joined(sent)
    assert await cv_rows(harness, ALICE.id) == []


async def test_document_without_button_asks_first(harness):
    await harness.say(ALICE, "/start")
    sent = await harness.say(ALICE, None, document=doc("cv.pdf"))
    assert "Сохранить этот файл как твоё CV" in joined(sent)
    assert await cv_rows(harness, ALICE.id) == []
    await harness.click(ALICE, SeekerCb(action="cv_confirm").pack())
    assert len(await cv_rows(harness, ALICE.id)) == 1


async def test_contacts(harness):
    sent = await harness.say(ALICE, h.BTN_CONTACTS)
    assert "Email: не указан" in joined(sent)

    await harness.click(ALICE, SeekerCb(action="email").pack())
    sent = await harness.say(ALICE, "not-an-email")
    assert "не похоже на email" in joined(sent)
    await harness.say(ALICE, "alice@example.com")

    await harness.click(ALICE, SeekerCb(action="telegram").pack())
    sent = await harness.say(ALICE, "https://t.me/alice_work")
    assert "Telegram: @alice_work" in joined(sent)

    await harness.click(ALICE, SeekerCb(action="telegram").pack())
    await harness.click(ALICE, SeekerCb(action="tg_mine").pack())
    async with harness.sessionmaker() as session:
        alice = await session.get(Seeker, ALICE.id)
        assert alice.email == "alice@example.com" and alice.contact_telegram == "@alice"



@pytest.mark.parametrize(
    "text, phone",
    [
        ("8 999 123-45-67", "+79991234567"),
        ("+7 (999) 123-45-67", "+79991234567"),
        ("+995 555 12 34 56", "+995555123456"),
        ("79991234567", "+79991234567"),
        ("12345", None),
        ("позвони мне", None),
    ],
)
def test_normalize_phone(text, phone):
    assert contacts.normalize_phone(text) == phone


async def test_phone_messengers_and_other_contacts(harness):
    await harness.click(ALICE, SeekerCb(action="phone").pack())
    sent = await harness.say(ALICE, "не номер")
    assert "не похоже на номер" in joined(sent)
    sent = await harness.say(ALICE, "8 999 123-45-67")
    assert "+79991234567 сохранён" in joined(sent) and "мессенджерах" in joined(sent)
    await harness.click(ALICE, SeekerCb(action="phone_app", id=0).pack())  # WhatsApp
    await harness.click(ALICE, SeekerCb(action="phone_app", id=1).pack())  # MAX
    await harness.click(ALICE, SeekerCb(action="phone_app", id=0).pack())  # WhatsApp снят
    await harness.click(ALICE, SeekerCb(action="phone_done").pack())

    # Поделиться можно только своим номером
    await harness.click(ALICE, SeekerCb(action="phone").pack())
    sent = await harness.say(ALICE, None, contact=Contact(phone_number="+79990000000", first_name="Bob", user_id=1))
    assert "только своим номером" in joined(sent)
    await harness.say(ALICE, None, contact=Contact(phone_number="995555123456", first_name="Alice", user_id=ALICE.id))

    for line in ("VK vk.com/alice", "Instagram: @alice", "Signal — +7 999 000-00-00"):
        await harness.click(ALICE, SeekerCb(action="other").pack())
        await harness.say(ALICE, line)
    sent = await harness.click(ALICE, SeekerCb(action="other").pack())
    assert any(getattr(m, "show_alert", False) for m in sent), "больше трёх нельзя"

    async with harness.sessionmaker() as session:
        alice = await session.get(Seeker, ALICE.id)
        assert alice.phone == "+995555123456" and alice.phone_apps == ["max"]
        assert [c["label"] for c in alice.other_contacts] == ["VK", "Instagram", "Signal"]
        assert alice.other_contacts[2]["value"] == "+7 999 000-00-00"

    await harness.click(ALICE, SeekerCb(action="other_del", id=1).pack())
    await harness.click(ALICE, SeekerCb(action="phone_del").pack())
    sent = await harness.say(ALICE, h.BTN_CONTACTS)
    assert "VK: vk.com/alice" in joined(sent) and "Instagram" not in joined(sent)
    assert "Телефон: не указан" in joined(sent)
    async with harness.sessionmaker() as session:
        alice = await session.get(Seeker, ALICE.id)
        assert alice.phone is None and alice.phone_apps == []

async def test_cancel_returns_to_menu(harness):
    await harness.click(ALICE, SeekerCb(action="email").pack())
    await harness.say(ALICE, h.BTN_CANCEL)
    sent = await harness.say(ALICE, "random text")
    assert "не похоже на email" not in joined(sent)


async def add_vacancies(harness) -> list[int]:
    async with harness.sessionmaker() as session:
        source = Source(kind="rss", title="t", params={}, enabled=True, publish_to_channel=False,
                        interval_minutes=60, last_new=0)
        session.add(source)
        await session.flush()
        ids = []
        for i, (title, dup_of) in enumerate([("Бухгалтер", None), ("Курьер", None), ("Бухгалтер копия", "first")]):
            post = RawPost(source_id=source.id, external_id=str(i), text=title, payload={}, status="vacancy")
            session.add(post)
            await session.flush()
            v = Vacancy(raw_post_id=post.id, idx=0, source_id=source.id, posted_at=utcnow(),
                        url=f"https://example.com/{i}",
                        **geo.card_fields(card(title=title, emails=["hr@example.com"])))
            if dup_of:
                v.duplicate_of = ids[0]
            session.add(v)
            await session.flush()
            ids.append(v.id)
        await session.commit()
        return ids


async def test_feed_apply_and_history(harness):
    first, second, duplicate = await add_vacancies(harness)

    sent = await harness.say(ALICE, h.BTN_VACANCIES)
    text = joined(sent)
    assert "Бухгалтер" in text and "Курьер" in text and "копия" not in text, "дубли в ленту не попадают"

    sent = await harness.click(ALICE, SeekerCb(action="apply", id=first).pack())
    assert "hr@example.com" in joined(sent), "для внешней вакансии показываем, куда писать"
    assert "Загрузи резюме" in joined(sent)

    sent = await harness.click(ALICE, SeekerCb(action="apply", id=first).pack())
    [answer] = [m for m in sent if isinstance(m, AnswerCallbackQuery)]
    assert "уже откликался" in answer.text

    sent = await harness.say(ALICE, h.BTN_VACANCIES)
    assert "Бухгалтер" not in joined(sent), "вакансии с откликом из ленты пропадают"

    sent = await harness.say(ALICE, h.BTN_APPLICATIONS)
    assert "Мои отклики</b> (1)" in joined(sent) and "Бухгалтер" in joined(sent)


async def test_wipe_removes_cv_and_applications(harness):
    [first, *_] = await add_vacancies(harness)
    await harness.say(ALICE, h.BTN_CV)
    await harness.say(ALICE, None, document=doc("cv.pdf"))
    await harness.click(ALICE, SeekerCb(action="apply", id=first).pack())

    await login(harness)
    await harness.click(ADMIN, admin_kb.UserAction(action="delete_yes", tg_id=ALICE.id).pack())
    async with harness.sessionmaker() as session:
        assert list(await session.scalars(select(CVFile))) == []
        assert list(await session.scalars(select(Application))) == []
