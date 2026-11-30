from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from genealogy_api.auth import document_access
from genealogy_api.config import Settings


class Database:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

    @classmethod
    def from_settings(cls, settings: Settings) -> "Database":
        return cls(
            create_async_engine(
                settings.database_url,
                pool_pre_ping=True,
                hide_parameters=True,
                connect_args={
                    "connect_timeout": 3,
                    "options": "-c statement_timeout=10000 "
                    + settings.database_url.query.get("options", ""),
                },
            )
        )

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        # Commits only on successful exit; rolls back errors and cancellation, then closes.
        async with self.sessions.begin() as session:
            yield session

    async def close(self) -> None:
        await self.engine.dispose()


async def get_session(
    request: Request, _access=Depends(document_access)
) -> AsyncIterator[AsyncSession]:
    # Future routes should use Depends(get_session, scope="function") so commit errors
    # are handled before the HTTP response is sent. No routes are added in A-01.2.
    async with request.state.database.transaction() as session:
        yield session
