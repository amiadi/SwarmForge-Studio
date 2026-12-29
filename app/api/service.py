"""Business logic connecting the API's HTTP layer to Postgres and Temporal.

Temporal is the job queue (Phase 1c already decided self-hosted Temporal
for durable execution; reusing it here avoids standing up a second queue
— Redis/Celery — for the same job). Starting a run only submits the
workflow (`client.start_workflow`, not awaited) and returns; a run's
status/result is synced from Temporal lazily, the first time it's read
after the workflow could plausibly be done, rather than through a
separate poller process. That keeps this slice simple. Callers that want
push updates instead of polling `GET /v1/runs/{id}` can hold open
`GET /v1/runs/{id}/events` (Server-Sent Events, app/api/routers/runs.py),
which does that same lazy sync on a short interval for as long as it's
open. Moving a run to its final status is a conditional UPDATE (only from
pending/running), so when several readers sync the same run at once —
an SSE stream and a GET, or two API replicas — exactly one of them wins
and fires the outbound webhooks; the rest just read the result.
"""

import json
import logging
import uuid
from collections.abc import Collection
from datetime import datetime, timezone
from typing import Any, cast

from sqlalchemy import CursorResult, Select, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from app.api import model_credentials
from app.api.config import get_settings
from app.api.models import (
    Connection,
    ConnectionKind,
    ModelCredential,
    Run,
    RunEvent,
    RunStatus,
    RunUsage,
    SwarmDefinition,
)
from app.api.schemas import (
    DEFAULT_TURN_TIMEOUT_SECONDS,
    ConnectionCreate,
    CredentialIn,
    RunEventRead,
    RunUsageRead,
    SwarmDefinitionCreate,
    SwarmDefinitionUpdate,
)
from app.api.secrets import decrypt_secret, encrypt_secret
from app.connectors import deliver_webhook, generate_webhook_token, hash_webhook_token
from app.durable.codec import data_converter
from app.durable.run_events import decode_payload
from app.durable.workflows import (
    SwarmAgentConfig,
    SwarmWorkflow,
    SwarmWorkflowInput,
    SwarmWorkflowResult,
)
from app.observability import temporal_interceptors
from app.observability.metrics import RUNS_FINISHED, RUNS_STARTED
from app.security import tool_policy_store

logger = logging.getLogger(__name__)

TASK_QUEUE = "swarmforge-swarm"


class NotFoundError(Exception):
    pass


class NotEntitledError(Exception):
    """Raised when a request asks for something the org isn't entitled
    to — e.g. `kind="platform"` credentials for an org other than the
    one designated in `SWARMFORGE_UNLIMITED_ORG_ID`.
    """


class SwarmNameTakenError(Exception):
    """Another swarm in the same org already has this name."""


class RunStillActiveError(Exception):
    """A swarm can't be deleted while one of its runs is still going."""


class RunNotActiveError(Exception):
    """Only a pending or running run can be stopped."""


class SwarmVersionConflict(Exception):
    """The swarm changed since the version the caller last read."""

    def __init__(self, current_version: int):
        self.current_version = current_version
        super().__init__(
            f"the swarm was changed since you read it; it's now at version {current_version}"
        )


class ToolPolicyRefused(NotEntitledError, ValueError):
    """A swarm asks for tools its org's tool policy doesn't allow (Phase
    5, app/security/tool_policy.py). A `NotEntitledError` (403 from the
    user-facing routes) and a `ValueError` (a refused webhook-triggered
    run is reported like any other bad request there).
    """

    def __init__(self, refusals: list[str]):
        self.refusals = refusals
        super().__init__("; ".join(refusals))


class TurnTimeoutTooLong(ValueError):
    """A swarm's `turn_timeout_seconds` is over the installation's maximum."""

    def __init__(self, maximum: int) -> None:
        super().__init__(
            f"turn_timeout_seconds can be at most {maximum} on this installation "
            "(a system administrator sets SWARMFORGE_MAX_TURN_TIMEOUT_SECONDS)"
        )


def _turn_timeout(data: SwarmDefinitionCreate | SwarmDefinitionUpdate) -> int:
    """The turn time a swarm is saved with. The default gives way to a
    lower maximum; a value somebody sent is checked, never changed."""
    if data.turn_timeout_seconds is None or "turn_timeout_seconds" not in data.model_fields_set:
        return min(DEFAULT_TURN_TIMEOUT_SECONDS, get_settings().max_turn_timeout_seconds)
    return data.turn_timeout_seconds


