"""География вакансий: кого показывать соискателям (правила — app/pipeline/geo.py, списки — config/geo.json).

    python -m app.tools.geo classify [--limit N]   # страна, судно, виза через Claude для вакансий без geo_ok
    python -m app.tools.geo recompute              # пересчитать geo_ok после правки config/geo.json
    python -m app.tools.geo stats                  # сколько вакансий показывается и почему скрыты
"""

import asyncio
import os
import sys
from collections import Counter

import anthropic
import pydantic
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import database_url
from app.core.db import make_engine, make_sessionmaker
from app.core.models import RawPost, Vacancy
from app.pipeline import geo, normalize
from app.pipeline.schema import GeoInfo

SYSTEM_PROMPT = """По тексту вакансии определи страну работы, работу на судне и визовые условия.
Не выдумывай: чего нет в тексте и не следует из него однозначно — null или unknown.
country_code — двухбуквенный код, даже если страна понятна только по городу (Тбилиси → GE)."""
MAX_TEXT = 6000
CONCURRENCY = 4


def describe(vacancy: Vacancy, post_text: str | None) -> str:
    fields = {
        "Должность": vacancy.title,
        "Компания": vacancy.company,
        "Страна": vacancy.country,
        "Город": vacancy.city,
        "Формат": vacancy.work_format,
        "Ограничения": vacancy.geo_restrictions,
        "Кратко": vacancy.summary,
        "Требования": vacancy.requirements,
        "Условия": vacancy.perks,
    }
    lines = [f"{k}: {v}" for k, v in fields.items() if v]
    text = post_text or vacancy.original_text
    if text:
        lines.append("\nИсходный текст:\n" + text[:MAX_TEXT])
    return "\n".join(lines)


async def ask(client: anthropic.AsyncAnthropic, model: str, message: str) -> tuple[GeoInfo, float]:
    response = await client.messages.parse(
        model=model,
        max_tokens=1000,
        system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": message}],
        output_format=GeoInfo,
    )
    if response.parsed_output is None:
        raise ValueError(f"ответ не по схеме ({response.stop_reason})")
    return response.parsed_output, normalize.cost(model, response.usage)


async def classify(sessionmaker: async_sessionmaker[AsyncSession], client, limit: int | None = None) -> dict:
    model = os.getenv("NORMALIZER_MODEL", normalize.DEFAULT_MODEL)
    async with sessionmaker() as session:
        query = (
            select(Vacancy, RawPost.text)
            .outerjoin(RawPost, RawPost.id == Vacancy.raw_post_id)
            .where(Vacancy.geo_ok.is_(None))
            .order_by(Vacancy.id)
        )
        rows = (await session.execute(query.limit(limit) if limit else query)).all()

    semaphore = asyncio.Semaphore(CONCURRENCY)

    async def one(vacancy: Vacancy, text: str | None):
        async with semaphore:
            return await ask(client, model, describe(vacancy, text))

    results = await asyncio.gather(*(one(v, t) for v, t in rows), return_exceptions=True)
    done, errors, spent = 0, 0, 0.0
    async with sessionmaker() as session:
        for (vacancy, _), result in zip(rows, results):
            if isinstance(result, (anthropic.APIError, pydantic.ValidationError, ValueError)):
                print(f"  вакансия {vacancy.id}: {result}")
                errors += 1
                continue
            if isinstance(result, BaseException):
                raise result
            info, price = result
            row = await session.get(Vacancy, vacancy.id)
            row.country_code = geo.norm_code(info.country_code)
            row.on_ship = info.on_ship
            row.visa = info.visa
            geo.refresh(row)
            done += 1
            spent += price
        await session.commit()
    return {"classified": done, "errors": errors, "cost_usd": round(spent, 4)}


async def recompute(session: AsyncSession) -> int:
    changed = 0
    for vacancy in await session.scalars(select(Vacancy).where(Vacancy.geo_ok.is_not(None))):
        before = vacancy.geo_ok
        geo.refresh(vacancy)
        changed += vacancy.geo_ok != before
    await session.commit()
    return changed


async def stats(session: AsyncSession) -> Counter:
    counter: Counter = Counter()
    for v in await session.scalars(select(Vacancy).where(Vacancy.duplicate_of.is_(None))):
        if v.geo_ok is None:
            counter["не классифицирована"] += 1
        elif v.geo_ok:
            counter["показывается" + (" (судно)" if v.on_ship else "")] += 1
        else:
            counter[f"скрыта: {v.country_code or 'судно, нужна виза'}"] += 1
    return counter


async def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("classify", "recompute", "stats"):
        print(__doc__)
        return 1
    engine = make_engine(database_url())
    sessionmaker = make_sessionmaker(engine)
    try:
        if argv[0] == "classify":
            limit = int(argv[argv.index("--limit") + 1]) if "--limit" in argv else None
            print(await classify(sessionmaker, anthropic.AsyncAnthropic(max_retries=3), limit))
        async with sessionmaker() as session:
            if argv[0] == "recompute":
                print(f"Изменилось: {await recompute(session)}")
            for label, n in sorted((await stats(session)).items(), key=lambda x: -x[1]):
                print(f"  {label}: {n}")
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
