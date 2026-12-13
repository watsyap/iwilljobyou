from aiogram.methods import DeleteMessage

from app.admin import keyboards as kb
from app.core.models import BotKind, Seeker
from app.core.security import hash_password, verify_password
from tests.conftest import ADMIN, ADMIN2, ALICE, BOB, PASSWORD, PASSWORD2, joined, reply_buttons


def test_password_hash_roundtrip():
    stored = hash_password("s3cret-value")
    assert verify_password("s3cret-value", stored)
    assert not verify_password("wrong", stored)
    assert not verify_password("s3cret-value", "garbage")


async def login(h, user=ADMIN, kind=BotKind.SEEKER):
    await h.say(user, "/admin", kind)
    return await h.say(user, PASSWORD, kind)


async def test_everyone_starts_as_user(harness):
    sent = await harness.say(ADMIN, "/start")
    assert kb.BTN_STATS not in reply_buttons(sent)
    assert "👤 Мой профиль" in reply_buttons(sent)


async def test_admin_command_is_invisible_to_regular_users(harness):
    sent = await harness.say(ALICE, "/admin")
    assert "пароль" not in joined(sent).lower()
    assert "👤 Мой профиль" in reply_buttons(sent)


async def test_login_with_correct_password(harness):
    sent = await harness.say(ADMIN, "/admin")
    assert "Введи пароль" in joined(sent)

    sent = await harness.say(ADMIN, PASSWORD)
    assert any(isinstance(m, DeleteMessage) for m in sent), "сообщение с паролем должно удаляться"
    assert "Вход выполнен" in joined(sent)
    assert kb.BTN_STATS in reply_buttons(sent)

    sent = await harness.say(ADMIN, kb.BTN_STATS)
    assert "Всего: <b>1</b>" in joined(sent)


async def test_wrong_password_and_lockout(harness):
    await harness.say(ADMIN, "/admin")
    sent = await harness.say(ADMIN, "nope")
    assert "Осталось попыток: 4" in joined(sent)
    for _ in range(3):
        await harness.say(ADMIN, "nope")
    sent = await harness.say(ADMIN, "nope")
    assert "заблокирован на 15 мин" in joined(sent)

    sent = await harness.say(ADMIN, "/admin")
    assert "Слишком много неверных попыток" in joined(sent)
    # Правильный пароль во время блокировки не принимается: бот его даже не спрашивает
    sent = await harness.say(ADMIN, PASSWORD)
    assert kb.BTN_STATS not in reply_buttons(sent)


async def test_panel_requires_login(harness):
    sent = await harness.say(ADMIN, kb.BTN_STATS)
    assert "Всего" not in joined(sent)


async def test_exit_returns_to_user_view(harness):
    await login(harness)
    sent = await harness.say(ADMIN, "/exit")
    assert "👤 Мой профиль" in reply_buttons(sent)
    sent = await harness.say(ADMIN, kb.BTN_STATS)
    assert "Всего" not in joined(sent)


async def test_sessions_are_per_bot(harness):
    await login(harness, kind=BotKind.SEEKER)
    sent = await harness.say(ADMIN, kb.BTN_STATS, BotKind.EMPLOYER)
    assert "Всего" not in joined(sent)
    sent = await login(harness, kind=BotKind.EMPLOYER)
    assert "бот работодателей" in joined(sent)


async def test_block_and_unblock_user(harness):
    await harness.say(ALICE, "/start")
    await login(harness)

    await harness.click(ADMIN, kb.UserAction(action="block", tg_id=ALICE.id).pack())
    sent = await harness.say(ALICE, "/start")
    assert "Доступ ограничен" in joined(sent)

    await harness.click(ADMIN, kb.UserAction(action="unblock", tg_id=ALICE.id).pack())
    sent = await harness.say(ALICE, "/start")
    assert "Доступ ограничен" not in joined(sent)


async def test_regular_user_cannot_press_admin_buttons(harness):
    await harness.say(BOB, "/start")
    await harness.say(ALICE, "/start")
    await harness.click(BOB, kb.UserAction(action="block", tg_id=ALICE.id).pack())
    async with harness.sessionmaker() as session:
        assert (await session.get(Seeker, ALICE.id)).blocked_at is None


async def test_admin_cannot_be_blocked(harness):
    await login(harness)
    sent = await harness.click(ADMIN, kb.UserAction(action="block", tg_id=ADMIN.id).pack())
    assert "С админом так нельзя" in joined(sent)


async def test_delete_wipes_data_but_keeps_trial(harness):
    await harness.say(ALICE, "/start")
    async with harness.sessionmaker() as session:
        alice = await session.get(Seeker, ALICE.id)
        trial = alice.trial_until
        alice.phone, alice.phone_apps = "+79991234567", ["whatsapp"]
        alice.other_contacts = [{"label": "VK", "value": "vk.com/alice"}]
        await session.commit()

    await login(harness)
    await harness.click(ADMIN, kb.UserAction(action="delete_yes", tg_id=ALICE.id).pack())
    async with harness.sessionmaker() as session:
        alice = await session.get(Seeker, ALICE.id)
        assert alice.full_name is None and alice.username is None and alice.deleted_at
        assert alice.phone is None and alice.phone_apps == [] and alice.other_contacts == []

    await harness.say(ALICE, "/start")
    async with harness.sessionmaker() as session:
        alice = await session.get(Seeker, ALICE.id)
        assert alice.deleted_at is None
        assert alice.trial_until == trial


async def test_user_search_by_username(harness):
    await harness.say(ALICE, "/start")
    await login(harness)
    await harness.say(ADMIN, kb.BTN_USERS)
    sent = await harness.say(ADMIN, "@Alice")
    assert f"<code>{ALICE.id}</code>" in joined(sent)
    sent = await harness.say(ADMIN, "@nobody")
    assert "Не нашёл" in joined(sent)


async def test_personal_passwords(harness):
    await harness.say(ADMIN2, "/admin")
    sent = await harness.say(ADMIN2, PASSWORD)
    assert "Неверный пароль" in joined(sent), "общий пароль не подходит, если есть личный"
    sent = await harness.say(ADMIN2, PASSWORD2)
    assert "Вход выполнен" in joined(sent)

    await harness.say(ADMIN, "/admin")
    sent = await harness.say(ADMIN, PASSWORD2)
    assert "Неверный пароль" in joined(sent), "чужой личный пароль не подходит"
