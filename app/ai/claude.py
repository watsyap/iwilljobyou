"""Вызов Claude для работы с CV: структурированный ответ, server-side fallback, учёт стоимости."""

import os
from dataclasses import dataclass
from typing import Any, TypeVar

import anthropic
import pydantic

T = TypeVar("T", bound=pydantic.BaseModel)

DEFAULT_MODEL = "claude-opus-5"
# Цены за 1 млн токенов (вход, выход) — для учёта расхода
PRICES = {
    "claude-opus-5": (5.00, 25.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-haiku-4-5": (1.00, 5.00),
}
# При отказе модели (стоп-классификаторы) Anthropic сам повторит запрос на подходящей модели
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AiError(Exception):
    """Понятная ошибка: её текст можно показать человеку."""


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, model: str, usage: Any) -> None:
        p_in, p_out = PRICES.get(model, (0.0, 0.0))
        cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        self.input_tokens += usage.input_tokens + cache_write + cache_read
        self.output_tokens += usage.output_tokens
        # Запись в кэш — 1.25× входа, чтение — 0.1×
        self.cost_usd += (
            usage.input_tokens * p_in + cache_write * p_in * 1.25 + cache_read * p_in * 0.1
            + usage.output_tokens * p_out
        ) / 1_000_000


def model_name() -> str:
    return os.getenv("CV_MODEL", DEFAULT_MODEL)


async def parse(
    client: anthropic.AsyncAnthropic,
    schema: type[T],
    system: str,
    content: list[dict[str, Any]],
    usage: Usage,
) -> T:
    model = model_name()
    try:
        response = await client.beta.messages.parse(
            model=model,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            thinking={"type": "adaptive"},
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": content}],
            output_format=schema,
        )
    except pydantic.ValidationError as e:
        raise AiError("модель вернула ответ не по схеме") from e
    except anthropic.BadRequestError as e:
        raise AiError(f"Claude не принял запрос: {e.message}") from e
    usage.add(model, response.usage)
    if response.stop_reason == "refusal":
        raise AiError("модель отказалась обрабатывать этот текст")
    if response.stop_reason == "max_tokens":
        raise AiError("ответ получился слишком длинным")
    if response.parsed_output is None:
        raise AiError("модель вернула ответ не по схеме")
    return response.parsed_output
