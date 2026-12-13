"""Business logic connecting the API's HTTP layer to Postgres and Temporal.

Temporal is the job queue (Phase 1c already decided self-hosted Temporal
for durable execution; reusing it here avoids standing up a second queue
— Redis/Celery — for the same job). Starting a run only submits the
workflow (`client.start_workflow`, not awaited) and returns; a run's
status/result is synced from Temporal lazily, the first time it's read
after the workflow could plausibly be done, rather than through a
separate poller process. That keeps this slice simple; a background
syncer is the natural next step if callers need push updates (webhooks,
SSE) instead of polling `GET /v1/runs/{id}`.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client, WorkflowExecutionStatus

from app.api.config import get_settings
from app.api.models import Run, RunStatus, SwarmDefinition
from app.api.schemas import CredentialIn, SwarmDefinitionCreate
from app.durable.workflows import (
    SwarmAgentConfig,
    SwarmWorkflow,
    SwarmWorkflowInput,
    SwarmWorkflowResult,
)

TASK_QUEUE = "swarmforge-swarm"


class NotFoundError(Exception):
    pass


async def create_swarm(
    session: AsyncSession, org_id: str, data: SwarmDefinitionCreate
) -> SwarmDefinition:
    now = datetime.now(timezone.utc)
    swarm = SwarmDefinition(
        org_id=org_id,
        name=data.name,
        description=data.description,
        agents=[agent.model_dump() for agent in data.agents],
        max_steps=data.max_steps,
        created_at=now,
        updated_at=now,
    )
    session.add(swarm)
    await session.commit()
    await session.refresh(swarm)
    return swarm


async def list_swarms(session: AsyncSession, org_id: str) -> list[SwarmDefinition]:
    result = await session.scalars(
        select(SwarmDefinition)
        .where(SwarmDefinition.org_id == org_id)
        .order_by(SwarmDefinition.created_at)
    )
    return list(result.all())


async def get_swarm(session: AsyncSession, org_id: str, swarm_id: str) -> SwarmDefinition:
    swarm = await session.get(SwarmDefinition, swarm_id)
    # Same 404 whether the swarm doesn't exist or belongs to another org —
    # never reveal that a resource exists in an org the caller can't see.
    if swarm is None or swarm.org_id != org_id:
        raise NotFoundError(f"no swarm definition with id {swarm_id!r}")
    return swarm


async def _temporal_client() -> Client:
    return await Client.connect(get_settings().temporal_address)


def _workflow_input(
    swarm: SwarmDefinition, task: str, credential: CredentialIn
) -> SwarmWorkflowInput:
    return SwarmWorkflowInput(
        task=task,
        agents=[SwarmAgentConfig(**agent) for agent in swarm.agents],
        credential_kind=credential.kind,
        api_key=credential.api_key,
        subscription_provider=credential.subscription_provider,
        access_token=credential.access_token,
        api_base=credential.api_base,
        max_steps=swarm.max_steps,
    )


async def start_run(
    session: AsyncSession, swarm: SwarmDefinition, task: str, credential: CredentialIn
) -> Run:
    now = datetime.now(timezone.utc)
    run = Run(
        org_id=swarm.org_id,
        swarm_id=swarm.id,
        task=task,
        status=RunStatus.pending,
        created_at=now,
        updated_at=now,
    )
    session.add(run)
    await session.commit()
    await session.refresh(run)

    client = await _temporal_client()
    workflow_id = f"swarmforge-run-{run.id}-{uuid.uuid4().hex[:8]}"
    await client.start_workflow(
        SwarmWorkflow.run,
        _workflow_input(swarm, task, credential),
        id=workflow_id,
        task_queue=TASK_QUEUE,
    )

    run.temporal_workflow_id = workflow_id
    run.status = RunStatus.running
    run.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(run)
    return run


async def list_runs_for_swarm(session: AsyncSession, org_id: str, swarm_id: str) -> list[Run]:
    result = await session.scalars(
        select(Run)
        .where(Run.swarm_id == swarm_id, Run.org_id == org_id)
        .order_by(Run.created_at)
    )
    return list(result.all())


async def get_run(session: AsyncSession, org_id: str, run_id: str) -> Run:
    run = await session.get(Run, run_id)
    if run is None or run.org_id != org_id:
        raise NotFoundError(f"no run with id {run_id!r}")
    if run.status in (RunStatus.pending, RunStatus.running) and run.temporal_workflow_id:
        await _sync_run_from_temporal(session, run)
    return run


async def _sync_run_from_temporal(session: AsyncSession, run: Run) -> None:
    assert run.temporal_workflow_id is not None
    client = await _temporal_client()
    # Without result_type, a handle obtained by workflow id alone (not
    # the typed one client.start_workflow returns) deserializes the
    # dataclass result as a plain dict instead of a SwarmWorkflowResult.
    handle = client.get_workflow_handle(
        run.temporal_workflow_id, result_type=SwarmWorkflowResult
    )
    description = await handle.describe()

    if description.status == WorkflowExecutionStatus.COMPLETED:
        workflow_result = await handle.result()
        run.result = workflow_result.result
        run.error = workflow_result.error
        run.status = RunStatus.failed if workflow_result.error else RunStatus.succeeded
        run.updated_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(run)
    elif description.status in (
        WorkflowExecutionStatus.FAILED,
        WorkflowExecutionStatus.TERMINATED,
        WorkflowExecutionStatus.CANCELED,
        WorkflowExecutionStatus.TIMED_OUT,
    ):
        run.status = RunStatus.failed
        run.error = f"workflow ended with status {description.status.name}"
        run.updated_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(run)
