from app.sources.ats import (
    GreenhouseAdapter,
    LeverAdapter,
    OracleHCMAdapter,
    RemotiveAdapter,
    SmartRecruitersAdapter,
    WorkableAdapter,
)
from app.sources.base import Adapter, SourceError
from app.sources.hh import HHAdapter
from app.sources.jsonld import JsonLdSiteAdapter
from app.sources.rss import RSSAdapter
from app.sources.sites.jobs_ge import JobsGeAdapter
from app.sources.telegram import TelegramAdapter
from app.sources.threads import ThreadsAdapter

ADAPTERS: dict[str, Adapter] = {
    adapter.kind: adapter
    for adapter in (
        HHAdapter(),
        RSSAdapter(),
        TelegramAdapter(),
        ThreadsAdapter(),
        RemotiveAdapter(),
        GreenhouseAdapter(),
        LeverAdapter(),
        SmartRecruitersAdapter(),
        WorkableAdapter(),
        OracleHCMAdapter(),
        JsonLdSiteAdapter(),
        JobsGeAdapter(),
    )
}


def get_adapter(kind: str) -> Adapter:
    try:
        return ADAPTERS[kind]
    except KeyError:
        raise SourceError(f"Источники типа {kind!r} пока не поддерживаются") from None
