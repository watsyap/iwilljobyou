"""Сферы и должности: встроенные из config/spheres.json, свои — от соискателей (проверка Claude).

Вакансия подходит, если для какой-то выбранной сферы:
- у человека выбраны должности этой сферы — в названии вакансии есть термин одной из них;
- должностей этой сферы не выбрано — термин любой её должности или сфера вакансии работодателя;
- сфера «Суда и лайнеры» (ships) — вакансия на судне (с должностями — на судне и с термином).
Свои должности вне выбранных сфер тоже дают совпадение. Ничего не выбрано — подходит всё.
"""

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import anthropic
import pydantic
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import moderation
from app.core.models import Seeker, Sphere, Vacancy, utcnow
from app.sources.relevance import compile_terms, normalize

log = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "spheres.json"
SHIPS = "ships"
MAX_CUSTOM_SHOWN = 10
MAX_POSITIONS_SHOWN = 30
AI_CHECKS_PER_DAY = 20
TITLE_MAX = 60
# Старые категории фильтра → встроенные сферы
LEGACY_CATEGORIES = {"hospitality": "service", "logistics": "logistics"}
MSK = timezone(timedelta(hours=3))


@lru_cache
def builtin_config() -> list[dict]:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))["spheres"]


def norm(text: str | None) -> str:
    return re.sub(r"\s+", " ", normalize(text)).strip(" .,!?")


# Окончания названий профессий: пекарь, упаковщик, кондитер, бармен, официант, техник…
_ROLE_RU = re.compile(
    r"(?:ер|ёр|ист|щик|чик|тор|арь|ар|ец|ник|вод|лог|ант|ент|ор|ница|щица|чица|истка|мен|ик|ша|ная|ый|ой)$"
)
# Английские процессы и отрасли, а не люди: packaging, production
_NOT_ROLE_EN = re.compile(r"(?:ing|ion|ry|ment|ness)$")


def _is_role_term(term: str) -> bool:
    words = re.findall(r"[a-zа-я]+", term)
    if not words:
        return False
    if term.isascii():
        return not _NOT_ROLE_EN.search(words[-1])
    return any(_ROLE_RU.search(w) for w in words if not w.isascii())


def clean_terms(terms: list[str], title: str) -> list[str]:
    """Термины от Claude: название должности всегда, остальное — только похожее на название профессии,
    иначе «тесто», «упаковка», «хлеб» подтягивали бы чужие вакансии."""
    result = []
    for i, term in enumerate([title, *terms]):
        term = norm(term)
        if not 2 <= len(term) <= 40 or term in result or moderation.has_profanity(term):
            continue
        if i == 0 or _is_role_term(term):
            # «пекарь» → «пекар»: кириллица ищется по началу слова и найдёт «пекаря», «пекари»
            term = re.sub(r"(?<=[а-я]{3})ь$", "", term)
            if term not in result:
                result.append(term)
    return result[:15]


# --- Справочник ---


async def sync_builtin(session: AsyncSession) -> int:
    """Создаёт и обновляет встроенные сферы из конфига; свои не трогает. Возвращает число изменённых."""
    existing = {s.key: s for s in await session.scalars(select(Sphere).where(Sphere.key.is_not(None)))}
    changed = 0
    for item in builtin_config():
        sphere = existing.get(item["key"])
        if sphere is None:
            sphere = Sphere(key=item["key"], builtin=True, created_at=utcnow())
            session.add(sphere)
        # Должности, которые добавили соискатели, сохраняем после должностей из конфига
        titles = {norm(p["title"]) for p in item["positions"]}
        extra = [p for p in sphere.positions or [] if norm(p["title"]) not in titles]
        positions = item["positions"] + extra
        if (sphere.title, sphere.positions, sphere.builtin) != (item["title"], positions, True):
            sphere.title, sphere.positions, sphere.builtin, sphere.hidden = item["title"], positions, True, False
            changed += 1
    await session.flush()
    return changed


