"""График уже разобранных вакансий (посменно / вахта / ежедневно) через Claude — один раз после миграции 0012.

    python -m app.tools.schedule classify [--limit N]   # вакансии с графиком unknown
    python -m app.tools.schedule stats
"""

import asyncio
import os
import sys
from collections import Counter

import anthropic
import pydantic
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import database_url
from app.core.db import make_engine, make_sessionmaker
from app.core.models import RawPost, Vacancy
from app.pipeline import normalize
from app.pipeline.schema import Schedule, VacancyCard
from app.tools.geo import CONCURRENCY, describe


class ScheduleInfo(BaseModel):
    schedule: Schedule = Field(description=VacancyCard.model_fields["schedule"].description)


SYSTEM_PROMPT = """По тексту вакансии определи график работы. Не выдумывай: не сказано — unknown.
«2/2», «сменный», «сутки через», «ночные смены» → shift; «вахта», «вахтовым методом», контракт на судне → rotation;
«5/2», «6/1», «пятидневка», «полный день» → daily."""


async def ask(client, model: str, message: str) -> tuple[str, float]:
    response = await client.messages.parse(
        model=model,
        max_tokens=200,
        system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": message}],
        output_format=ScheduleInfo,
    )
    if response.parsed_output is None:
        raise ValueError(f"ответ не по схеме ({response.stop_reason})")
    return response.parsed_output.schedule, normalize.cost(model, response.usage)


async def classify(sessionmaker: async_sessionmaker[AsyncSession], client, limit: int | None = None) -> dict:
    model = os.getenv("NORMALIZER_MODEL", normalize.DEFAULT_MODEL)
    async with sessionmaker() as session:
        query = (
            select(Vacancy, RawPost.text)
            .outerjoin(RawPost, RawPost.id == Vacancy.raw_post_id)
            .where(Vacancy.schedule == "unknown", Vacancy.duplicate_of.is_(None))
            .order_by(Vacancy.id)
        )
        rows = (await session.execute(query.limit(limit) if limit else query)).all()

    semaphore = asyncio.Semaphore(CONCURRENCY)

    async def one(vacancy: Vacancy, text: str | None):
        async with semaphore:
            return await ask(client, model, describe(vacancy, text))

    results = await asyncio.gather(*(one(v, t) for v, t in rows), return_exceptions=True)
    found, errors, spent = Counter(), 0, 0.0
    async with sessionmaker() as session:
        for (vacancy, _), result in zip(rows, results):
            if isinstance(result, (anthropic.APIError, pydantic.ValidationError, ValueError)):
                print(f"  вакансия {vacancy.id}: {result}")
                errors += 1
                continue
            if isinstance(result, BaseException):
                raise result
            schedule, price = result
            (await session.get(Vacancy, vacancy.id)).schedule = schedule
            found[schedule] += 1
            spent += price
        await session.commit()
    return {"checked": len(rows), "found": dict(found), "errors": errors, "cost_usd": round(spent, 4)}


async def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("classify", "stats"):
        print(__doc__)
        return 1
    engine = make_engine(database_url())
    sessionmaker = make_sessionmaker(engine)
    try:
        if argv[0] == "classify":
            limit = int(argv[argv.index("--limit") + 1]) if "--limit" in argv else None
            print(await classify(sessionmaker, anthropic.AsyncAnthropic(max_retries=3), limit))
        async with sessionmaker() as session:
            rows = await session.execute(
                select(Vacancy.schedule, func.count()).where(Vacancy.duplicate_of.is_(None)).group_by(Vacancy.schedule)
            )
            for schedule, n in rows:
                print(f"  {schedule}: {n}")
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
