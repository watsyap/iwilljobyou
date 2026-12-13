"""Какие вакансии показывать соискателям: СНГ и безвизовые для граждан РФ страны, суда без визы.

США, Северная Америка, Европа и страны Персидского залива скрыты. Списки стран — config/geo.json,
после их правки geo_ok пересчитывается командой python -m app.tools.geo recompute.
"""

import json
from functools import lru_cache
from pathlib import Path

from app.core.models import Vacancy
from app.pipeline.schema import VacancyCard

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "geo.json"
VISA_OK = {"not_required", "employer_provides"}


@lru_cache
def config() -> dict:
    data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return {
        "cis": set(data["cis"]),
        "blocked": {code for codes in data["blocked"].values() for code in codes},
        "visa_free": set(data["visa_free_ru"]),
    }


def norm_code(code: str | None) -> str | None:
    code = (code or "").strip().upper()
    return code if len(code) == 2 and code.isalpha() else None


def allowed(country_code: str | None, on_ship: bool, visa: str) -> bool:
    cfg = config()
    code = norm_code(country_code)
    if on_ship:
        return visa != "required"
    if code in cfg["cis"]:
        return True
    if code in cfg["blocked"]:
        return False
    if code is None or code in cfg["visa_free"]:
        return True
    return visa in VISA_OK


def card_fields(card: VacancyCard) -> dict:
    """Поля карточки для Vacancy вместе с нормализованным кодом страны и geo_ok."""
    data = card.model_dump()
    data["country_code"] = norm_code(data["country_code"])
    data["geo_ok"] = allowed(data["country_code"], data["on_ship"], data["visa"])
    return data


def refresh(vacancy: Vacancy) -> None:
    vacancy.geo_ok = allowed(vacancy.country_code, vacancy.on_ship, vacancy.visa)
