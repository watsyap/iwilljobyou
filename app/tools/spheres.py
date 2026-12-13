"""Сферы фильтра соискателя.

    python -m app.tools.spheres sync    # встроенные сферы из config/spheres.json + перенос старых категорий
    python -m app.tools.spheres stats   # сферы и сколько соискателей их выбрали
"""

import asyncio
import sys

from sqlalchemy import select

from app.core.config import database_url
from app.core.db import make_engine, make_sessionmaker
from app.core.models import Seeker, Sphere
from app.seeker import spheres


async def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("sync", "stats"):
        print(__doc__)
        return 1
    engine = make_engine(database_url())
    try:
        async with make_sessionmaker(engine)() as session:
            if argv[0] == "sync":
                changed = await spheres.sync_builtin(session)
                moved = await spheres.migrate_categories(session)
                await session.commit()
                print(f"Встроенных сфер обновлено: {changed}, соискателей перенесено со старых категорий: {moved}")
            counts: dict[int, int] = {}
            for ids in await session.scalars(select(Seeker.spheres)):
                for i in ids or []:
                    counts[i] = counts.get(i, 0) + 1
            for s in await session.scalars(select(Sphere).order_by(Sphere.builtin.desc(), Sphere.id)):
                mark = "встроенная" if s.builtin else ("скрыта" if s.hidden else "своя")
                print(f"  {s.title} ({mark}): должностей {len(s.positions or [])}, выбрали {counts.get(s.id, 0)}")
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
