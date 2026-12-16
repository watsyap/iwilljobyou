"""Подбор вакансий под фильтры соискателя.

Уровень и даты фильтруются в SQL. Сфера и должности (app/seeker/spheres.py), город, формат, зарплата и
ключевые слова — в Python:
SQLite не умеет сравнивать кириллицу без учёта регистра, а кандидатов немного.
Правило: если про вакансию чего-то не известно (нет зарплаты, грейда), она не отсеивается.
"""

import re
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import Application, Delivery, Seeker, Vacancy, utcnow
from app.seeker import spheres
from app.sources.relevance import compile_terms, normalize

# Сколько свежих вакансий просматривать за раз, прежде чем фильтровать в Python
SCAN_LIMIT = 500

CITY_ALIASES = {
    "moscow": "москва",
    "мск": "москва",
    "спб": "санкт-петербург",
    "питер": "санкт-петербург",
    "петербург": "санкт-петербург",
    "saint petersburg": "санкт-петербург",
    "st petersburg": "санкт-петербург",
    "tbilisi": "тбилиси",
    "almaty": "алматы",
    "minsk": "минск",
}

CURRENCY_ALIASES = {"RUR": "RUB"}


def norm_city(city: str | None) -> str:
    value = (city or "").casefold().replace("ё", "е").strip()
    value = value.removeprefix("г.").removeprefix("город").strip(" .")
    return CITY_ALIASES.get(value, value)


def norm_currency(currency: str | None) -> str | None:
    if not currency:
        return None
    value = currency.upper()
    return CURRENCY_ALIASES.get(value, value)


def split_cities(text: str | None) -> list[str]:
    """«Москва, Казань; Тбилиси» → ["Москва", "Казань", "Тбилиси"]."""
    return [c.strip() for c in re.split(r"[,;\n]+", text or "") if c.strip()]


def schedule_ok(v: Vacancy, schedules: list[str] | None) -> bool:
    """Посменно / вахта / ежедневно. График не указан — не отсеиваем."""
    return not schedules or v.schedule in schedules or v.schedule in (None, "unknown")


def place_ok(v: Vacancy, city: str | None) -> bool:
    # Удалёнке город не важен
    if v.work_format == "remote":
        return True
    if city:
        return bool(v.city) and norm_city(v.city) in {norm_city(c) for c in split_cities(city)}
    return True


def salary_ok(v: Vacancy, salary_min: int | None, currency: str | None) -> bool:
    if not salary_min:
        return True
    top = v.salary_max or v.salary_min
    if not top:
        return True
    # Разные валюты и почасовые ставки не сравниваем — не отсеиваем
    if norm_currency(v.salary_currency) != norm_currency(currency or "RUB"):
        return True
    if v.salary_period not in ("month", "unknown"):
        return True
    return top >= salary_min


def keywords_ok(v: Vacancy, keywords: list[str] | None) -> bool:
    if not keywords:
        return True
    haystack = " ".join(
        part or ""
        for part in (v.title, v.company, v.summary, v.requirements, v.responsibilities, " ".join(v.skills or []))
    )
    pattern = compile_terms(keywords)
    return pattern is None or bool(pattern.search(normalize(haystack)))


def matches(v: Vacancy, seeker: Seeker, matcher: spheres.Matcher | None = None) -> bool:
    return (
        (matcher is None or matcher.ok(v))
        and schedule_ok(v, seeker.schedules)
        and place_ok(v, seeker.city)
        and salary_ok(v, seeker.salary_min, seeker.salary_currency)
        and keywords_ok(v, seeker.keywords)
    )


def has_filters(seeker: Seeker) -> bool:
    return any(
        (
            seeker.spheres, seeker.positions, seeker.schedules, seeker.city,
            seeker.salary_min, seeker.seniorities, seeker.keywords,
        )
    )


def feed_conditions(now: datetime):
    """Общие условия показа до личных фильтров и истории откликов."""
    return (
        Vacancy.duplicate_of.is_(None),
        # Только разрешённые страны (app/pipeline/geo.py); неклассифицированные не показываем
        Vacancy.geo_ok.is_(True),
        # Вакансии работодателей — только опубликованные и не истёкшие
        Vacancy.status == "published",
        or_(Vacancy.expires_at.is_(None), Vacancy.expires_at > now),
    )


async def matching(
    session: AsyncSession,
    seeker: Seeker,
    *,
    since: datetime | None = None,
    exclude_delivered: bool = False,
    offset: int = 0,
    limit: int = 20,
) -> list[Vacancy]:
    """Подходящие уникальные вакансии, свежие первыми, без тех, на которые человек откликнулся."""
    if limit <= 0:
        return []
    query = select(Vacancy).where(
        *feed_conditions(utcnow()),
        Vacancy.id.not_in(
            select(Application.vacancy_id).where(
                Application.seeker_id == seeker.tg_id, Application.vacancy_id.is_not(None)
            )
        ),
    )
    if seeker.seniorities:
        query = query.where(or_(Vacancy.seniority.in_(seeker.seniorities), Vacancy.seniority == "unknown"))
    if since is not None:
        query = query.where(Vacancy.created_at >= since)
    if exclude_delivered:
        query = query.where(
            Vacancy.id.not_in(select(Delivery.vacancy_id).where(Delivery.seeker_id == seeker.tg_id))
        )
    query = query.order_by(func.coalesce(Vacancy.posted_at, Vacancy.created_at).desc(), Vacancy.id.desc())
    matcher = spheres.build_matcher(seeker, await spheres.by_ids(session, seeker.spheres))
    rows = await session.stream_scalars(query.execution_options(yield_per=SCAN_LIMIT))
    found = []
    try:
        async for vacancy in rows:
            if not matches(vacancy, seeker, matcher):
                continue
            if offset:
                offset -= 1
                continue
            found.append(vacancy)
            if len(found) >= limit:
                break
    finally:
        await rows.close()
    return found
