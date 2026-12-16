"""Разбор сырых постов в карточки вакансий через Claude (перенесено из job-agent/normalizer/core.py)."""

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import timedelta

import anthropic
import pydantic
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.models import RawPost, Source, Vacancy, utcnow
from app.pipeline import credit, geo
from app.pipeline.schema import PostAnalysis
from app.seeker import spheres

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-haiku-4-5"
# Цены за 1 млн токенов — только для учёта расходов в админке
PRICES = {
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-opus-5": (5.00, 25.00),
}
BATCH_SIZE = 20
CONCURRENCY = 4
MAX_POST_AGE_DAYS = 14

SYSTEM_PROMPT = """Ты разбираешь посты о работе из Telegram-каналов, Threads, RSS-лент и с hh.ru и раскладываешь их по полям.
Задача — только извлечь факты из текста. Не оценивай вакансию.

Тип поста:
- vacancy — пост предлагает одну работу, любой профессии. Короткий анонс «должность | формат | компания»
  со ссылкой на подробности — тоже vacancy.
- digest — подборка: в посте перечислено несколько разных вакансий. Каждую вынеси отдельной записью;
  поля, которых в подборке нет, оставь null / unknown / пустыми списками.
- not_vacancy — только если пост вообще не предлагает работу: резюме или «ищу работу / предлагаю услуги»,
  реклама курсов и сервисов, статьи, советы, новости, розыгрыши, опросы.

Правила:
- Не выдумывай. Нет в тексте — null, unknown или пустой список.
- Не учитывай служебную часть канала: меню и рубрики в конце поста, хештеги рубрик, рекламу самого канала.
- Зарплата: «от 150к» → salary_min 150000; «$2–3k» → 2000 и 3000 USD; «200 000 ₽» → RUB.
  Если период не указан, но сумма похожа на месячную — month. Почасовая ставка — hour.
- Формат: «удалёнка», «remote», «из любой точки» → remote; «гибрид» → hybrid; только офис → office.
- График (schedule): «2/2», «сменный», «сутки через», «ночные смены», «shift work» → shift; «вахта»,
  «вахтовым методом», контракт на судне → rotation; «5/2», «6/1», «пятидневка», «полный день» → daily.
- Грейд выводи из названия и требований («Senior», «от 5 лет опыта» → senior). Диапазон «Middle/Senior» —
  бери старший. Неясно — unknown. Для рабочих и линейных профессий без грейдов — unknown.
- category выбирай по сути работы, а не по сфере компании: бухгалтер в IT-компании — finance.
- Страны и города пиши по-русски («Москва», «США»). «Весь мир», «вне РФ», «только РФ» — это geo_restrictions.
- country_code — двухбуквенный код страны работы, даже если страна понятна только по городу (Тбилиси → GE).
- Виза: «visa sponsorship», «визу оформляем» → employer_provides; «must have the right to work in…»,
  «EU work permit required» → required.
- Контакты бери только из этого поста. Ссылку на сам канал не считай контактом.
  @username и t.me/username — в telegram_contacts; адреса сайтов и форм — в apply_urls.
- responsibilities, requirements, perks, summary пиши по-русски кратко, даже если пост на английском.
"""

HH_PAYLOAD_KEYS = [
    "name", "employer", "area", "salary", "salary_range", "schedule", "work_format",
    "experience", "employment", "snippet", "professional_roles", "alternate_url", "address",
]


class PermanentError(Exception):
    """Повтор не поможет: пост помечается status=error."""


@dataclass
class Settings:
    model: str = DEFAULT_MODEL
    max_posts_per_day: int = 300

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            model=os.getenv("NORMALIZER_MODEL", DEFAULT_MODEL),
            max_posts_per_day=int(os.getenv("NORMALIZER_MAX_POSTS_PER_DAY", "300")),
        )


@dataclass
class Stats:
    credit_event: str | None = None
    paused: bool = False
    posts: int = 0
    vacancies: int = 0
    errors: int = 0
    skipped_old: int = 0
    deferred: int = 0
    cost_usd: float = 0.0
    by_type: dict[str, int] = field(default_factory=dict)


def cost(model: str, usage) -> float:
    p_in, p_out = PRICES.get(model, (0.0, 0.0))
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    # Запись в кэш стоит 1.25× обычного входа, чтение — 0.1×
    return (
        usage.input_tokens * p_in
        + cache_write * p_in * 1.25
        + cache_read * p_in * 0.1
        + usage.output_tokens * p_out
    ) / 1_000_000


def build_user_message(post: RawPost, source: Source) -> str:
    parts = [
        f"Источник: {source.kind} ({source.title})",
        f"Ссылка: {post.url or '—'}",
        f"Опубликовано: {post.posted_at.isoformat() if post.posted_at else '—'}",
    ]
    if source.kind == "hh":
        # Поля hh уже структурированы — передаём их как есть
        compact = {k: post.payload.get(k) for k in HH_PAYLOAD_KEYS if post.payload.get(k)}
        parts.append("\nДанные вакансии hh.ru (JSON):\n" + json.dumps(compact, ensure_ascii=False))
    else:
        parts.append("\nТекст:\n" + post.text)
    return "\n".join(parts)


