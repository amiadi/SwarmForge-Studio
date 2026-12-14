"""Async SQLAlchemy engine/session setup for the API's metadata store.

This database holds swarm definitions and run records — never an LLM
credential (see `app/api/config.py`'s docstring). A run's `api_key` or
`api_base` lives only in the request that starts it and the
`SwarmWorkflowInput` handed to Temporal; nothing here persists it.
"""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.api.config import get_settings
from app.observability import instrument_sqlalchemy


class Base(DeclarativeBase):
    pass


def make_engine(database_url: str | None = None) -> AsyncEngine:
    engine = create_async_engine(database_url or get_settings().database_url)
    # Database spans when tracing is on (statements only, never values).
    instrument_sqlalchemy(engine)
    return engine


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def configure(database_url: str | None = None) -> None:
    """(Re)configures the module-level engine/session factory.

    Called once at API startup with the real database, and by tests to
    point at a throwaway one instead.
    """
    global _engine, _session_factory
    _engine = make_engine(database_url)
    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    if _session_factory is None:
        configure()
    assert _session_factory is not None
    async with _session_factory() as session:
        yield session


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """For a handler that needs its own session later — a background
    task outliving the request, e.g. the Slack webhook's deferred
    run-and-post (see app/api/routers/webhooks.py) — not one scoped to
    this request like `get_session`'s.
    """
    if _session_factory is None:
        configure()
    assert _session_factory is not None
    return _session_factory