def _check_turn_timeout(seconds: int) -> None:
    maximum = get_settings().max_turn_timeout_seconds
    if seconds > maximum:
        raise TurnTimeoutTooLong(maximum)


async def create_swarm(
    session: AsyncSession,
    org_id: str,
    data: SwarmDefinitionCreate,
    *,
    created_by: str | None = None,
    visibility: str = "private",
    org_level: str = "view",
    owner_team_id: str | None = None,
) -> SwarmDefinition:
    """A new swarm. Its creator becomes its sponsor, which makes them its
    owner (app/api/access.py); it's private unless `visibility` says
    otherwise."""
    agents = [agent.model_dump() for agent in data.agents]
    refusals = tool_policy_store.refusals_for_agents(
        await tool_policy_store.get_policy(session, org_id), agents
    )
    if refusals:
        raise ToolPolicyRefused(refusals)
    turn_timeout = _turn_timeout(data)
    _check_turn_timeout(turn_timeout)
    now = datetime.now(timezone.utc)
    swarm = SwarmDefinition(
        org_id=org_id,
        name=data.name,
        description=data.description,
        agents=agents,
        max_steps=data.max_steps,
        turn_timeout_seconds=turn_timeout,
        version=1,
        visibility=visibility,
        org_level=org_level,
        owner_team_id=owner_team_id,
        sponsor_id=created_by,
        created_at=now,
        updated_at=now,
    )
    session.add(swarm)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise SwarmNameTakenError(f"a swarm named {data.name!r} already exists") from exc
    await session.refresh(swarm)
    return swarm