async def analyze(client: anthropic.AsyncAnthropic, model: str, user_message: str):
    try:
        response = await client.messages.parse(
            model=model,
            max_tokens=16000,  # подборки на 10–20 вакансий дают длинный ответ
            # Инструкция и схема одинаковы для всех постов — кэшируем их
            system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user_message}],
            output_format=PostAnalysis,
        )
    except pydantic.ValidationError as e:
        raise PermanentError(f"ответ не по схеме или обрезан: {str(e)[:200]}") from e
    if response.stop_reason == "max_tokens":
        raise PermanentError("ответ обрезан по max_tokens (слишком большая подборка)")
    if response.stop_reason == "refusal":
        raise PermanentError("модель отказалась обрабатывать пост")
    if response.parsed_output is None:
        raise PermanentError("модель вернула ответ не по схеме")
    return response.parsed_output, response.usage


def _vacancy_rows(post: RawPost, analysis: PostAnalysis, patterns: list) -> list[Vacancy]:
    rows = [
        Vacancy(
            raw_post_id=post.id,
            idx=idx,
            source_id=post.source_id,
            url=post.url,
            posted_at=post.posted_at or post.collected_at,
            **geo.card_fields(card),
        )
        for idx, card in enumerate(analysis.vacancies)
    ]
    for vacancy in rows:
        vacancy.sphere_id = spheres.guess_sphere_id(vacancy, patterns)
    return rows


async def _posts_today(session: AsyncSession) -> int:
    since = utcnow() - timedelta(days=1)
    return await session.scalar(
        select(func.count()).select_from(RawPost).where(
            RawPost.normalized_at >= since, RawPost.model.is_not(None)
        )
    )


def is_credit_error(result) -> bool:
    return isinstance(result, anthropic.APIStatusError) and "credit balance" in str(result).casefold()


async def run(
    sessionmaker: async_sessionmaker[AsyncSession],
    client: anthropic.AsyncAnthropic,
    settings: Settings,
) -> Stats:
    """Разбирает новые посты. Временные ошибки API оставляют пост в status=new до следующего запуска."""
    stats = Stats()
    async with sessionmaker() as session:
        mode = await credit.begin(session)
        if mode is None:
            stats.paused = True
            return stats
        budget = settings.max_posts_per_day - await _posts_today(session)
        if budget <= 0:
            await session.commit()
            log.warning("Дневной лимит разбора (%s постов) исчерпан", settings.max_posts_per_day)
            return stats

        cutoff = utcnow() - timedelta(days=MAX_POST_AGE_DAYS)
        old = await session.scalars(
            select(RawPost).where(
                RawPost.status == "new", func.coalesce(RawPost.posted_at, RawPost.collected_at) < cutoff
            )
        )
        for post in old:
            post.status = "skipped_old"
            post.note = f"старше {MAX_POST_AGE_DAYS} дней — не разбирали"
            post.normalized_at = utcnow()
            stats.skipped_old += 1

        rows = (
            await session.execute(
                select(RawPost, Source)
                .join(Source, Source.id == RawPost.source_id)
                .where(RawPost.status == "new")
                .order_by(RawPost.posted_at.desc())
                .limit(1 if mode != credit.ACTIVE else min(BATCH_SIZE, budget))
            )
        ).all()
        await session.commit()

    results = []
    # Не запускать следующий блок запросов после первого отказа по балансу.
    for start in range(0, len(rows), CONCURRENCY):
        chunk = rows[start:start + CONCURRENCY]
        batch = await asyncio.gather(*(
            analyze(client, settings.model, build_user_message(post, source)) for post, source in chunk
        ), return_exceptions=True)
        results.extend(batch)
        if any(is_credit_error(result) for result in batch):
            stats.paused = True
            stats.deferred += len(rows) - len(results)
            break

    async with sessionmaker() as session:
        if stats.paused:
            if await credit.transition(session, credit.PAUSED):
                stats.credit_event = credit.PAUSED
        elif mode != credit.ACTIVE and results and not isinstance(results[0], BaseException):
            if await credit.transition(session, credit.ACTIVE) and mode == credit.PAUSED:
                stats.credit_event = credit.ACTIVE
        patterns = await spheres.builtin_patterns(session)
        for (post, _), result in zip(rows, results):
            post = await session.get(RawPost, post.id)
            if is_credit_error(result):
                stats.deferred += 1
                continue
            if isinstance(result, anthropic.AuthenticationError):
                raise RuntimeError("Claude API не принял ключ — проверь ANTHROPIC_API_KEY") from result
            if isinstance(result, (PermanentError, anthropic.BadRequestError)):
                log.warning("пост %s: %s", post.id, result)
                post.status, post.note = "error", str(result)[:500]
                post.normalized_at = utcnow()
                stats.errors += 1
                continue
            if isinstance(result, anthropic.APIError):
                # Сеть, лимиты, сбой сервера — попробуем в следующий раз
                log.warning("пост %s: временная ошибка API: %s", post.id, result)
                stats.deferred += 1
                continue
            if isinstance(result, BaseException):
                log.error("пост %s: неожиданная ошибка", post.id, exc_info=result)
                post.status, post.note = "error", f"{type(result).__name__}: {result}"[:500]
                post.normalized_at = utcnow()
                stats.errors += 1
                continue

            analysis, usage = result
            session.add_all(_vacancy_rows(post, analysis, patterns))
            post.status = analysis.post_type
            post.note = analysis.not_vacancy_reason
            post.model = settings.model
            post.input_tokens = usage.input_tokens
            post.output_tokens = usage.output_tokens
            post.cost_usd = cost(settings.model, usage)
            post.normalized_at = utcnow()
            stats.posts += 1
            stats.vacancies += len(analysis.vacancies)
            stats.cost_usd += post.cost_usd
            stats.by_type[analysis.post_type] = stats.by_type.get(analysis.post_type, 0) + 1
        await session.commit()
    return stats


async def pending_count(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).select_from(RawPost).where(RawPost.status == "new"))
