from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup

from app.admin.views import send_admin_menu
from app.core.handlers import cmd_myid
from app.core.models import BotKind

BTN_POST = "📝 Разместить вакансию"
BTN_ABOUT = "ℹ️ О сервисе"


def user_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_POST)], [KeyboardButton(text=BTN_ABOUT)]],
        resize_keyboard=True,
    )


async def show_home(message: Message, is_admin: bool) -> None:
    if is_admin:
        await send_admin_menu(message, BotKind.EMPLOYER)
        return
    await message.answer(
        f"Здравствуйте, {escape(message.from_user.first_name)}! 👋\n\n"
        "Это бот iwilljobyou для агентств и работодателей. "
        "Здесь можно будет размещать вакансии и получать подходящих кандидатов.",
        reply_markup=user_menu(),
    )


async def cmd_start(message: Message, is_admin: bool) -> None:
    await show_home(message, is_admin)


async def post_vacancy(message: Message) -> None:
    await message.answer("📝 Кабинет работодателя скоро откроется. Мы сообщим, когда можно будет публиковать вакансии.")


async def about(message: Message) -> None:
    await message.answer(
        "ℹ️ <b>iwilljobyou</b>: вакансии публикуются в нашем канале и рассылаются "
        "соискателям, которым они подходят. Отклики приходят сюда."
    )


async def fallback(message: Message, is_admin: bool) -> None:
    await show_home(message, is_admin)


def make_router() -> Router:
    router = Router(name="employer")
    router.message(CommandStart())(cmd_start)
    router.message(Command("myid"))(cmd_myid)
    router.message(F.text == BTN_POST)(post_vacancy)
    router.message(F.text == BTN_ABOUT)(about)
    # Последним: ловит любое сообщение
    router.message()(fallback)
    return router
