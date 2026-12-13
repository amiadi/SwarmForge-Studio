import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import db
from app.api.db import Base
from app.api.main import app


@pytest_asyncio.fixture
async def sqlite_session_factory():
    """An isolated in-memory SQLite database per test, wired up as the
    API's session factory. Fast, no external service required — this is
    for the API layer's own logic (routing, validation, status mapping),
    not for exercising Postgres-specific behavior.
    """
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    db._session_factory = factory
    db._engine = engine
    try:
        yield factory
    finally:
        await engine.dispose()
        db._session_factory = None
        db._engine = None


@pytest_asyncio.fixture
async def api_client(sqlite_session_factory):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
