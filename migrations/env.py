import asyncio

from alembic import context
from sqlalchemy.ext.asyncio import AsyncEngine

from app.api.config import get_settings
from app.api.db import Base, make_engine
from app.api.models import Run, SwarmDefinition  # noqa: F401 - registers models on Base.metadata
from app.integrations import models as _integration_models  # noqa: F401 - same, Phase 8
from app.security import models as _security_models  # noqa: F401 - same, Phase 5

config = context.config
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=get_settings().database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection) -> None:  # type: ignore[no-untyped-def]
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable: AsyncEngine = make_engine()
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
