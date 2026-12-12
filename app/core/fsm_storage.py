"""Хранилище состояний aiogram в нашей базе: на Vercel память между вызовами не сохраняется."""

from collections.abc import Mapping
from typing import Any

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StorageKey
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.models import FsmState, utcnow


def _key(key: StorageKey) -> str:
    return ":".join(
        str(part)
        for part in (key.bot_id, key.chat_id, key.user_id, key.thread_id, key.business_connection_id, key.destiny)
    )


class DbStorage(BaseStorage):
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self.sessionmaker = sessionmaker

    async def _upsert(self, key: StorageKey, **values: Any) -> None:
        async with self.sessionmaker() as session:
            row = await session.get(FsmState, _key(key))
            state = values.get("state", row.state if row else None)
            data = values.get("data", row.data if row else {})
            # Пустая запись не нужна: убираем, чтобы таблица не росла
            if state is None and not data:
                if row is not None:
                    await session.delete(row)
                    await session.commit()
                return
            if row is None:
                row = FsmState(key=_key(key))
                session.add(row)
            row.state, row.data, row.updated_at = state, data, utcnow()
            await session.commit()

    async def set_state(self, key: StorageKey, state: str | State | None = None) -> None:
        value = state.state if isinstance(state, State) else state
        await self._upsert(key, state=value)

    async def get_state(self, key: StorageKey) -> str | None:
        async with self.sessionmaker() as session:
            row = await session.get(FsmState, _key(key))
            return row.state if row else None

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        await self._upsert(key, data=dict(data))

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        async with self.sessionmaker() as session:
            row = await session.get(FsmState, _key(key))
            return dict(row.data) if row and row.data else {}

    async def close(self) -> None:
        pass