async def migrate_categories(session: AsyncSession) -> int:
    """Переносит старые Seeker.categories в сферы (один раз: после переноса categories очищается)."""
    keys = {s.key: s.id for s in await session.scalars(select(Sphere).where(Sphere.key.is_not(None)))}
    moved = 0
    for seeker in await session.scalars(select(Seeker)):
        if not seeker.categories:
            continue
        ids = [keys[LEGACY_CATEGORIES[c]] for c in seeker.categories if c in LEGACY_CATEGORIES]
        seeker.spheres = list(dict.fromkeys([*(seeker.spheres or []), *ids]))
        seeker.categories = []
        moved += 1
    return moved


async def ensure(session: AsyncSession) -> None:
    """Встроенные сферы на месте (новая база, тесты) — иначе создаём из конфига."""
    if await session.scalar(select(Sphere.id).where(Sphere.builtin.is_(True)).limit(1)) is None:
        await sync_builtin(session)


async def visible(session: AsyncSession) -> list[Sphere]:
    """Для выбора: встроенные по порядку конфига, затем свежие свои."""
    await ensure(session)
    order = {item["key"]: i for i, item in enumerate(builtin_config())}
    rows = list(await session.scalars(select(Sphere).where(Sphere.hidden.is_(False))))
    builtin = sorted((s for s in rows if s.builtin), key=lambda s: order.get(s.key, 99))
    custom = sorted((s for s in rows if not s.builtin), key=lambda s: s.created_at, reverse=True)
    return builtin + custom[:MAX_CUSTOM_SHOWN]


async def by_ids(session: AsyncSession, ids: list[int] | None) -> list[Sphere]:
    if not ids:
        return []
    rows = await session.scalars(select(Sphere).where(Sphere.id.in_(ids), Sphere.hidden.is_(False)))
    order = {i: n for n, i in enumerate(ids)}
    return sorted(rows, key=lambda s: order.get(s.id, 0))


async def title_of(session: AsyncSession, sphere_id: int | None) -> str | None:
    sphere = await session.get(Sphere, sphere_id) if sphere_id else None
    return sphere.title if sphere else None


async def find_sphere(session: AsyncSession, text: str) -> Sphere | None:
    """Существующая сфера по названию: точное совпадение или начало («кухня» → «Кухня и питание»)."""
    wanted = norm(text)
    if len(wanted) < 3:
        return None
    rows = list(await session.scalars(select(Sphere).where(Sphere.hidden.is_(False))))
    for sphere in rows:
        if norm(sphere.title) == wanted:
            return sphere
    for sphere in rows:
        if len(wanted) >= 4 and norm(sphere.title).startswith(wanted):
            return sphere
    return None


async def find_position(session: AsyncSession, text: str) -> tuple[Sphere, dict] | None:
    wanted = norm(text)
    for sphere in await session.scalars(select(Sphere).where(Sphere.hidden.is_(False))):
        for position in sphere.positions or []:
            if norm(position["title"]) == wanted:
                return sphere, position
    return None


# --- Совпадение вакансий ---


@dataclass
class Rule:
    pattern: re.Pattern | None
    ship: bool = False
    sphere_id: int | None = None

    def ok(self, v: Vacancy) -> bool:
        if self.sphere_id is not None and v.sphere_id == self.sphere_id:
            return True
        if self.ship and not v.on_ship:
            return False
        if self.pattern is None:
            return self.ship
        return bool(self.pattern.search(normalize(v.title)))


class Matcher:
    def __init__(self, rules: list[Rule]):
        self.rules = rules

    def ok(self, v: Vacancy) -> bool:
        return not self.rules or any(rule.ok(v) for rule in self.rules)


