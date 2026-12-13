"""Текст вакансии от работодателя → карточка. Тот же разбор Claude, что и для постов из каналов."""

import os

import anthropic

from app.core.models import Employer
from app.pipeline import normalize
from app.pipeline.schema import VacancyCard

MIN_TEXT = 40
MAX_TEXT = 8000

_client: anthropic.AsyncAnthropic | None = None


def client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(max_retries=3)
    return _client


async def parse_vacancy(text: str, employer: Employer) -> VacancyCard | None:
    """Первая вакансия из текста или None, если это не похоже на вакансию."""
    message = (
        f"Источник: работодатель на нашей платформе ({employer.company or 'компания не указана'})\n"
        "Отклики принимает платформа, поэтому контакты в тексте не обязательны.\n\n"
        f"Текст вакансии:\n{text[:MAX_TEXT]}"
    )
    model = os.getenv("NORMALIZER_MODEL", normalize.DEFAULT_MODEL)
    analysis, _usage = await normalize.analyze(client(), model, message)
    if analysis.post_type == "not_vacancy" or not analysis.vacancies:
        return None
    return analysis.vacancies[0]
