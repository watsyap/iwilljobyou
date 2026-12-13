import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, MessageOriginUser
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import keyboards as kb
from app.admin.moderation import make_moderation_router
from app.admin.sources import make_sources_router
from app.admin.spheres import make_spheres_router
from app.admin.views import USERS_TITLES, send_admin_menu, user_card_text, worker_status
from app.core.config import Config
from app.core.handlers import HomeFn
from app.core.middlewares import AdminCandidate, IsAdmin
from app.core.models import BotKind, UserModel
from app.core.repo import admin_sessions, kv, tasks, users
from app.core.security import verify_password
from app.core.utils import display_name, fmt_dt

log = logging.getLogger(__name__)


class Login(StatesGroup):
    password = State()


class UserSearch(StatesGroup):
    query = State()


class Broadcast(StatesGroup):
    waiting_message = State()
    confirm = State()


def make_admin_router(kind: BotKind, show_home: HomeFn) -> Router:
    """Админка для одного бота. У каждого бота свой экземпляр: роутер нельзя подключить дважды."""
    router = Router(name=f"admin-{kind.value}")

    # Вход и выход: только ID из ADMIN_IDS. Остальным /admin не отвечает — сработает fallback бота
    auth = Router(name=f"admin-auth-{kind.value}")
    auth.message.filter(AdminCandidate())

    # Панель: только после входа по паролю
    panel = Router(name=f"admin-panel-{kind.value}")
    panel.message.filter(IsAdmin())
    panel.callback_query.filter(IsAdmin())

    panel.include_router(make_sources_router(kind))
    panel.include_router(make_spheres_router(kind))
    if kind == BotKind.EMPLOYER:
        panel.include_router(make_moderation_router())
    router.include_routers(auth, panel)

    # --- Вход и выход ---

    @auth.message(Command("admin"))
    async def cmd_admin(
        message: Message, state: FSMContext, session: AsyncSession, config: Config, is_admin: bool
    ) -> None:
        await state.clear()
        if is_admin:
            await send_admin_menu(message, kind)
            return
        if not config.password_hash_for(message.from_user.id):
            await message.answer(
                "Пароль админа не настроен. Задай его в терминале:\n"
                "<code>.venv/bin/python -m app.tools.set_admin_password</code>"
            )
            return
        until = await admin_sessions.locked_until(session, message.from_user.id, kind)
        if until:
            await message.answer(
                f"⏳ Слишком много неверных попыток. Попробуй после {fmt_dt(until, config.tz)}."
            )
            return
        await state.set_state(Login.password)
        await message.answer(
            "🔐 Введи пароль админа. Сообщение с паролем я сразу удалю.",
            reply_markup=kb.cancel_menu(),
        )

    @auth.message(Login.password, F.text == kb.BTN_CANCEL)
    async def login_cancel(message: Message, state: FSMContext) -> None:
        await state.clear()
        await show_home(message, False)

    @auth.message(Login.password, F.text)
    async def login_password(
        message: Message, state: FSMContext, session: AsyncSession, config: Config
    ) -> None:
        try:
            await message.delete()
        except TelegramAPIError:
            log.warning("Не удалось удалить сообщение с паролем от %s", message.from_user.id)

        user_id = message.from_user.id
        if verify_password(message.text, config.password_hash_for(user_id) or ""):
            await admin_sessions.start(session, user_id, kind, config.admin_session_hours)
            await state.clear()
            log.info("Вход в админку %s: %s", kind.value, user_id)
            await message.answer(
                f"✅ Вход выполнен. Сессия действует {config.admin_session_hours} ч, выйти — /exit."
            )
            await send_admin_menu(message, kind)
            return

        left = await admin_sessions.register_failure(
            session, user_id, kind, config.max_login_attempts, config.lockout_minutes
        )
        log.warning("Неверный пароль админки %s от %s, осталось %s", kind.value, user_id, left)
        if left == 0:
            await state.clear()
            await message.answer(
                f"⛔ Неверный пароль. Вход заблокирован на {config.lockout_minutes} мин."
            )
            await show_home(message, False)
        else:
            await message.answer(f"❌ Неверный пароль. Осталось попыток: {left}")

    @auth.message(Login.password)
    async def login_not_text(message: Message) -> None:
        await message.answer("Пришли пароль текстом или нажми «Отмена».")

    @auth.message(Command("exit"))
    @auth.message(F.text == kb.BTN_EXIT)
    async def cmd_exit(message: Message, state: FSMContext, session: AsyncSession) -> None:
        await state.clear()
        await admin_sessions.end(session, message.from_user.id, kind)
        await message.answer("🚪 Ты вышел из админки и видишь бот как обычный пользователь.")
        await show_home(message, False)

    # --- Статистика и админы ---

    @panel.message(F.text == kb.BTN_STATS)
    async def stats(
        message: Message, session: AsyncSession, user_model: UserModel, config: Config
    ) -> None:
        data = await users.stats(session, user_model)
        lines = [
            f"📊 <b>{USERS_TITLES[kind]}</b>\n",
            f"Всего: <b>{data['total']}</b>",
            f"Новых за 24 часа: {data['new_1d']}",
            f"Новых за 7 дней: {data['new_7d']}",
        ]
        if "on_trial" in data:
            lines.append(f"На пробном периоде: {data['on_trial']}")
        lines.append(f"Заблокировано: {data['blocked']}")
        lines.append(f"\nWorker: {worker_status(await kv.worker_last_seen(session), config)}")
        await message.answer("\n".join(lines))

    @panel.message(F.text == kb.BTN_ADMINS)
    async def admins(
        message: Message, session: AsyncSession, user_model: UserModel, config: Config
    ) -> None:
        active = await admin_sessions.active_ids(session, kind)
        lines = ["🛡 <b>Админы</b>\n"]
        for admin_id in sorted(config.admin_ids):
            user = await users.get(session, user_model, admin_id)
            name = display_name(user.full_name, user.username) if user else "ещё не заходил в этот бот"
            mark = "🟢 в админке" if admin_id in active else "⚪️"
            lines.append(f"• {name}, ID <code>{admin_id}</code> {mark}")
        lines.append("\nСписок задаётся в .env (ADMIN_IDS).")
        await message.answer("\n".join(lines))

    # --- Пользователи ---

    @panel.message(F.text == kb.BTN_USERS)
    async def users_menu(
        message: Message, state: FSMContext, session: AsyncSession, user_model: UserModel
    ) -> None:
        await state.set_state(UserSearch.query)
        recent = await users.recent(session, user_model)
        await message.answer(
            "👥 Пришли ID, @ник или перешли сообщение пользователя.",
            reply_markup=kb.cancel_menu(),
        )
        if recent:
            await message.answer("Последние регистрации:", reply_markup=kb.recent_users(recent))

    @panel.message(StateFilter(UserSearch.query, Broadcast.waiting_message, Broadcast.confirm),
                   F.text == kb.BTN_CANCEL)
    async def panel_cancel(message: Message, state: FSMContext) -> None:
        await state.clear()
        await send_admin_menu(message, kind)

    @panel.message(UserSearch.query)
    async def users_search(
        message: Message, session: AsyncSession, user_model: UserModel, config: Config
    ) -> None:
        user = None
        if isinstance(message.forward_origin, MessageOriginUser):
            user = await users.get(session, user_model, message.forward_origin.sender_user.id)
        elif message.text:
            user = await users.find(session, user_model, message.text)
        if user is None:
            await message.answer("Не нашёл такого пользователя в этом боте. Попробуй ещё раз.")
            return
        await message.answer(
            user_card_text(user, config),
            reply_markup=kb.user_card(user, user.tg_id in config.admin_ids),
        )

    @panel.callback_query(kb.UserAction.filter())
    async def user_action(
        callback: CallbackQuery,
        callback_data: kb.UserAction,
        session: AsyncSession,
        user_model: UserModel,
        config: Config,
    ) -> None:
        tg_id = callback_data.tg_id
        action = callback_data.action
        if tg_id in config.admin_ids and action != "open":
            await callback.answer("С админом так нельзя: сначала убери его из ADMIN_IDS.", show_alert=True)
            return

        if action == "delete":
            await callback.message.edit_reply_markup(reply_markup=kb.delete_confirm(tg_id))
            await callback.answer("Точно удалить личные данные?")
            return

        notice = None
        if action == "block":
            await users.set_blocked(session, user_model, tg_id, callback.from_user.id)
            notice = "Заблокирован"
        elif action == "unblock":
            await users.set_blocked(session, user_model, tg_id, None)
            notice = "Разблокирован"
        elif action == "delete_yes":
            await users.wipe(session, user_model, tg_id)
            notice = "Данные удалены"
        if notice:
            log.info("Админ %s: %s %s в %s", callback.from_user.id, action, tg_id, kind.value)

        user = await users.get(session, user_model, tg_id)
        if user is None:
            await callback.answer("Пользователь не найден", show_alert=True)
            return
        text = user_card_text(user, config)
        markup = kb.user_card(user, tg_id in config.admin_ids)
        if action == "open" and callback.message.text and callback.message.text.startswith("Последние"):
            await callback.message.answer(text, reply_markup=markup)
        else:
            await callback.message.edit_text(text, reply_markup=markup)
        await callback.answer(notice)

    # --- Рассылка ---

    @panel.message(F.text == kb.BTN_BROADCAST)
    async def broadcast_start(message: Message, state: FSMContext) -> None:
        await state.set_state(Broadcast.waiting_message)
        await message.answer(
            "📣 Пришли сообщение для рассылки: текст, фото или видео. "
            "Перед отправкой я покажу, как оно будет выглядеть.",
            reply_markup=kb.cancel_menu(),
        )

    @panel.message(Broadcast.waiting_message)
    async def broadcast_preview(message: Message, state: FSMContext) -> None:
        await state.update_data(chat_id=message.chat.id, message_id=message.message_id)
        await state.set_state(Broadcast.confirm)
        await message.answer("Вот так увидят пользователи:")
        await message.copy_to(message.chat.id)
        await message.answer("Отправить всем?", reply_markup=kb.broadcast_confirm())

    @panel.callback_query(Broadcast.confirm, F.data == kb.CB_BROADCAST_CANCEL)
    async def broadcast_cancel(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        await callback.message.edit_text("Рассылка отменена.")
        await send_admin_menu(callback.message, kind)
        await callback.answer()

    @panel.callback_query(Broadcast.confirm, F.data == kb.CB_BROADCAST_SEND)
    async def broadcast_send(
        callback: CallbackQuery, state: FSMContext, session: AsyncSession, config: Config
    ) -> None:
        data = await state.get_data()
        await state.clear()
        # Отправка идёт фоновой задачей порциями: на Vercel обработчик сообщения живёт недолго
        await tasks.enqueue(
            session,
            tasks.BROADCAST,
            {
                "bot_kind": kind.value,
                "chat_id": data["chat_id"],
                "message_id": data["message_id"],
                "admin_id": callback.from_user.id,
            },
        )
        log.info("Админ %s запустил рассылку в %s", callback.from_user.id, kind.value)
        wait = f"в течение ~{config.tick_interval_minutes} мин" if config.tick_interval_minutes else "через несколько секунд"
        await callback.message.edit_text(f"⏳ Рассылка поставлена в очередь, начнётся {wait}. Итог пришлю сюда.")
        await send_admin_menu(callback.message, kind)
        await callback.answer()

    return router
