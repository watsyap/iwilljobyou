"""Подбор вакансий под фильтры соискателя.

Уровень и даты фильтруются в SQL. Сфера и должности (app/seeker/spheres.py), город, формат, зарплата и
ключевые слова — в Python:
SQLite не умеет сравнивать кириллицу без учёта регистра, а кандидатов немного.
Правило: если про вакансию чего-то не известно (нет зарплаты, грейда), она не отсеивается.
"""

import re
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import Application, Delivery, Seeker, Vacancy, utcnow
from app.seeker import spheres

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


def place_ok(v: Vacancy, formats: list[str] | None, city: str | None) -> bool:
    formats = set(formats or [])
    if v.work_format == "remote":
        return not formats or "remote" in formats
    if formats:
        if v.work_format in ("office", "hybrid") and v.work_format not in formats:
            return False
        # Формат не указан, а человеку нужна только удалёнка — не рискуем
        if v.work_format == "unknown" and formats == {"remote"}:
            return False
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
    ).casefold()
    return any(kw.casefold() in haystack for kw in keywords)


def matches(v: Vacancy, seeker: Seeker, matcher: spheres.Matcher | None = None) -> bool:
    return (
        (matcher is None or matcher.ok(v))
        and place_ok(v, seeker.work_formats, seeker.city)
        and salary_ok(v, seeker.salary_min, seeker.salary_currency)
        and keywords_ok(v, seeker.keywords)
    )


def has_filters(seeker: Seeker) -> bool:
    return any(
        (
            seeker.spheres, seeker.positions, seeker.work_formats, seeker.city,
            seeker.salary_min, seeker.seniorities, seeker.keywords,
        )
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
    now = utcnow()
    query = select(Vacancy).where(
        Vacancy.duplicate_of.is_(None),
        # Только разрешённые страны (app/pipeline/geo.py); неклассифицированные не показываем
        Vacancy.geo_ok.is_(True),
        # Вакансии работодателей — только опубликованные и не истёкшие
        Vacancy.status == "published",
        or_(Vacancy.expires_at.is_(None), Vacancy.expires_at > now),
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
    query = query.order_by(Vacancy.posted_at.desc(), Vacancy.id.desc()).limit(SCAN_LIMIT)
    matcher = spheres.build_matcher(seeker, await spheres.by_ids(session, seeker.spheres))
    found = [v for v in await session.scalars(query) if matches(v, seeker, matcher)]
    return found[offset:offset + limit]
