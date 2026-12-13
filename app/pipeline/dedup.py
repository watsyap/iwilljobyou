"""Склейка дублей без LLM (правила из job-agent/deduper/core.py).

Новая карточка — дубль более ранней, если они опубликованы в пределах WINDOW_DAYS и:
  1. у них общая конкретная ссылка на отклик (utm-метки не учитываются); или
  2. та же компания (без неё — тот же контакт для отклика) + та же должность без грейда,
     локации не противоречат и нет разных ссылок на один и тот же сайт.
Внутри одного поста карточки не склеиваются: подборка из одного поста — разные вакансии.
"""

import logging
import re
from collections import defaultdict
from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import Vacancy, utcnow

log = logging.getLogger(__name__)

WINDOW_DAYS = 30

GRADE_WORDS = r"\b(junior\+?|middle\+?|senior|sr|jr|джун|джуниор|мидл|сеньор|синьор)\b|\bmiddle\s*/\s*senior\b"
LEGAL_FORMS = r"\b(ооо|оао|зао|пао|ао|ип|llc|inc|ltd|gmbh|corp|co)\b"


def _base(s: str) -> str:
    return s.casefold().replace("ё", "е").replace("ui/ux", "ux/ui")


def _squash(s: str) -> str:
    s = re.sub(r"[^\w]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def company_key(company: str | None) -> str | None:
    if not company:
        return None
    return _squash(re.sub(LEGAL_FORMS, " ", _base(company))) or None


def title_key(title: str | None) -> str:
    return _squash(re.sub(GRADE_WORDS, " ", _base(title or "")))


def location_key(v: Vacancy) -> str | None:
    if v.work_format == "remote":
        return "remote"
    return _base(v.city) if v.city else None


def url_key(url: str) -> str:
    parts = urlsplit(url.strip())
    query = urlencode([(k, val) for k, val in parse_qsl(parts.query) if not k.lower().startswith("utm_")])
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower().removeprefix("www."), parts.path.rstrip("/"), query, "")
    )


def contact_key(v: Vacancy) -> str | None:
    contacts = (v.emails or []) + (v.telegram_contacts or [])
    keys = sorted(
        {_base(c).lstrip("@").removeprefix("https://t.me/").removeprefix("t.me/") for c in contacts}
    )
    return "|".join(keys) or None


def _urls(v: Vacancy) -> list[str]:
    # Ссылка на сам пост hh тоже конкретная ссылка на вакансию
    return list(v.apply_urls or []) + ([v.url] if v.url and "hh.ru/vacancy/" in v.url else [])


def _specific_urls(v: Vacancy, generic: set[str]) -> dict[str, set[str]]:
    by_site: dict[str, set[str]] = defaultdict(set)
    for u in _urls(v):
        k = url_key(u)
        if k not in generic:
            by_site[urlsplit(k).netloc].add(k)
    return by_site


def _conflicting_urls(a: Vacancy, b: Vacancy, generic: set[str]) -> bool:
    """На одном сайте у карточек разные страницы вакансий — это разные вакансии."""
    ua, ub = _specific_urls(a, generic), _specific_urls(b, generic)
    return any(ua[site].isdisjoint(ub[site]) for site in ua.keys() & ub.keys())


def _generic_urls(cards: list[Vacancy]) -> set[str]:
    """Ссылки, общие для разных вакансий («Все вакансии», сайт компании), — не признак дубля."""
    keys_by_url: dict[str, set] = defaultdict(set)
    for v in cards:
        for u in _urls(v):
            keys_by_url[url_key(u)].add((company_key(v.company), title_key(v.title)))
    return {u for u, keys in keys_by_url.items() if len(keys) > 1}


def find_original(v: Vacancy, earlier: list[Vacancy], generic: set[str]) -> Vacancy | None:
    for other in earlier:
        if other.raw_post_id == v.raw_post_id:
            continue
        if v.posted_at and other.posted_at and abs((v.posted_at - other.posted_at).days) > WINDOW_DAYS:
            continue

        mine = {url_key(u) for u in _urls(v)} - generic
        if mine & ({url_key(u) for u in _urls(other)} - generic):
            return other

        if title_key(v.title) != title_key(other.title):
            continue
        ck = company_key(v.company)
        same_employer = (
            ck == company_key(other.company) if ck else bool(contact_key(v)) and contact_key(v) == contact_key(other)
        )
        if not same_employer:
            continue
        loc, other_loc = location_key(v), location_key(other)
        if (not loc or not other_loc or loc == other_loc) and not _conflicting_urls(v, other, generic):
            return other
    return None


async def run(session: AsyncSession) -> dict[str, int]:
    """Проверяет карточки, ещё не проверенные на дубли. Проверенной считается карточка с dedup_checked."""
    since = utcnow() - timedelta(days=WINDOW_DAYS * 2)
    cards = list(
        await session.scalars(
            # Вакансии работодателей не склеиваем: иначе своя вакансия могла бы спрятаться за чужой копией
            select(Vacancy)
            .where(Vacancy.created_at >= since, Vacancy.employer_id.is_(None))
            .order_by(Vacancy.posted_at, Vacancy.id)
        )
    )
    generic = _generic_urls(cards)
    stats = {"checked": 0, "duplicates": 0}
    originals: list[Vacancy] = []
    for v in cards:
        if v.dedup_checked:
            if v.duplicate_of is None:
                originals.append(v)
            continue
        stats["checked"] += 1
        original = find_original(v, originals, generic)
        v.dedup_checked = True
        if original:
            v.duplicate_of = original.id
            stats["duplicates"] += 1
        else:
            originals.append(v)
    return stats
