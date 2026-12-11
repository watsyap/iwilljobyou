import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///data/bot.db"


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
    )