def build_matcher(seeker: Seeker, spheres: list[Sphere]) -> Matcher:
    positions = list(seeker.positions or [])
    rules: list[Rule] = []
    used: set[int] = set()
    for sphere in spheres:
        own = [p for p in positions if p.get("sphere_id") == sphere.id]
        used.update(id(p) for p in own)
        ship = sphere.key == SHIPS
        if own:
            terms = [t for p in own for t in (p.get("terms") or [p["title"]])]
            rules.append(Rule(compile_terms(terms), ship=ship))
        else:
            # Суда: любая вакансия на судне, термины не нужны
            rules.append(Rule(None if ship else sphere_pattern(sphere), ship=ship, sphere_id=sphere.id))
    for p in positions:
        if id(p) not in used:
            rules.append(Rule(compile_terms(p.get("terms") or [p["title"]]), ship=bool(p.get("ship"))))
    return Matcher([r for r in rules if r.pattern is not None or r.ship or r.sphere_id is not None])


def sphere_pattern(sphere: Sphere) -> re.Pattern | None:
    return compile_terms([t for p in sphere.positions or [] for t in p.get("terms") or []])


def guess_sphere_id(vacancy: Vacancy, spheres: list[tuple[Sphere, re.Pattern | None]]) -> int | None:
    """Сфера вакансии из источника — для тегов и статистики: судно → ships, иначе первая по терминам."""
    for sphere, pattern in spheres:
        if sphere.key == SHIPS:
            if vacancy.on_ship:
                return sphere.id
        elif pattern and pattern.search(normalize(vacancy.title)):
            return sphere.id
    return None


async def builtin_patterns(session: AsyncSession) -> list[tuple[Sphere, re.Pattern | None]]:
    await ensure(session)
    order = {item["key"]: i for i, item in enumerate(builtin_config())}
    rows = sorted(await session.scalars(select(Sphere).where(Sphere.builtin.is_(True))), key=lambda s: order.get(s.key, 99))
    return [(s, sphere_pattern(s)) for s in rows]


# --- Свои сферы и должности: проверка Claude ---


class PositionTerms(BaseModel):
    title: str = Field(description="Название должности по-русски, коротко, с заглавной буквы")
    terms: list[str] = Field(
        description="5–10 слов и словосочетаний, по которым эта должность ищется в названиях вакансий: "
        "русские основы слов (без окончаний: «повар», «кондитер»), английские названия (cook, pastry chef), синонимы. "
        "Только то, что однозначно означает эту должность: не общие слова вроде «отделка», «помощник», «менеджер», "
        "«декоратор», не продукты и действия"
    )


class SphereCheck(BaseModel):
    acceptable: bool = Field(description="true — это реальная сфера законной работы")
    reason: str | None = Field(description="Если false — коротко и вежливо, почему, по-русски")
    title: str | None = Field(description="Нормализованное название сферы по-русски, до 40 символов")
    positions: list[PositionTerms] = Field(description="6–12 типичных и близких должностей этой сферы")


class PositionCheck(BaseModel):
    acceptable: bool = Field(description="true — это реальная законная должность")
    reason: str | None = Field(description="Если false — коротко и вежливо, почему, по-русски")
    position: PositionTerms | None
    sphere: str | None = Field(description="Название сферы из присланного списка, к которой относится должность; null — ни к одной")


SYSTEM_PROMPT = """Ты модератор и справочник профессий в боте поиска работы.
Пользователь написал сферу работы или должность. Реши, принимать ли её, и разложи на поля.
Отклоняй (acceptable=false): мат и оскорбления, бессмыслицу и наборы букв, шутки и троллинг,
незаконную или опасную деятельность (наркотики, интим-услуги, мошенничество, оружие), то, что не является работой.
Принимай обычные профессии любой сферы, даже редкие. Опечатки исправляй.
Названия и ответы — по-русски."""

_client: anthropic.AsyncAnthropic | None = None


def client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(max_retries=2)
    return _client


def model() -> str:
    return os.getenv("NORMALIZER_MODEL", "claude-haiku-4-5")


class CheckError(Exception):
    """Текст для человека: почему не приняли."""


