"""Переносит данные из локальной SQLite (data/bot.db) в Postgres (Neon).

    TARGET_DATABASE_URL='postgres://…' .venv/bin/python -m app.tools.sqlite_to_postgres

Адрес берётся из переменной, а не из аргумента, чтобы пароль базы не попал в историю терминала.
Целевая база должна быть пустой и с применёнными миграциями (alembic upgrade head).
"""

import asyncio
import os
import sys

from alembic.runtime.migration import MigrationContext
from sqlalchemy import func, select, text, update

from app.core.db import Base, make_engine
from app.core.models import Vacancy

SOURCE_URL = os.getenv("SOURCE_DATABASE_URL", "sqlite+aiosqlite:///data/bot.db")
BATCH = 500


async def main() -> int:
    target_url = os.getenv("TARGET_DATABASE_URL", "")
    if not target_url.startswith(("postgres://", "postgresql")):
        print("Задай TARGET_DATABASE_URL — адрес Postgres, куда переносить")
        return 1
    source = make_engine(SOURCE_URL)
    target = make_engine(target_url)
    tables = Base.metadata.sorted_tables  # родительские таблицы раньше дочерних

    versions = []
    for engine in (source, target):
        async with engine.connect() as conn:
            versions.append(await conn.run_sync(lambda c: MigrationContext.configure(c).get_current_revision()))
    if versions[0] != versions[1]:
        print(
            f"Версии схемы не совпадают: SQLite {versions[0]}, Postgres {versions[1]}.\n"
            "Обнови обе: .venv/bin/alembic upgrade head (для Postgres — с DATABASE_URL целевой базы)"
        )
        return 1

    async with target.connect() as conn:
        for table in tables:
            if await conn.scalar(select(func.count()).select_from(table)):
                print(f"В целевой базе уже есть данные ({table.name}) — перенос отменён")
                return 1

    async with source.connect() as src, target.begin() as dst:
        for table in tables:
            rows = [dict(r._mapping) for r in await src.execute(select(table))]
            # duplicate_of ссылается на ту же таблицу — проставляем после вставки всех строк
            duplicates = {}
            if table is Vacancy.__table__:
                duplicates = {r["id"]: r["duplicate_of"] for r in rows if r["duplicate_of"]}
                for r in rows:
                    r["duplicate_of"] = None
            for i in range(0, len(rows), BATCH):
                await dst.execute(table.insert(), rows[i:i + BATCH])
            for vacancy_id, original_id in duplicates.items():
                await dst.execute(update(table).where(table.c.id == vacancy_id).values(duplicate_of=original_id))
            if "id" in table.c and table.c.id.autoincrement and rows:
                # Счётчик id должен продолжиться после перенесённых строк
                await dst.execute(
                    text(f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), (SELECT MAX(id) FROM {table.name}))")
                )
            print(f"{table.name}: {len(rows)}")

    await source.dispose()
    await target.dispose()
    print("Готово.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
