import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///data/bot.db"
PERSONAL_HASH_PREFIX = "ADMIN_PASSWORD_HASH_"


def _split(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def database_url() -> str:
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


@dataclass(frozen=True)
class Config:
    seeker_token: str
    employer_token: str | None
    admin_ids: frozenset[int]
    admin_password_hash: str | None
    trial_days: int
    database_url: str
    tz: ZoneInfo
    admin_session_hours: int = 12
    max_login_attempts: int = 5
    lockout_minutes: int = 15
    # Как часто Vercel запускает фоновые задачи; 0 — работает локальный worker.py
    tick_interval_minutes: int = 0
    # Сколько вакансий в подборке после пробного периода; 0 — без ограничения (пока нет оплаты)
    digest_limit_after_trial: int = 0
    # Адаптаций CV в день на человека (админам — без лимита)
    cv_tailor_daily_limit: int = 3
    # Канал вакансий: @username или числовой id. None — публикация в канал выключена
    channel_id: str | None = None
    # Username бота соискателей — для кнопки «Откликнуться» в канале
    seeker_bot_username: str = "Iwillhireyoubot"
    # Сколько вакансий одновременно на модерации и в публикации у одного работодателя
    employer_active_limit: int = 5
    # Сколько дней вакансия работодателя висит в канале и подборках
    vacancy_days: int = 30

    @property
    def channel_url(self) -> str | None:
        """Ссылка на канал, если он публичный."""
        if self.channel_id and self.channel_id.startswith("@"):
            return f"https://t.me/{self.channel_id[1:]}"
        return None
    # Личные пароли: ADMIN_PASSWORD_HASH_<ID>. У кого личного нет — общий ADMIN_PASSWORD_HASH
    admin_password_hashes: dict[int, str] = field(default_factory=dict)

    def password_hash_for(self, user_id: int) -> str | None:
        return self.admin_password_hashes.get(user_id) or self.admin_password_hash


def _channel(value: str) -> str | None:
    """«t.me/jobs», «@jobs», «jobs» → «@jobs»; числовой id (-100…) оставляем как есть."""
    value = value.strip().removeprefix("https://").removeprefix("t.me/")
    if not value:
        return None
    if value.lstrip("-").isdigit():
        return value
    return "@" + value.lstrip("@")


def _personal_hashes() -> dict[int, str]:
    hashes = {}
    for key, value in os.environ.items():
        suffix = key.removeprefix(PERSONAL_HASH_PREFIX)
        if key.startswith(PERSONAL_HASH_PREFIX) and suffix.isdigit() and value:
            hashes[int(suffix)] = value
    return hashes


def load_config() -> Config:
    # TELEGRAM_BOT_TOKEN и OWNER_ID — имена из первой версии .env
    seeker_token = os.getenv("SEEKER_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
    if not seeker_token:
        raise RuntimeError("SEEKER_BOT_TOKEN не задан в .env")
    employer_token = os.getenv("EMPLOYER_BOT_TOKEN") or None
    if employer_token == seeker_token:
        raise RuntimeError("У ботов соискателей и работодателей должны быть разные токены")

    raw_ids = os.getenv("ADMIN_IDS") or os.getenv("OWNER_ID", "")
    return Config(
        seeker_token=seeker_token,
        employer_token=employer_token,
        admin_ids=frozenset(int(i) for i in _split(raw_ids)),
        admin_password_hash=os.getenv("ADMIN_PASSWORD_HASH") or None,
        trial_days=int(os.getenv("TRIAL_DAYS", "3")),
        database_url=database_url(),
        tz=ZoneInfo(os.getenv("TIMEZONE", "Europe/Moscow")),
        admin_password_hashes=_personal_hashes(),
        tick_interval_minutes=int(os.getenv("TICK_INTERVAL_MINUTES", "0")),
        digest_limit_after_trial=int(os.getenv("DIGEST_LIMIT_AFTER_TRIAL", "0")),
        cv_tailor_daily_limit=int(os.getenv("CV_TAILOR_DAILY_LIMIT", "3")),
        channel_id=_channel(os.getenv("CHANNEL_ID", "")),
        seeker_bot_username=os.getenv("SEEKER_BOT_USERNAME", "Iwillhireyoubot").lstrip("@"),
        employer_active_limit=int(os.getenv("EMPLOYER_ACTIVE_LIMIT", "5")),
        vacancy_days=int(os.getenv("VACANCY_DAYS", "30")),
    )
