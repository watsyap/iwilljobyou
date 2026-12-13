"""Фильтр релевантности по названию вакансии. Словари профессий — в config/sources_catalog.json."""

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Callable

CATALOG_PATH = Path(__file__).resolve().parents[2] / "config" / "sources_catalog.json"

TitleCheck = Callable[[str], bool]


@lru_cache(maxsize=1)
def title_filters() -> dict[str, list[str]]:
    if not CATALOG_PATH.exists():
        return {}
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8")).get("title_filters", {})


def normalize(text: str | None) -> str:
    return (text or "").casefold().replace("ё", "е")


def _pattern(keyword: str) -> str:
    kw = re.escape(normalize(keyword))
    # Латиница — целым словом (допускаем множественное число), кириллица — по началу слова: «повар» → «повара»
    if keyword.isascii():
        return rf"(?<![a-z0-9]){kw}s?(?![a-z0-9])"
    return rf"(?<!\w){kw}"


@lru_cache(maxsize=32)
def _compiled(name: str) -> re.Pattern | None:
    keywords = title_filters().get(name)
    if not keywords:
        return None
    return re.compile("|".join(_pattern(k) for k in keywords))


def compile_terms(terms: list[str]) -> re.Pattern | None:
    """Шаблон по списку терминов (то же правило, что у словарей профессий). Искать в normalize(текст)."""
    terms = [t for t in (t.strip() for t in terms) if t]
    return re.compile("|".join(_pattern(t) for t in terms)) if terms else None


def make_check(params: dict) -> TitleCheck | None:
    """Проверка названия по params["title_filter"] (имя словаря) или params["title_keywords"] (список)."""
    keywords = params.get("title_keywords")
    if keywords:
        pattern = re.compile("|".join(_pattern(k) for k in keywords))
    elif params.get("title_filter"):
        pattern = _compiled(params["title_filter"])
        if pattern is None:
            raise KeyError(f"нет словаря профессий {params['title_filter']!r} в каталоге")
    else:
        return None
    return lambda title: bool(pattern.search(normalize(title)))
