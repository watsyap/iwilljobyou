"""Админка: сферы, которые добавили соискатели. Скрытую сферу нельзя выбрать, у соискателей она снимается."""

from html import escape
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import keyboards as kb
from app.core.config import Config
from app.core.middlewares import IsAdmin
from app.core.models import BotKind, Seeker, Sphere
from app.core.utils import fmt_date

LIMIT = 30


class SphereCb(CallbackData, prefix="admsph"):
    action: str  # hide
    id: int


async def custom_spheres(session: AsyncSession) -> list[tuple[Sphere, int]]:
    """Свои видимые сферы, свежие первыми, с числом выбравших их соискателей."""
    rows = list(
        await session.scalars(
            select(Sphere).where(Sphere.builtin.is_(False), Sphere.hidden.is_(False)).order_by(Sphere.created_at.desc())
        )
    )
    counts: dict[int, int] = {}
    for ids in await session.scalars(select(Seeker.spheres).where(Seeker.spheres.is_not(None))):
        for i in ids or []:
            counts[i] = counts.get(i, 0) + 1
    return [(s, counts.get(s.id, 0)) for s in rows[:LIMIT]]


async def hide(session: AsyncSession, sphere_id: int) -> Sphere | None:
    sphere = await session.get(Sphere, sphere_id)
    if sphere is None or sphere.builtin:
        return None
    sphere.hidden = True
    for seeker in await session.scalars(select(Seeker).where(Seeker.spheres.is_not(None))):
        if sphere_id in (seeker.spheres or []):
            seeker.spheres = [i for i in seeker.spheres if i != sphere_id]
            seeker.positions = [p for p in seeker.positions or [] if p.get("sphere_id") != sphere_id]
    return sphere


def _text_and_markup(items: list[tuple[Sphere, int]], config_tz: ZoneInfo) -> tuple[str, InlineKeyboardMarkup | None]:
    if not items:
        return "🧭 <b>Сферы</b>\n\nСоискатели пока не добавляли своих сфер.", None
    lines = ["🧭 <b>Сферы, добавленные соискателями</b>\n"]
    rows = []
    for sphere, count in items:
        author = f"<code>{sphere.created_by}</code>" if sphere.created_by else "—"
        lines.append(
            f"• <b>{escape(sphere.title)}</b> — выбрали {count}, автор {author}, {fmt_date(sphere.created_at, config_tz)}\n"
            f"  {escape(', '.join(p['title'] for p in (sphere.positions or [])[:6]))}"
        )
        rows.append([InlineKeyboardButton(
            text=f"🙈 Скрыть «{sphere.title[:40]}»", callback_data=SphereCb(action="hide", id=sphere.id).pack()
        )])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def make_spheres_router(kind: BotKind) -> Router:
    router = Router(name=f"admin-spheres-{kind.value}")
    router.message.filter(IsAdmin())
    router.callback_query.filter(IsAdmin())

    @router.message(F.text == kb.BTN_SPHERES)
    async def spheres_menu(message: Message, session: AsyncSession, config: Config) -> None:
        text, markup = _text_and_markup(await custom_spheres(session), config.tz)
        await message.answer(text, reply_markup=markup)

    @router.callback_query(SphereCb.filter(F.action == "hide"))
    async def hide_sphere(
        callback: CallbackQuery, callback_data: SphereCb, session: AsyncSession, config: Config
    ) -> None:
        sphere = await hide(session, callback_data.id)
        if sphere is None:
            await callback.answer("Эту сферу скрыть нельзя", show_alert=True)
            return
        text, markup = _text_and_markup(await custom_spheres(session), config.tz)
        await callback.message.edit_text(text, reply_markup=markup)
        await callback.answer(f"Сфера «{sphere.title}» скрыта")

    return router
