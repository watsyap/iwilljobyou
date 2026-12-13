import enum
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import false

from app.core.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Время в UTC. SQLite теряет часовой пояс, поэтому храним без него и возвращаем с UTC."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc)


class BotKind(str, enum.Enum):
    SEEKER = "seeker"
    EMPLOYER = "employer"


class UserMixin:
    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    username: Mapped[str | None] = mapped_column(String(64))
    full_name: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    blocked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    blocked_by: Mapped[int | None] = mapped_column(BigInteger)
    # Удаление стирает личные данные, но строка остаётся: иначе пробный период выдавался бы заново
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    @property
    def is_blocked(self) -> bool:
        return self.blocked_at is not None


class Seeker(UserMixin, Base):
    __tablename__ = "seekers"

    trial_until: Mapped[datetime] = mapped_column(UTCDateTime)
    email: Mapped[str | None] = mapped_column(String(256))
    # Контакт для работодателей; может отличаться от ника, с которого человек пишет боту
    contact_telegram: Mapped[str | None] = mapped_column(String(64))
    # Телефон +79991234567 и мессенджеры на нём (whatsapp, max, viber); другие контакты — [{"label", "value"}]
    phone: Mapped[str | None] = mapped_column(String(20))
    phone_apps: Mapped[list[str] | None] = mapped_column(JSON, default=list)
    other_contacts: Mapped[list[dict] | None] = mapped_column(JSON, default=list)

    # Фильтры вакансий. Пустой список или None — «любой»
    categories: Mapped[list[str] | None] = mapped_column(JSON, default=list)
    work_formats: Mapped[list[str] | None] = mapped_column(JSON, default=list)  # старый фильтр, не используется
    # График: shift (посменно), rotation (вахта), daily (ежедневно)
    schedules: Mapped[list[str] | None] = mapped_column(JSON, default=list)
    city: Mapped[str | None] = mapped_column(String(128))
    salary_min: Mapped[int | None] = mapped_column(Integer)
    salary_currency: Mapped[str | None] = mapped_column(String(8))
    seniorities: Mapped[list[str] | None] = mapped_column(JSON, default=list)
    keywords: Mapped[list[str] | None] = mapped_column(JSON, default=list)
    # Сферы (id из spheres) и должности [{"title", "terms"}]; categories — старый фильтр, больше не используется
    spheres: Mapped[list[int] | None] = mapped_column(JSON, default=list)
    positions: Mapped[list[dict] | None] = mapped_column(JSON, default=list)
    # Проверки своих сфер и должностей через Claude за день (дата ГГГГ-ММ-ДД) — лимит от перебора
    ai_checks_date: Mapped[str | None] = mapped_column(String(10))
    ai_checks_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Час ежедневной подборки по часовому поясу сервиса; None — подборка выключена
    digest_hour: Mapped[int | None] = mapped_column(Integer, default=10, server_default="10")
    last_digest_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Когда человек прошёл или пропустил анкету фильтров; None — предложить при /start
    onboarded_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Employer(UserMixin, Base):
    __tablename__ = "employers"

    org_type: Mapped[str | None] = mapped_column(String(16))  # agency | employer
    company: Mapped[str | None] = mapped_column(String(256))
    contact_name: Mapped[str | None] = mapped_column(String(256))
    # Как связаться: телефон, email или Telegram — как написал человек
    contact: Mapped[str | None] = mapped_column(String(256))
    website: Mapped[str | None] = mapped_column(String(512))
    # Когда заполнен профиль компании; None — регистрация не пройдена
    registered_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


UserModel = type[Seeker] | type[Employer]

MODEL_BY_KIND: dict[BotKind, UserModel] = {
    BotKind.SEEKER: Seeker,
    BotKind.EMPLOYER: Employer,
}


