"""Phase 5 audit log against a real Postgres: concurrent writers keep one
unbroken chain per org, and the migration's trigger makes the table
append-only. Skips without a reachable Postgres, like
tests/test_api_postgres_integration.py (CI provides one).
"""

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.security import audit
from tests.test_api_postgres_integration import postgres_session_factory  # noqa: F401

MIGRATION = Path(__file__).parent.parent / "migrations" / "versions" / "0005_security.py"


def _migration_trigger_sql() -> list[str]:
    """The SQL that migration 0005 runs on Postgres, captured by running
    its `upgrade()` against a stand-in `op` (the tables themselves come
    from the fixture's create_all).
    """
    statements: list[str] = []
    fake_op = SimpleNamespace(
        create_table=lambda *a, **k: None,
        create_index=lambda *a, **k: None,
        execute=statements.append,
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
    )
    spec = importlib.util.spec_from_file_location("migration_0005", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.op = fake_op
    module.upgrade()
    return statements


async def test_concurrent_writers_keep_one_chain(postgres_session_factory):  # noqa: F811
    await asyncio.gather(
        *(
            audit.record_event(
                org_id="org-pg",
                action=f"concurrent.{i}",
                session_factory=postgres_session_factory,
                raise_on_error=True,
            )
            for i in range(25)
        )
    )

    async with postgres_session_factory() as session:
        result = await audit.verify_chain(session, "org-pg")
    assert result.ok, result.reason
    assert result.head_seq == 25


async def test_audit_table_is_append_only(postgres_session_factory):  # noqa: F811
    async with postgres_session_factory() as session:
        await session.execute(
            text("DROP FUNCTION IF EXISTS swarmforge_audit_events_append_only() CASCADE")
        )
        for statement in _migration_trigger_sql():
            await session.execute(text(statement))
        await session.commit()

    await audit.record_event(
        org_id="org-pg", action="kept", session_factory=postgres_session_factory
    )

    for statement in (
        "UPDATE audit_events SET outcome = 'denied'",
        "DELETE FROM audit_events",
        "TRUNCATE audit_events",
    ):
        async with postgres_session_factory() as session:
            with pytest.raises(DBAPIError, match="append-only"):
                await session.execute(text(statement))
            await session.rollback()

    async with postgres_session_factory() as session:
        assert (await audit.verify_chain(session, "org-pg")).ok
        await session.execute(
            text("DROP FUNCTION IF EXISTS swarmforge_audit_events_append_only() CASCADE")
        )
        await session.commit()
