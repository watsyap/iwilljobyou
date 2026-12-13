"""Каталог источников (config/sources_catalog.json) ↔ база: синхронизация и диагностика.

    .venv/bin/python -m app.tools.sources_catalog sync                     создать/обновить источники из каталога
    .venv/bin/python -m app.tools.sources_catalog diagnose --all           проверить все источники каталога
    .venv/bin/python -m app.tools.sources_catalog diagnose remotive calo   проверить выбранные
    ... diagnose --all --enable-ok                                         и включить прошедшие проверку

sync ничего не включает и не меняет включение/интервал, выставленные в админке. Источники без catalog_key
(добавленные из админки) не трогает. Включить источник можно только после успешной диагностики:
--enable-ok включает те, у кого в каталоге enabled или experimental и диагностика ok/empty.
"""

import asyncio
import json
import sys
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import database_url
from app.core.db import make_engine, make_sessionmaker
from app.core.models import Source, utcnow
from app.sources import relevance
from app.sources.base import SourceError
from app.sources.registry import ADAPTERS

DIAGNOSE_TIMEOUT = 120
SAMPLE = 5
MIN_TEXT = 50


def load_catalog() -> list[dict[str, Any]]:
    return json.loads(relevance.CATALOG_PATH.read_text(encoding="utf-8"))["sources"]


def source_params(entry: dict[str, Any]) -> dict[str, Any]:
    params = dict(entry.get("params") or {})
    if entry.get("company_id"):
        params["company_id"] = entry["company_id"]
    if entry.get("title_filter"):
        params["title_filter"] = entry["title_filter"]
    return params


async def sync(session: AsyncSession, catalog: list[dict[str, Any]]) -> dict[str, int]:
    stats = {"created": 0, "updated": 0}
    existing = {s.catalog_key: s for s in await session.scalars(select(Source).where(Source.catalog_key.is_not(None)))}
    for entry in catalog:
        source = existing.get(entry["key"])
        if source is None:
            source = Source(
                catalog_key=entry["key"],
                enabled=False,
                publish_to_channel=False,
                interval_minutes=entry.get("interval_minutes", 360),
                last_new=0,
                health=entry.get("status") or "untested",
                health_note=entry.get("note"),
            )
            session.add(source)
            stats["created"] += 1
        else:
            stats["updated"] += 1
            if entry.get("status"):
                source.health, source.health_note = entry["status"], entry.get("note")
        source.kind = entry["type"]
        source.title = entry["name"][:256]
        source.params = source_params(entry)
        source.experimental = bool(entry.get("experimental"))
    return stats


@dataclass
class Result:
    health: str
    note: str
    sample: list[str]


def _blocked(message: str) -> bool:
    return any(word in message for word in ("403", "robots.txt", "защиту", "антибот", "ограничил доступ"))


async def check(source: Source) -> Result:
    adapter = ADAPTERS.get(source.kind)
    if adapter is None:
        if source.health in ("blocked", "needs_config"):
            return Result(source.health, source.health_note or "", [])
        return Result("needs_config", "адаптера для этого сайта пока нет (этап 2)", [])
    try:
        adapter.clean_params(source.params)
        title_ok = relevance.make_check(source.params)
        items = await asyncio.wait_for(
            adapter.fetch(source.params, limit=SAMPLE, title_ok=title_ok), timeout=DIAGNOSE_TIMEOUT
        )
    except SourceError as e:
        message = str(e)
        if "идентификатор" in message or "нужен" in message or "нужны" in message:
            return Result("needs_config", message, [])
        return Result("blocked" if _blocked(message) else "error", message, [])
    except asyncio.TimeoutError:
        return Result("error", f"не уложились в {DIAGNOSE_TIMEOUT} с", [])
    valid = [i for i in items if i.title and (i.url or "").startswith("https://") and len(i.text) >= MIN_TEXT]
    if valid:
        return Result("ok", f"извлечено вакансий: {len(valid)}", [f"{i.title} — {i.url}" for i in valid[:3]])
    if items:
        return Result("error", "вакансии найдены, но без названия, https-ссылки или описания", [])
    return Result("empty", "источник отвечает, подходящих вакансий сейчас нет", [])


async def diagnose(
    session: AsyncSession, catalog: list[dict[str, Any]], keys: list[str] | None, enable_ok: bool
) -> list[tuple[dict, Source, Result]]:
    by_key = {e["key"]: e for e in catalog}
    query = select(Source).where(Source.catalog_key.is_not(None))
    if keys:
        query = query.where(Source.catalog_key.in_(keys))
    rows = []
    for source in await session.scalars(query.order_by(Source.id)):
        entry = by_key.get(source.catalog_key, {})
        result = await check(source)
        source.health, source.health_note, source.health_checked_at = result.health, result.note[:500], utcnow()
        if enable_ok and result.health in ("ok", "empty") and (entry.get("enabled") or entry.get("experimental")):
            source.enabled = True
        await session.commit()
        rows.append((entry, source, result))
        print(f"  {source.catalog_key}: {result.health} — {result.note}", flush=True)
    return rows


def missing(entry: dict, source: Source, result: Result) -> str:
    if result.health == "needs_config":
        if entry.get("type") in ("greenhouse", "lever", "smartrecruiters", "workable") and not entry.get("company_id"):
            return "company_id"
        if entry.get("type") == "email":
            return "доступ к почте (IMAP)"
        if entry.get("type") == "telegram_client":
            return "служебный аккаунт Telegram, список каналов"
        return "адаптер (этап 2)" if source.kind not in ADAPTERS else "—"
    return "—"


def table(rows: list[tuple[dict, Source, Result]]) -> str:
    lines = [
        "| Источник | Endpoint | Тип | Включён | Диагностика | Не хватает |",
        "|---|---|---|---|---|---|",
    ]
    for entry, source, result in rows:
        sample = f" ({result.sample[0]})" if result.sample else ""
        lines.append(
            f"| {source.title} | {entry.get('url', '')} | {source.kind} | {'да' if source.enabled else 'нет'} "
            f"| {result.health}: {result.note}{sample} | {missing(entry, source, result)} |"
        )
    return "\n".join(lines)


async def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("sync", "diagnose"):
        print(__doc__)
        return 1
    catalog = load_catalog()
    engine = make_engine(database_url())
    sessionmaker = make_sessionmaker(engine)
    try:
        async with sessionmaker() as session:
            if argv[0] == "sync":
                stats = await sync(session, catalog)
                await session.commit()
                print(f"Создано: {stats['created']}, обновлено: {stats['updated']}")
            else:
                keys = [a for a in argv[1:] if not a.startswith("--")]
                if not keys and "--all" not in argv:
                    print("Укажите ключи источников или --all")
                    return 1
                rows = await diagnose(session, catalog, keys or None, "--enable-ok" in argv)
                print()
                print(table(rows))
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