class AdminSession(Base):
    __tablename__ = "admin_sessions"

    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    bot_kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Task(Base):
    """Очередь задач для worker: сбор источников, AI-адаптация CV и т. п."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class KV(Base):
    __tablename__ = "kv"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Source(Base):
    """Подключённый источник вакансий: поиск hh.ru, RSS-лента, Telegram-канал."""

    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # hh | rss | telegram
    title: Mapped[str] = mapped_column(String(256))
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Чужие вакансии по умолчанию идут только в подборки со ссылкой на оригинал
    publish_to_channel: Mapped[bool] = mapped_column(Boolean, default=False)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=60)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_ok_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_new: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    # Источник из каталога sources/catalog.json; добавленные из админки — без ключа
    catalog_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    experimental: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Результат диагностики: untested | ok | empty | error | blocked | needs_config
    health: Mapped[str] = mapped_column(String(16), default="untested", server_default="untested")
    health_note: Mapped[str | None] = mapped_column(Text)
    health_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class RawPost(Base):
    """Пост или вакансия как пришли из источника, до разбора."""

    __tablename__ = "raw_posts"
    __table_args__ = (UniqueConstraint("source_id", "external_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    external_id: Mapped[str] = mapped_column(String(256))
    url: Mapped[str | None] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    posted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    collected_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # new → vacancy | digest | not_vacancy | error | skipped_old
    status: Mapped[str] = mapped_column(String(16), default="new", index=True)
    note: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(64))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[float | None] = mapped_column(Float)
    normalized_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)


class Vacancy(Base):
    """Карточка вакансии: из поста источника (raw_post_id) или от работодателя (employer_id)."""

    __tablename__ = "vacancies"
    __table_args__ = (UniqueConstraint("raw_post_id", "idx"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    raw_post_id: Mapped[int | None] = mapped_column(ForeignKey("raw_posts.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer, default=0)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    employer_id: Mapped[int | None] = mapped_column(ForeignKey("employers.tg_id", ondelete="CASCADE"), index=True)
    # Вакансии из источников сразу published. От работодателя: draft → pending → published | rejected;
    # published → closed (закрыл работодатель) | expired (истёк срок)
    status: Mapped[str] = mapped_column(String(16), default="published", server_default="published", index=True)
    original_text: Mapped[str | None] = mapped_column(Text)
    reject_reason: Mapped[str | None] = mapped_column(Text)
    moderated_by: Mapped[int | None] = mapped_column(BigInteger)
    channel_message_id: Mapped[int | None] = mapped_column(BigInteger)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    url: Mapped[str | None] = mapped_column(Text)
    posted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    title: Mapped[str] = mapped_column(String(512))
    category: Mapped[str] = mapped_column(String(32), index=True)
    seniority: Mapped[str] = mapped_column(String(16))
    company: Mapped[str | None] = mapped_column(String(256))
    country: Mapped[str | None] = mapped_column(String(128))
    city: Mapped[str | None] = mapped_column(String(128))
    # Страна (ISO), работа на судне и виза → geo_ok: показывать ли соискателям (app/pipeline/geo.py).
    # geo_ok NULL — вакансия ещё не классифицирована (python -m app.tools.geo classify)
    country_code: Mapped[str | None] = mapped_column(String(2))
    on_ship: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    visa: Mapped[str] = mapped_column(String(20), default="unknown", server_default="unknown")
    geo_ok: Mapped[bool | None] = mapped_column(Boolean, index=True)
    # Сфера: у вакансий работодателя — выбранная им, у остальных — по названию (app/seeker/spheres.py)
    sphere_id: Mapped[int | None] = mapped_column(ForeignKey("spheres.id", ondelete="SET NULL"), index=True)
    work_format: Mapped[str] = mapped_column(String(16))
    schedule: Mapped[str] = mapped_column(String(16), default="unknown", server_default="unknown")
    geo_restrictions: Mapped[str | None] = mapped_column(Text)
    employment_type: Mapped[str] = mapped_column(String(16))
    salary_min: Mapped[int | None] = mapped_column(Integer)
    salary_max: Mapped[int | None] = mapped_column(Integer)
    salary_currency: Mapped[str | None] = mapped_column(String(8))
    salary_period: Mapped[str] = mapped_column(String(16))
    experience_years_min: Mapped[float | None] = mapped_column(Float)
    skills: Mapped[list[str]] = mapped_column(JSON, default=list)
    responsibilities: Mapped[str | None] = mapped_column(Text)
    requirements: Mapped[str | None] = mapped_column(Text)
    perks: Mapped[str | None] = mapped_column(Text)
    emails: Mapped[list[str]] = mapped_column(JSON, default=list)
    telegram_contacts: Mapped[list[str]] = mapped_column(JSON, default=list)
    apply_urls: Mapped[list[str]] = mapped_column(JSON, default=list)
    apply_method: Mapped[str] = mapped_column(String(16))
    summary: Mapped[str] = mapped_column(Text)

    # Дубль: id первой карточки той же вакансии. В подборки идут только карточки без него
    duplicate_of: Mapped[int | None] = mapped_column(
        ForeignKey("vacancies.id", ondelete="SET NULL"), index=True
    )
    dedup_checked: Mapped[bool] = mapped_column(Boolean, default=False, index=True)


class CVFile(Base):
    """Загруженное CV. Файл лежит в Telegram (file_id), старые версии остаются в истории."""

    __tablename__ = "cv_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    seeker_id: Mapped[int] = mapped_column(ForeignKey("seekers.tg_id", ondelete="CASCADE"), index=True)
    file_id: Mapped[str] = mapped_column(String(256))
    file_unique_id: Mapped[str] = mapped_column(String(128))
    file_name: Mapped[str | None] = mapped_column(String(256))
    mime_type: Mapped[str | None] = mapped_column(String(128))
    file_size: Mapped[int | None] = mapped_column(Integer)
    uploaded_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    # Структурированное резюме, извлечённое Claude из файла: распознаём один раз на файл
    profile: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class Application(Base):
    """Отклик соискателя. Название и ссылка копируются: вакансия может исчезнуть вместе с источником."""

    __tablename__ = "applications"
    __table_args__ = (UniqueConstraint("seeker_id", "vacancy_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    seeker_id: Mapped[int] = mapped_column(ForeignKey("seekers.tg_id", ondelete="CASCADE"), index=True)
    vacancy_id: Mapped[int | None] = mapped_column(ForeignKey("vacancies.id", ondelete="SET NULL"), index=True)
    title: Mapped[str] = mapped_column(String(512))
    company: Mapped[str | None] = mapped_column(String(256))
    url: Mapped[str | None] = mapped_column(Text)
    cv_file_id: Mapped[int | None] = mapped_column(ForeignKey("cv_files.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16), default="applied")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


class FsmState(Base):
    """Состояние диалога aiogram (FSM). В serverless память между вызовами не живёт."""

    __tablename__ = "fsm_states"

    key: Mapped[str] = mapped_column(String(256), primary_key=True)
    state: Mapped[str | None] = mapped_column(String(256))
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Delivery(Base):
    """Вакансия, отправленная соискателю в подборке: повторно её не пришлём."""

    __tablename__ = "deliveries"
    __table_args__ = (UniqueConstraint("seeker_id", "vacancy_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    seeker_id: Mapped[int] = mapped_column(ForeignKey("seekers.tg_id", ondelete="CASCADE"), index=True)
    vacancy_id: Mapped[int] = mapped_column(ForeignKey("vacancies.id", ondelete="CASCADE"), index=True)
    sent_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Sphere(Base):
    """Сфера работы для фильтра соискателя и вакансий работодателя.

    Встроенные — из config/spheres.json (key), свои добавляют соискатели (key пустой).
    positions: [{"title": "Повар", "terms": ["повар", "cook", "chef"]}] — термины ищутся в названии вакансии.
    """

    __tablename__ = "spheres"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str | None] = mapped_column(String(32), unique=True)
    title: Mapped[str] = mapped_column(String(128), unique=True)
    positions: Mapped[list[dict]] = mapped_column(JSON, default=list)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class AiJob(Base):
    """Адаптация CV и письма под вакансию. По этим записям считаются дневной лимит и расход."""

    __tablename__ = "ai_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    seeker_id: Mapped[int] = mapped_column(ForeignKey("seekers.tg_id", ondelete="CASCADE"), index=True)
    vacancy_id: Mapped[int | None] = mapped_column(ForeignKey("vacancies.id", ondelete="SET NULL"))
    cv_file_id: Mapped[int | None] = mapped_column(ForeignKey("cv_files.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(32), default="tailor_cv")
    # pending → running → done | failed
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    model: Mapped[str | None] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
