"""Integration test against a real Postgres (docker-compose.api.yml), not
SQLite — proves the ORM mapping (JSON columns, the RunStatus enum, the
swarm_definitions/runs foreign key) actually works against the real
database engine this app ships for, not just SQLite's looser typing.

Skips if that Postgres isn't reachable, e.g. when
`docker compose -f docker-compose.api.yml up -d` hasn't been run, or in
an environment with no Docker — CI provides one as a service container
(see .github/workflows/ci.yml) so it isn't skipped there.
"""

import os
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import db, service
from app.api.db import Base
from app.api.models import Run, RunStatus
from app.api.schemas import AgentConfigIn, SwarmDefinitionCreate

DATABASE_URL = os.environ.get(
    "SWARMFORGE_TEST_DATABASE_URL",
    "postgresql+asyncpg://swarmforge:swarmforge@localhost:5433/swarmforge",
)


async def _postgres_reachable() -> bool:
    try:
        engine = create_async_engine(DATABASE_URL)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        await engine.dispose()
        return True
    except Exception:
        return False


@pytest_asyncio.fixture
async def postgres_session_factory():
    if not await _postgres_reachable():
        pytest.skip(f"no Postgres reachable at {DATABASE_URL}; see docker-compose.api.yml")

    engine = create_async_engine(DATABASE_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    db._session_factory = factory
    db._engine = engine
    try:
        yield factory
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()
        db._session_factory = None
        db._engine = None


async def test_create_and_fetch_swarm_against_real_postgres(postgres_session_factory):
    async with postgres_session_factory() as session:
        swarm = await service.create_swarm(
            session,
            "org-pg-test",
            SwarmDefinitionCreate(
                name="pg-swarm",
                agents=[AgentConfigIn(name="planner", model="m", system_prompt="s")],
            ),
        )
        assert swarm.id

    async with postgres_session_factory() as session:
        fetched = await service.get_swarm(session, "org-pg-test", swarm.id)
        assert fetched.name == "pg-swarm"
        assert fetched.agents == [
            {
                "name": "planner",
                "model": "m",
                "system_prompt": "s",
                "tool_names": [],
                "max_tool_rounds": 5,
                "router_name": None,
            }
        ]


async def test_run_status_enum_round_trips_through_real_postgres(postgres_session_factory):
    async with postgres_session_factory() as session:
        swarm = await service.create_swarm(
            session,
            "org-pg-test",
            SwarmDefinitionCreate(
                name="pg-run-swarm",
                agents=[AgentConfigIn(name="planner", model="m", system_prompt="s")],
            ),
        )

    async with postgres_session_factory() as session:
        run = Run(
            org_id="org-pg-test",
            swarm_id=swarm.id,
            task="t",
            status=RunStatus.succeeded,
            result="ok",
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        session.add(run)
        await session.commit()
        await session.refresh(run)
        run_id = run.id

    async with postgres_session_factory() as session:
        fetched = await session.get(Run, run_id)
        assert fetched is not None
        assert fetched.status == RunStatus.succeeded
        assert fetched.result == "ok"


async def test_swarm_paging_and_count_against_real_postgres(postgres_session_factory):
    async with postgres_session_factory() as session:
        for i in range(4):
            await service.create_swarm(
                session,
                "org-pg-test",
                SwarmDefinitionCreate(
                    name=f"pg-page-{i}",
                    agents=[AgentConfigIn(name="planner", model="m", system_prompt="s")],
                ),
            )
        # Another org's rows must count toward neither the page nor the total.
        await service.create_swarm(
            session,
            "org-pg-other",
            SwarmDefinitionCreate(
                name="other-org",
                agents=[AgentConfigIn(name="planner", model="m", system_prompt="s")],
            ),
        )

    async with postgres_session_factory() as session:
        assert await service.count_swarms(session, "org-pg-test") == 4
        first = await service.list_swarms(session, "org-pg-test", limit=3)
        second = await service.list_swarms(session, "org-pg-test", limit=3, offset=3)
        assert len(first) == 3
        assert len(second) == 1
        assert {s.id for s in first}.isdisjoint({s.id for s in second})


async def test_concurrent_run_syncs_notify_once_against_real_postgres(postgres_session_factory):
    """The conditional "finish only if still pending/running" UPDATE in
    app/api/service.py relies on the driver's rowcount — check it against
    asyncpg, not just SQLite.
    """
    from unittest.mock import AsyncMock, MagicMock, patch

    from temporalio.client import WorkflowExecutionStatus

    from app.durable.workflows import SwarmWorkflowResult

    async with postgres_session_factory() as session:
        swarm = await service.create_swarm(
            session,
            "org-pg-test",
            SwarmDefinitionCreate(
                name="pg-race-swarm",
                agents=[AgentConfigIn(name="planner", model="m", system_prompt="s")],
            ),
        )
        run = Run(
            org_id="org-pg-test",
            swarm_id=swarm.id,
            task="t",
            status=RunStatus.running,
            temporal_workflow_id="wf-1",
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        session.add(run)
        await session.commit()
        run_id = run.id

    handle = AsyncMock()
    handle.describe = AsyncMock(return_value=MagicMock(status=WorkflowExecutionStatus.COMPLETED))
    handle.result = AsyncMock(return_value=SwarmWorkflowResult(result="done"))
    client = MagicMock()
    client.get_workflow_handle = MagicMock(return_value=handle)

    with (
        patch.object(service, "_temporal_client", AsyncMock(return_value=client)),
        patch.object(service, "_notify_outbound_webhooks", AsyncMock()) as notify,
    ):
        async with postgres_session_factory() as first, postgres_session_factory() as second:
            run_a = await first.get(Run, run_id)
            run_b = await second.get(Run, run_id)
            await service._sync_run_from_temporal(first, run_a)
            await service._sync_run_from_temporal(second, run_b)

    assert notify.await_count == 1
    assert run_b.status == RunStatus.succeeded


async def test_run_events_are_written_in_order_and_listed_by_org_against_real_postgres(
    postgres_session_factory,
):
    from app.durable.run_events import RunEventRecorder

    async with postgres_session_factory() as session:
        swarm = await service.create_swarm(
            session,
            "org-pg-test",
            SwarmDefinitionCreate(
                name="pg-events-swarm",
                agents=[AgentConfigIn(name="planner", model="m", system_prompt="s")],
            ),
        )
        run = Run(
            org_id="org-pg-test",
            swarm_id=swarm.id,
            task="t",
            status=RunStatus.running,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        session.add(run)
        await session.commit()
        run_id = run.id

    async with RunEventRecorder(run_id, "org-pg-test", "planner", step=1) as recorder:
        for n in range(20):
            recorder.emit("tool_call", {"n": n})

    async with postgres_session_factory() as session:
        events = await service.list_run_events(session, "org-pg-test", run_id)
        assert [e.data["n"] for e in events] == list(range(20))
        assert await service.list_run_events(session, "org-other", run_id) == []
        later = await service.list_run_events(session, "org-pg-test", run_id, after=events[9].id)
        assert [e.data["n"] for e in later] == list(range(10, 20))


async def test_org_wide_run_list_search_and_cancelled_against_real_postgres(
    postgres_session_factory,
):
    """The web interface's runs list (GET /v1/runs): text search with
    `%` and `_` taken as text, the `cancelled` status, newest first."""
    async with postgres_session_factory() as session:
        swarm = await service.create_swarm(
            session,
            "org-pg-runs",
            SwarmDefinitionCreate(
                name="pg-runs-swarm",
                agents=[AgentConfigIn(name="planner", model="m", system_prompt="s")],
            ),
        )
        base = datetime.now(timezone.utc)
        for i, (task, status) in enumerate(
            [("plain task", RunStatus.succeeded), ("50% done_now", RunStatus.cancelled)]
        ):
            session.add(
                Run(
                    org_id="org-pg-runs",
                    swarm_id=swarm.id,
                    task=task,
                    status=status,
                    started_by="u1",
                    created_at=base.replace(microsecond=i),
                    updated_at=base,
                )
            )
        await session.commit()

    async with postgres_session_factory() as session:
        newest_first = await service.list_runs(session, "org-pg-runs")
        assert [r.task for r in newest_first] == ["50% done_now", "plain task"]
        found = await service.list_runs(session, "org-pg-runs", search="0% DONE_")
        assert [r.task for r in found] == ["50% done_now"]
        assert await service.list_runs(session, "org-pg-runs", search="5_%") == []
        cancelled = await service.list_runs(session, "org-pg-runs", status=RunStatus.cancelled)
        assert len(cancelled) == 1
        assert await service.count_runs(session, "org-pg-runs", started_by="u1") == 2
