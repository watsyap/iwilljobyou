from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup

from app.admin.views import send_admin_menu
from app.core.config import Config
from app.core.handlers import cmd_myid
from app.core.models import BotKind, Seeker, utcnow
from app.core.utils import display_name, fmt_date, fmt_dt

BTN_PROFILE = "👤 Мой профиль"
BTN_VACANCIES = "💼 Вакансии"
BTN_ABOUT = "ℹ️ О боте"


def user_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_PROFILE), KeyboardButton(text=BTN_VACANCIES)],
            [KeyboardButton(text=BTN_ABOUT)],
        ],
        resize_keyboard=True,
    )


async def show_home(message: Message, is_admin: bool) -> None:
    if is_admin:
        await send_admin_menu(message, BotKind.SEEKER)
        return
    await message.answer(
        f"Привет, {escape(message.from_user.first_name)}! 👋\n\n"
        "Здесь будут предложения по работе. "
        "Скоро появится анкета: заполнишь её, и мы будем присылать подходящие вакансии.",
        reply_markup=user_menu(),
    )


async def cmd_start(message: Message, is_admin: bool) -> None:
    await show_home(message, is_admin)


async def profile(message: Message, db_user: Seeker, config: Config) -> None:
    if db_user.trial_until > utcnow():
        trial = f"активен до {fmt_dt(db_user.trial_until, config.tz)}"
    else:
        trial = "закончился"
    await message.answer(
        "👤 <b>Мой профиль</b>\n\n"
        f"Имя: {display_name(db_user.full_name, db_user.username)}\n"
        f"С нами с: {fmt_date(db_user.created_at, config.tz)}\n"
        f"Пробный период ({config.trial_days} дн.): {trial}\n\n"
        "Анкета соискателя появится скоро."
    )


async def vacancies(message: Message) -> None:
    await message.answer(
        "💼 Пока вакансий нет.\n"
        "Как только появится анкета, мы будем присылать предложения, которые тебе подходят."
    )


async def about(message: Message) -> None:
    await message.answer(
        "ℹ️ <b>iwilljobyou</b> — бот с предложениями по работе.\n"
        "Регистрируешься, заполняешь анкету и получаешь подходящие вакансии."
    )


async def fallback(message: Message, is_admin: bool) -> None:
    await show_home(message, is_admin)


def make_router() -> Router:
    router = Router(name="seeker")
    router.message(CommandStart())(cmd_start)
    router.message(Command("myid"))(cmd_myid)
    router.message(F.text == BTN_PROFILE)(profile)
    router.message(F.text == BTN_VACANCIES)(vacancies)
    router.message(F.text == BTN_ABOUT)(about)
    # Последним: ловит любое сообщение
    router.message()(fallback)
    return router