def take_ai_check(seeker: Seeker) -> bool:
    """Списывает одну проверку из дневного лимита; False — лимит исчерпан."""
    today = datetime.now(MSK).date().isoformat()
    if seeker.ai_checks_date != today:
        seeker.ai_checks_date, seeker.ai_checks_count = today, 0
    if seeker.ai_checks_count >= AI_CHECKS_PER_DAY:
        return False
    seeker.ai_checks_count += 1
    return True


async def _ask(user_text: str, schema: type[BaseModel]):
    try:
        response = await client().messages.parse(
            model=model(),
            max_tokens=2000,
            system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user_text}],
            output_format=schema,
        )
    except (anthropic.APIError, pydantic.ValidationError) as e:
        log.warning("проверка сферы/должности не удалась: %s", e)
        raise CheckError("Не получилось проверить — попробуй ещё раз чуть позже или выбери из списка.") from e
    if response.parsed_output is None:
        raise CheckError("Не получилось разобрать — попробуй написать иначе.")
    return response.parsed_output


def _precheck(seeker: Seeker, text: str) -> str:
    text = text.strip()
    if moderation.has_profanity(text):
        raise CheckError(moderation.REPLY)
    if not 2 <= len(text) <= TITLE_MAX:
        raise CheckError(f"Напиши коротко, до {TITLE_MAX} символов.")
    if not take_ai_check(seeker):
        raise CheckError("На сегодня лимит новых сфер и должностей исчерпан — выбери из списка или попробуй завтра.")
    return text


def _position(raw: PositionTerms) -> dict:
    title = raw.title.strip()[:TITLE_MAX]
    return {"title": title, "terms": clean_terms(raw.terms, title)}


async def add_sphere(session: AsyncSession, seeker: Seeker, text: str) -> tuple[Sphere, bool]:
    """Существующая или новая (после проверки Claude) сфера. (сфера, создана ли). CheckError — отказ."""
    if moderation.has_profanity(text):
        raise CheckError(moderation.REPLY)
    found = await find_sphere(session, text)
    if found:
        return found, False
    text = _precheck(seeker, text)
    result: SphereCheck = await _ask(f"Сфера работы: {text}", SphereCheck)
    if not result.acceptable or not result.title or moderation.has_profanity(result.title):
        raise CheckError(result.reason or "Такую сферу добавить не могу.")
    found = await find_sphere(session, result.title)
    if found:
        return found, False
    positions = [_position(p) for p in result.positions[:12] if not moderation.has_profanity(p.title)]
    sphere = Sphere(title=result.title.strip()[:TITLE_MAX], positions=positions, created_by=seeker.tg_id, created_at=utcnow())
    session.add(sphere)
    await session.flush()
    log.info("Новая сфера «%s» от %s", sphere.title, seeker.tg_id)
    return sphere, True


async def add_position(session: AsyncSession, seeker: Seeker, text: str) -> dict:
    """Должность для соискателя: из справочника или новая (Claude). Новая добавляется и в свою сферу."""
    if moderation.has_profanity(text):
        raise CheckError(moderation.REPLY)
    found = await find_position(session, text)
    if found:
        sphere, position = found
        return {**position, "sphere_id": sphere.id, "ship": sphere.key == SHIPS}
    text = _precheck(seeker, text)
    names = [s.title for s in await visible(session)]
    result: PositionCheck = await _ask(
        f"Должность: {text}\nСферы в боте: {'; '.join(names)}", PositionCheck
    )
    if not result.acceptable or result.position is None or moderation.has_profanity(result.position.title):
        raise CheckError(result.reason or "Такую должность добавить не могу.")
    sphere = await find_sphere(session, result.sphere) if result.sphere else None
    position = _position(result.position)
    if sphere is not None:
        if not any(norm(p["title"]) == norm(position["title"]) for p in sphere.positions or []):
            sphere.positions = [*(sphere.positions or []), {"title": position["title"], "terms": position["terms"]}]
        return {**position, "sphere_id": sphere.id, "ship": sphere.key == SHIPS}
    return {**position, "sphere_id": None, "ship": False}
