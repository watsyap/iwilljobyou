from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool


class Base(DeclarativeBase):
    pass


def normalize_url(url: str) -> str:
    """Neon и Vercel отдают postgres://…?sslmode=require — переводим под asyncpg."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            url = "postgresql+asyncpg://" + url.removeprefix(prefix)
            break
    if url.startswith("postgresql+asyncpg://"):
        # asyncpg не понимает sslmode/channel_binding из строки; ssl включаем через connect_args
        base, _, query = url.partition("?")
        params = [p for p in query.split("&") if p and not p.startswith(("sslmode=", "channel_binding="))]
        url = base + ("?" + "&".join(params) if params else "")
    return url


def make_engine(url: str, serverless: bool = False, **kwargs) -> AsyncEngine:
    url = normalize_url(url)
    if url.startswith("postgresql+asyncpg://"):
        kwargs.setdefault("pool_pre_ping", True)
        connect_args = kwargs.setdefault("connect_args", {})
        host = make_url(url).host
        # Удалённая база (Neon) — только по TLS; локальная (сокет, localhost) — без него
        if host and host not in ("localhost", "127.0.0.1"):
            connect_args.setdefault("ssl", "require")
        # Pooler Neon (PgBouncer) не поддерживает подготовленные запросы asyncpg
        connect_args.setdefault("statement_cache_size", 0)
        if serverless:
            # Экземпляр функции может замёрзнуть между вызовами — не держим соединения
            kwargs["poolclass"] = NullPool
    engine = create_async_engine(url, **kwargs)
    if url.startswith("sqlite"):

        @event.listens_for(engine.sync_engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record) -> None:
            # WAL: боты и worker пишут в одну базу из разных процессов
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    return engine


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