async def update_swarm(
    session: AsyncSession,
    org_id: str,
    swarm_id: str,
    data: SwarmDefinitionCreate | SwarmDefinitionUpdate,
    expected_version: int | None = None,
) -> tuple[SwarmDefinition, list[str]]:
    """Changes a swarm: every field for a `SwarmDefinitionCreate` (PUT),
    only the fields sent for a `SwarmDefinitionUpdate` (PATCH). Returns
    the swarm and the names of the fields that actually changed; when
    nothing changed, the version stays as it was.

    Runs already going keep the agents they started with (they carry a
    copy in their workflow input); the next run uses the change. The
    org's tool policy is checked against the new agents just like at
    creation. With `expected_version`, the edit only goes through if the
    swarm is still at that version (`SwarmVersionConflict` otherwise),
    so two people editing at once can't silently overwrite each other.
    """
    swarm = await get_swarm(session, org_id, swarm_id)
    if expected_version is not None and swarm.version != expected_version:
        raise SwarmVersionConflict(swarm.version)

    fields = (
        data.model_fields_set
        | {"name", "description", "agents", "max_steps", "turn_timeout_seconds"}
        if isinstance(data, SwarmDefinitionCreate)
        else data.model_fields_set
    )
    new_values: dict = {}
    if "name" in fields:
        new_values["name"] = data.name
    if "description" in fields:
        new_values["description"] = data.description
    if "agents" in fields and data.agents is not None:
        new_values["agents"] = [agent.model_dump() for agent in data.agents]
    if "max_steps" in fields:
        new_values["max_steps"] = data.max_steps
    if "turn_timeout_seconds" in fields:
        new_values["turn_timeout_seconds"] = _turn_timeout(data)
    changed = sorted(k for k, v in new_values.items() if getattr(swarm, k) != v)
    if not changed:
        return swarm, []

    # Only a changed value: a swarm saved before the maximum was lowered
    # can still be edited (its runs use the maximum, see _workflow_input).
    if "turn_timeout_seconds" in changed:
        _check_turn_timeout(new_values["turn_timeout_seconds"])
    if "agents" in changed:
        refusals = tool_policy_store.refusals_for_agents(
            await tool_policy_store.get_policy(session, org_id), new_values["agents"]
        )
        if refusals:
            raise ToolPolicyRefused(refusals)

    loaded_version = swarm.version
    new_name = new_values.get("name", swarm.name)
    try:
        outcome = await session.execute(
            update(SwarmDefinition)
            .where(
                SwarmDefinition.id == swarm.id,
                SwarmDefinition.org_id == org_id,
                SwarmDefinition.version == loaded_version,
            )
            .values(
                **{k: new_values[k] for k in changed},
                version=loaded_version + 1,
                updated_at=datetime.now(timezone.utc),
            )
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise SwarmNameTakenError(f"a swarm named {new_name!r} already exists") from exc
    await session.refresh(swarm)
    if cast(CursorResult, outcome).rowcount != 1:
        # Someone else's edit landed between our read and our write.
        raise SwarmVersionConflict(swarm.version)
    return swarm, changed


async def list_swarms(
    session: AsyncSession,
    org_id: str,
    limit: int | None = None,
    offset: int = 0,
    ids: Collection[str] | None = None,
) -> list[SwarmDefinition]:
    """The org's swarms; with `ids`, only those (the ones the caller may
    see, app/api/access.py)."""
    if ids is not None and not ids:
        return []
    query = select(SwarmDefinition).where(SwarmDefinition.org_id == org_id)
    if ids is not None:
        query = query.where(SwarmDefinition.id.in_(list(ids)))
    # Ordered by (created_at, id), not created_at alone, so paging stays
    # stable when two rows share a timestamp.
    result = await session.scalars(
        query.order_by(SwarmDefinition.created_at, SwarmDefinition.id).limit(limit).offset(offset)
    )
    return list(result.all())


async def count_swarms(
    session: AsyncSession, org_id: str, ids: Collection[str] | None = None
) -> int:
    if ids is not None and not ids:
        return 0
    query = (
        select(func.count()).select_from(SwarmDefinition).where(SwarmDefinition.org_id == org_id)
    )
    if ids is not None:
        query = query.where(SwarmDefinition.id.in_(list(ids)))
    total = await session.scalar(query)
    return int(total or 0)


async def get_swarm(session: AsyncSession, org_id: str, swarm_id: str) -> SwarmDefinition:
    swarm = await session.get(SwarmDefinition, swarm_id)
    # Same 404 whether the swarm doesn't exist or belongs to another org —
    # never reveal that a resource exists in an org the caller can't see.
    if swarm is None or swarm.org_id != org_id:
        raise NotFoundError(f"no swarm definition with id {swarm_id!r}")
    return swarm


async def _temporal_client() -> Client:
    # With tracing on, the run's trace continues into the workflow and
    # its activities on the worker (app/observability/telemetry.py).
    # Payloads are encrypted on the way in and out (app/durable/codec.py),
    # so a run's task, results and any inline credential aren't readable
    # in Temporal's history or UI.
    return await Client.connect(
        get_settings().temporal_address,
        interceptors=temporal_interceptors(),
        data_converter=data_converter(),
    )


def _resolve_credential(org_id: str, credential: CredentialIn) -> CredentialIn:
    """Translates a `kind="platform"` credential into a real `api_key`
    one, using the platform's own key — only for the designated
    unlimited org (`SWARMFORGE_UNLIMITED_ORG_ID`). Every other kind
    passes through unchanged; Temporal/the workflow never need to know
    "platform" is a concept.
    """
    if credential.kind != "platform":
        return credential
    assert credential.provider is not None  # enforced by CredentialIn's validator
    platform_key = get_settings().platform_api_key_for(org_id, credential.provider)
    if platform_key is None:
        raise NotEntitledError(
            f"no platform key configured for provider {credential.provider!r} "
            "for this org; bring your own api_key instead"
        )
    return CredentialIn(kind="api_key", api_key=platform_key)


async def _resolve_run_credential(
    session: AsyncSession, org_id: str, credential: CredentialIn | None
) -> tuple[CredentialIn, ModelCredential | None]:
    """Settles which credential a run uses. No credential means the
    scope's default saved one; `kind="stored"` means that saved one, if
    it's this scope's. Either way only its id goes on to the workflow —
    the worker reads the key itself (app/durable/stored_credentials.py).
    Any other kind is passed through as before.
    """
    if credential is None:
        stored = await model_credentials.get_default(session, org_id)
    elif credential.kind == "stored":
        assert credential.credential_id is not None  # enforced by CredentialIn
        stored = await model_credentials.get(session, org_id, credential.credential_id)
    else:
        return _resolve_credential(org_id, credential), None
    return CredentialIn(kind="stored", credential_id=stored.id), stored


def _workflow_input(
    swarm: SwarmDefinition,
    task: str,
    credential: CredentialIn,
    owner_user_id: str | None = None,
    tool_policy: dict | None = None,
    run_id: str | None = None,
) -> SwarmWorkflowInput:
    return SwarmWorkflowInput(
        task=task,
        agents=[SwarmAgentConfig(**agent) for agent in swarm.agents],
        credential_kind=credential.kind,
        api_key=credential.api_key,
        subscription_provider=credential.subscription_provider,
        access_token=credential.access_token,
        api_base=credential.api_base,
        credential_id=credential.credential_id,
        max_steps=swarm.max_steps,
        turn_timeout_seconds=min(
            swarm.turn_timeout_seconds, get_settings().max_turn_timeout_seconds
        ),
        owner_user_id=owner_user_id,
        tool_policy=tool_policy,
        org_id=swarm.org_id,
        run_id=run_id,
    )


async def start_run(
    session: AsyncSession,
    swarm: SwarmDefinition,
    task: str,
    credential: CredentialIn | None,
    owner_user_id: str | None = None,
    trigger: str = "api",
    schedule_id: str | None = None,
    client: Client | None = None,
) -> Run:
    """Creates the run's row and starts its workflow. `client` is a
    Temporal client to start it with; the worker passes its own when a
    schedule fires (app/durable/scheduled_activity.py), the API leaves
    it out and connects."""
    credential, stored = await _resolve_run_credential(session, swarm.org_id, credential)
    # The policy as of now travels with the run (see RunAgentStepInput.
    # tool_policy); refuse up front if it already rules this swarm out.
    policy = await tool_policy_store.get_policy(session, swarm.org_id)
    refusals = tool_policy_store.refusals_for_agents(policy, swarm.agents)
    if refusals:
        raise ToolPolicyRefused(refusals)
    now = datetime.now(timezone.utc)
    run = Run(
        org_id=swarm.org_id,
        swarm_id=swarm.id,
        task=task,
        status=RunStatus.pending,
        credential_id=stored.id if stored else None,
        swarm_version=swarm.version,
        started_by=owner_user_id,
        trigger=trigger,
        schedule_id=schedule_id,
        created_at=now,
        updated_at=now,
    )
    if stored is not None:
        stored.last_used_at = now
    session.add(run)
    await session.commit()
    await session.refresh(run)

    if client is None:
        client = await _temporal_client()
    workflow_id = f"swarmforge-run-{run.id}-{uuid.uuid4().hex[:8]}"
    await client.start_workflow(
        SwarmWorkflow.run,
        _workflow_input(
            swarm,
            task,
            credential,
            owner_user_id,
            policy.to_dict() if policy else None,
            run_id=run.id,
        ),
        id=workflow_id,
        task_queue=TASK_QUEUE,
    )

    RUNS_STARTED.add(1, {"trigger": trigger})
    run.temporal_workflow_id = workflow_id
    run.status = RunStatus.running
    run.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(run)
    return run


async def list_runs_for_swarm(
    session: AsyncSession,
    org_id: str,
    swarm_id: str,
    limit: int | None = None,
    offset: int = 0,
) -> list[Run]:
    result = await session.scalars(
        select(Run)
        .where(Run.swarm_id == swarm_id, Run.org_id == org_id)
        .order_by(Run.created_at, Run.id)
        .limit(limit)
        .offset(offset)
    )
    return list(result.all())


async def count_runs_for_swarm(session: AsyncSession, org_id: str, swarm_id: str) -> int:
    total = await session.scalar(
        select(func.count()).select_from(Run).where(Run.swarm_id == swarm_id, Run.org_id == org_id)
    )
    return int(total or 0)


ACTIVE_RUN_STATUSES = (RunStatus.pending, RunStatus.running)
STOPPED_ERROR = "stopped before it finished"
# How many still-running runs one page of the org-wide list asks Temporal
# about, so a long list of old stuck runs can't make the page slow.
_LIST_SYNC_LIMIT = 20


def _runs_query(
    org_id: str,
    status: RunStatus | None = None,
    swarm_id: str | None = None,
    started_by: str | None = None,
    search: str | None = None,
    swarm_ids: Collection[str] | None = None,
) -> Select[Any]:
    query = select(Run).where(Run.org_id == org_id)
    if swarm_ids is not None:
        query = query.where(Run.swarm_id.in_(list(swarm_ids)))
    if status is not None:
        query = query.where(Run.status == status)
    if swarm_id:
        query = query.where(Run.swarm_id == swarm_id)
    if started_by:
        query = query.where(Run.started_by == started_by)
    if search:
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(Run.task.ilike(f"%{escaped}%", escape="\\"))
    return query


async def list_runs(
    session: AsyncSession,
    org_id: str,
    *,
    status: RunStatus | None = None,
    swarm_id: str | None = None,
    started_by: str | None = None,
    search: str | None = None,
    swarm_ids: Collection[str] | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Run]:
    """Every run in `org_id`, newest first, for the web interface's runs
    page. Runs on the page that still read as going are checked with
    Temporal first, like `get_run`, so a finished run doesn't show as
    running; a Temporal that doesn't answer leaves them as stored."""
    result = await session.scalars(
        _runs_query(org_id, status, swarm_id, started_by, search, swarm_ids)
        .order_by(Run.created_at.desc(), Run.id.desc())
        .limit(limit)
        .offset(offset)
    )
    runs = list(result.all())
    active = [r for r in runs if r.status in ACTIVE_RUN_STATUSES and r.temporal_workflow_id]
    for run in active[:_LIST_SYNC_LIMIT]:
        try:
            await _sync_run_from_temporal(session, run)
        except Exception:  # noqa: BLE001 - the list still answers without Temporal
            logger.warning("couldn't check run %s with Temporal", run.id, exc_info=True)
            break
    return runs


async def count_runs(
    session: AsyncSession,
    org_id: str,
    *,
    status: RunStatus | None = None,
    swarm_id: str | None = None,
    started_by: str | None = None,
    search: str | None = None,
    swarm_ids: Collection[str] | None = None,
) -> int:
    subquery = _runs_query(org_id, status, swarm_id, started_by, search, swarm_ids).subquery()
    total = await session.scalar(select(func.count()).select_from(subquery))
    return int(total or 0)


async def cancel_run(session: AsyncSession, org_id: str, run_id: str) -> Run:
    """Stops a pending or running run: asks Temporal to cancel its
    workflow (the agent turn under way may still finish, but no next
    turn starts) and marks the run `cancelled` at once. A run that
    already ended raises `RunNotActiveError`."""
    run = await get_run(session, org_id, run_id)
    if run.status not in ACTIVE_RUN_STATUSES:
        raise RunNotActiveError(f"run {run_id!r} already ended ({run.status.value})")
    if run.temporal_workflow_id:
        client = await _temporal_client()
        handle = client.get_workflow_handle(run.temporal_workflow_id)
        try:
            await handle.cancel()
        except RPCError as exc:
            # Already gone from Temporal (finished a moment ago, or
            # deleted by retention): nothing left to stop there.
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise
    finished = await _finish_run(
        session, run, status=RunStatus.cancelled, result=run.result, error=STOPPED_ERROR
    )
    if finished:
        await _notify_outbound_webhooks(session, run)
    return run


async def delete_swarm(session: AsyncSession, org_id: str, swarm_id: str) -> None:
    """Deletes a swarm with its run history (runs and their events). A
    swarm with a run still going raises `RunStillActiveError`: stop the
    run first."""
    swarm = await get_swarm(session, org_id, swarm_id)
    active = await session.scalar(
        select(func.count())
        .select_from(Run)
        .where(Run.swarm_id == swarm.id, Run.status.in_(ACTIVE_RUN_STATUSES))
    )
    if active:
        raise RunStillActiveError(
            f"swarm {swarm_id!r} has {active} run(s) still going; stop them first"
        )
    # Its schedules go with it (their rows by the cascade); imported here
    # because app.api.schedules imports this module.
    from app.api.schedules import delete_swarm_schedules

    await delete_swarm_schedules(session, org_id, swarm.id)
    # And the grants on it (app/api/teams.py), so none is left behind.
    from app.api.teams import delete_swarm_grants

    await delete_swarm_grants(session, swarm.id)
    await session.delete(swarm)
    await session.commit()


async def get_run(session: AsyncSession, org_id: str, run_id: str) -> Run:
    run = await session.get(Run, run_id)
    if run is None or run.org_id != org_id:
        raise NotFoundError(f"no run with id {run_id!r}")
    if run.status in (RunStatus.pending, RunStatus.running) and run.temporal_workflow_id:
        await _sync_run_from_temporal(session, run)
    return run


async def list_run_events(
    session: AsyncSession,
    org_id: str,
    run_id: str,
    after: int = 0,
    limit: int | None = None,
) -> list[RunEventRead]:
    """A run's live events with an id above `after`, oldest first,
    decrypted. Filtered by org like every other read: the caller has
    already checked the run is theirs, this makes sure of it again."""
    rows = await session.scalars(
        select(RunEvent)
        .where(RunEvent.run_id == run_id, RunEvent.org_id == org_id, RunEvent.id > after)
        .order_by(RunEvent.id)
        .limit(limit)
    )
    return [
        RunEventRead(
            id=row.id,
            run_id=row.run_id,
            type=row.type,
            agent=row.agent,
            step=row.step,
            attempt=row.attempt,
            created_at=row.created_at,
            data=decode_payload(row.encrypted_payload),
        )
        for row in rows.all()
    ]


async def run_usage(session: AsyncSession, org_id: str, run_id: str) -> RunUsageRead:
    """A run's model calls added up, from `run_usage` (written by the
    worker next to each `model_response` event)."""
    row = (
        await session.execute(
            select(
                func.count(RunUsage.id),
                func.coalesce(func.sum(RunUsage.input_tokens), 0),
                func.coalesce(func.sum(RunUsage.output_tokens), 0),
                func.coalesce(func.sum(RunUsage.cost_usd), 0.0),
                func.count(RunUsage.cost_usd),
            ).where(RunUsage.run_id == run_id, RunUsage.org_id == org_id)
        )
    ).one()
    return RunUsageRead(
        model_calls=int(row[0]),
        input_tokens=int(row[1]),
        output_tokens=int(row[2]),
        cost_usd=round(float(row[3]), 8),
        priced_calls=int(row[4]),
    )


async def _sync_run_from_temporal(session: AsyncSession, run: Run) -> None:
    assert run.temporal_workflow_id is not None
    client = await _temporal_client()
    # Without result_type, a handle obtained by workflow id alone (not
    # the typed one client.start_workflow returns) deserializes the
    # dataclass result as a plain dict instead of a SwarmWorkflowResult.
    handle = client.get_workflow_handle(run.temporal_workflow_id, result_type=SwarmWorkflowResult)
    description = await handle.describe()

    if description.status == WorkflowExecutionStatus.COMPLETED:
        workflow_result = await handle.result()
        finished = await _finish_run(
            session,
            run,
            status=RunStatus.failed if workflow_result.error else RunStatus.succeeded,
            result=workflow_result.result,
            error=workflow_result.error,
        )
    elif description.status == WorkflowExecutionStatus.CANCELED:
        finished = await _finish_run(
            session, run, status=RunStatus.cancelled, result=run.result, error=STOPPED_ERROR
        )
    elif description.status in (
        WorkflowExecutionStatus.FAILED,
        WorkflowExecutionStatus.TERMINATED,
        WorkflowExecutionStatus.TIMED_OUT,
    ):
        finished = await _finish_run(
            session,
            run,
            status=RunStatus.failed,
            result=run.result,
            error=f"workflow ended with status {description.status.name}",
        )
    else:
        return
    if finished:
        await _notify_outbound_webhooks(session, run)


async def _finish_run(
    session: AsyncSession,
    run: Run,
    status: RunStatus,
    result: str | None,
    error: str | None,
) -> bool:
    """Moves `run` to its final status, but only if it's still
    pending/running in the database. Returns whether this call made the
    change — False means another reader already finished it, and `run`
    is refreshed to that reader's result instead. Only the winner fires
    the outbound webhooks, so concurrent syncs never deliver twice.
    """
    outcome = await session.execute(
        update(Run)
        .where(Run.id == run.id, Run.status.in_([RunStatus.pending, RunStatus.running]))
        .values(status=status, result=result, error=error, updated_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(run)
    won = cast(CursorResult, outcome).rowcount == 1
    if won:
        RUNS_FINISHED.add(1, {"status": status.value})
    return won


async def _notify_outbound_webhooks(session: AsyncSession, run: Run) -> None:
    """Best-effort: a delivery failure is logged, never raised — a
    broken callback URL shouldn't make the run itself look failed.
    """
    result = await session.scalars(
        select(Connection).where(
            Connection.org_id == run.org_id,
            Connection.kind == ConnectionKind.webhook_outbound,
        )
    )
    payload = {
        "run_id": run.id,
        "swarm_id": run.swarm_id,
        "status": run.status.value,
        "result": run.result,
        "error": run.error,
    }
    for connection in result.all():
        callback_url = connection.config.get("callback_url")
        if not callback_url:
            continue
        try:
            await deliver_webhook(callback_url, payload)
        except Exception:
            logger.exception(
                "failed delivering outbound webhook %s for run %s", connection.id, run.id
            )


# --- Connections (Phase 4: integrations) -----------------------------------


def _connection_secret_payload(data: ConnectionCreate) -> dict:
    secret = data.secret or {}  # enforced non-empty for these two kinds by ConnectionCreate
    # run_credential is optional on every kind that can auto-trigger a
    # run from an inbound event (github, slack, webhook_inbound): the
    # credential to use when the event itself doesn't carry one.
    run_credential = secret.get("run_credential")
    if data.kind == ConnectionKind.github:
        return {
            "token": secret["token"],
            "webhook_secret": secret.get("webhook_secret"),
            "run_credential": run_credential,
        }
    if data.kind == ConnectionKind.slack:
        return {
            "bot_token": secret["bot_token"],
            "signing_secret": secret["signing_secret"],
            "run_credential": run_credential,
        }
    return {}


async def create_connection(
    session: AsyncSession, org_id: str, data: ConnectionCreate
) -> tuple[Connection, str | None]:
    """Returns the new connection and, only for `webhook_inbound`, the
    one-time raw trigger token (callers must save it — it's never
    retrievable again, only its hash is stored).
    """
    now = datetime.now(timezone.utc)
    raw_webhook_token: str | None = None
    token_hash: str | None = None
    encrypted_secret: str | None = None

    if data.kind == ConnectionKind.webhook_inbound:
        raw_webhook_token = generate_webhook_token()
        token_hash = hash_webhook_token(raw_webhook_token)
        if data.secret:
            encrypted_secret = encrypt_secret(json.dumps(data.secret))
    elif data.kind != ConnectionKind.webhook_outbound:
        encrypted_secret = encrypt_secret(json.dumps(_connection_secret_payload(data)))

    connection = Connection(
        org_id=org_id,
        kind=data.kind,
        name=data.name,
        config=data.config,
        encrypted_secret=encrypted_secret,
        token_hash=token_hash,
        created_at=now,
        updated_at=now,
    )
    session.add(connection)
    await session.commit()
    await session.refresh(connection)
    return connection, raw_webhook_token


async def list_connections(session: AsyncSession, org_id: str) -> list[Connection]:
    result = await session.scalars(
        select(Connection).where(Connection.org_id == org_id).order_by(Connection.created_at)
    )
    return list(result.all())


async def get_connection(session: AsyncSession, org_id: str, connection_id: str) -> Connection:
    connection = await session.get(Connection, connection_id)
    if connection is None or connection.org_id != org_id:
        raise NotFoundError(f"no connection with id {connection_id!r}")
    return connection


async def delete_connection(session: AsyncSession, org_id: str, connection_id: str) -> None:
    connection = await get_connection(session, org_id, connection_id)
    await session.delete(connection)
    await session.commit()


def decrypt_connection_secret(connection: Connection) -> dict:
    if not connection.encrypted_secret:
        return {}
    return json.loads(decrypt_secret(connection.encrypted_secret))


async def find_inbound_webhook_connection(
    session: AsyncSession, raw_token: str
) -> Connection | None:
    """Looks up a `webhook_inbound` connection by the raw bearer token an
    external caller presents — the caller isn't a human with a Zitadel
    login, so this is the whole authentication for that request.
    """
    token_hash = hash_webhook_token(raw_token)
    result = await session.scalars(
        select(Connection).where(
            Connection.kind == ConnectionKind.webhook_inbound,
            Connection.token_hash == token_hash,
        )
    )
    return result.first()


async def trigger_run_from_webhook(
    session: AsyncSession, connection: Connection, task: str, credential: CredentialIn | None
) -> Run:
    """`credential` from the request wins; then the connection's stored
    `run_credential` (which may itself be `{"kind": "stored", ...}`);
    then the org's default saved model credential.
    """
    swarm_id = connection.config["swarm_id"]
    swarm = await get_swarm(session, connection.org_id, swarm_id)

    if credential is None:
        stored = decrypt_connection_secret(connection)
        stored_credential = stored.get("run_credential")
        # With neither, the run falls back to the org's default saved
        # model credential (start_run raises if there's none).
        if stored_credential:
            credential = CredentialIn(**stored_credential)

    trigger = {"github": "github", "slack": "slack"}.get(connection.kind.value, "webhook")
    return await start_run(session, swarm, task, credential, trigger=trigger)
