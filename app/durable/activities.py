"""Temporal activity wrapping one agent's full turn (including tool calls).

Wrapped as an activity (rather than called directly from workflow code) so
a transient provider or tool failure is retried by Temporal's own retry
policy, and so the non-deterministic network calls stay out of the
workflow's replay history. `RunAgentStepInput` is a flat, JSON-serializable
DTO: it carries `tool_names`, not `ToolSpec`s, since a ToolSpec's handler is
a Python callable that can't cross the workflow/activity boundary — the
activity resolves each name against the worker's local tool registry
(app/tools/registry.py) instead.

The whole tool-calling loop (every model call and every tool execution for
this agent's turn) runs inside one activity invocation, reusing
app.agents.turn.run_agent_turn — the same loop the LangGraph path uses. The
trade-off: a failure partway through a multi-round tool-calling turn retries
the entire turn from the start, not just the failed round. Splitting each
model call and each tool call into its own activity would fix that at the
cost of a much more complex workflow.

The exception is a turn whose agent can write to another service (a tool
with the `external_write` permission, such as sending a mail): it keeps a
journal (app/durable/turn_journal.py), so a retry carries on after the
last write instead of starting over and sending it again.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from temporalio import activity

from app.agents.router_registry import get_router
from app.agents.spec import AgentSpec
from app.agents.turn import TurnLimit, TurnTimedOut, is_write_tool, run_agent_turn
from app.durable.errors import classify_activity_error, is_permanent_error
from app.durable.run_events import RunEventRecorder
from app.durable.stored_credentials import load_stored_credential
from app.durable.turn_journal import DatabaseTurnJournal
from app.integrations.runtime import resolve_agent_tools
from app.providers import (
    ApiKeyCredential,
    Credential,
    LocalCredential,
    SubscriptionCredential,
    get_provider,
)
from app.security import tool_policy
from app.security.sandbox import ExecutionLimits

logger = logging.getLogger(__name__)

# Same as app.api.auth.PERSONAL_ORG_PREFIX (not imported, to keep the
# worker's imports free of the API's auth stack).
PERSONAL_ORG_PREFIX = "personal:"

# How often a running turn tells Temporal its worker is alive. Well under
# the workflow's HEARTBEAT_TIMEOUT, after which another worker takes over.
HEARTBEAT_SECONDS = 10.0
# How often the activity looks at the turn's clock.
LIMIT_CHECK_SECONDS = 1.0


@dataclass
class RunAgentStepInput:
    agent_name: str
    model: str
    system_prompt: str
    context: str
    credential_kind: str  # "api_key" | "subscription" | "local" | "stored"
    api_key: str | None = None
    subscription_provider: str | None = None
    access_token: str | None = None
    api_base: str | None = None
    # credential_kind="stored": the id of a saved model credential of
    # `org_id`, read inside the activity (app/durable/stored_credentials.
    # py). An id only, never the key.
    credential_id: str | None = None
    tool_names: list[str] = field(default_factory=list)
    max_tool_rounds: int = 5
    # Phase 8: the user who started the run, so `connected:*`-style
    # tool names resolve to *their* connected services. An id only —
    # their service tokens are read inside the activity, never passed in.
    owner_user_id: str | None = None
    # Phase 5: the run's org tool policy as it was when the run started
    # (app.security.tool_policy.ToolPolicy.to_dict()); None = unrestricted.
    # Plain, non-secret data, so it's fine in Temporal history.
    tool_policy: dict | None = None
    # Phase 5: whose run this is — the swarm's org id, which for a user
    # without an org is `personal:<user id>`. Isolated tool calls of
    # different orgs or personal users never share a directory, a process
    # or a network proxy (app/security/sandbox.py). Not a secret.
    org_id: str | None = None
    # Live run events (app/durable/run_events.py): which run this turn
    # belongs to and its step number there. Ids, not secrets. With no
    # run_id (a workflow started before these existed) nothing is
    # recorded.
    run_id: str | None = None
    step: int | None = None
    # How long the turn may take (the swarm's `turn_timeout_seconds`).
    # None, from a workflow started before this existed: only the
    # activity's own timeout applies.
    turn_timeout_seconds: int | None = None

    def to_credential(self) -> Credential:
        if self.credential_kind == "api_key":
            if not self.api_key:
                raise ValueError("api_key is required when credential_kind='api_key'")
            return ApiKeyCredential(api_key=self.api_key)
        if self.credential_kind == "subscription":
            if not self.subscription_provider or not self.access_token:
                raise ValueError(
                    "subscription_provider and access_token are required "
                    "when credential_kind='subscription'"
                )
            return SubscriptionCredential(
                provider=self.subscription_provider, access_token=self.access_token
            )
        if self.credential_kind == "local":
            if not self.api_base:
                raise ValueError("api_base is required when credential_kind='local'")
            return LocalCredential(api_base=self.api_base, api_key=self.api_key)
        if self.credential_kind == "stored":
            raise ValueError(
                "a saved credential is read from the database; use resolve_credential()"
            )
        raise ValueError(f"Unknown credential_kind: {self.credential_kind!r}")

    async def resolve_credential(self) -> Credential:
        if self.credential_kind == "stored":
            return await load_stored_credential(self.org_id, self.credential_id)
        return self.to_credential()


def tool_tenant(org_id: str | None, owner_user_id: str | None) -> str | None:
    """Whose tool calls these are. Runs started before org_id was passed
    along fall back to the user who started them."""
    if org_id:
        return org_id
    if owner_user_id:
        return f"{PERSONAL_ORG_PREFIX}{owner_user_id}"
    return None


@contextlib.asynccontextmanager
async def _heartbeats() -> AsyncIterator[None]:
    """Sends Temporal a heartbeat every few seconds while the block runs.

    It runs on the activity's event loop, so it goes on while the model
    is busy in the turn's thread, and stops with the process: a worker
    that dies is noticed within the heartbeat timeout, however long the
    turn may take. It's also how Temporal tells a running activity that
    its run was cancelled.
    """
    if not activity.in_activity():  # tests call the activity directly
        yield
        return

    async def beat() -> None:
        while True:
            activity.heartbeat()
            await asyncio.sleep(HEARTBEAT_SECONDS)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()


async def _finished(turn: "asyncio.Future[str]", limit: TurnLimit) -> str:
    """The turn's answer, or `TurnTimedOut` once its time is up, even if
    its thread is stuck in a call that doesn't return."""
    while not turn.done():
        await asyncio.wait({turn}, timeout=LIMIT_CHECK_SECONDS)
        if not turn.done() and limit.seconds is not None and limit.expired():
            raise TurnTimedOut(limit.seconds)
    return turn.result()


def _ignore_result(turn: "asyncio.Future[str]") -> None:
    """Reads an abandoned turn's error, so asyncio doesn't log it."""
    if not turn.cancelled():
        turn.exception()


@activity.defn
async def run_agent_step(input: RunAgentStepInput) -> str:
    """Permanent failures (an invalid key, an unknown model or tool, a
    tool the org's policy doesn't allow, a malformed request) are raised
    as non-retryable so Temporal doesn't
    spend its retry budget on them; transient ones (429, 5xx, timeouts)
    propagate unchanged and are retried — see app/durable/errors.py.

    The turn itself runs in a worker thread so this activity's event
    loop stays free to save the turn's live events (app/durable/
    run_events.py), and its journal (app/durable/turn_journal.py), while
    it's still going, and to send Temporal heartbeats.
    """
    recorder = RunEventRecorder(
        run_id=input.run_id,
        org_id=input.org_id,
        agent=input.agent_name,
        step=input.step,
        attempt=_attempt(),
    )
    started = time.perf_counter()
    journal: DatabaseTurnJournal | None = None
    limit = TurnLimit(input.turn_timeout_seconds)
    async with recorder, _heartbeats():
        recorder.emit("agent_started", {"model": input.model, "tools": list(input.tool_names)})
        try:
            credential = await input.resolve_credential()
            provider = get_provider(credential)
            policy = (
                tool_policy.ToolPolicy.from_dict(input.tool_policy)
                if input.tool_policy is not None
                else None
            )
            tools = await resolve_agent_tools(
                input.tool_names,
                input.owner_user_id,
                org_id=tool_tenant(input.org_id, input.owner_user_id),
                run_id=input.run_id,
                agent=input.agent_name,
            )
            agent = AgentSpec(
                name=input.agent_name,
                model=input.model,
                system_prompt=input.system_prompt,
                tools=tool_policy.enforce(policy, input.tool_names, tools),
                max_tool_rounds=input.max_tool_rounds,
            )
            if any(is_write_tool(tool) for tool in agent.tools):
                journal = await DatabaseTurnJournal.load(
                    input.run_id, input.org_id, input.step, input.agent_name, _attempt()
                )
            limits = ExecutionLimits.from_settings(
                max_timeout_seconds=policy.max_timeout_seconds if policy else None,
                max_output_chars=policy.max_output_chars if policy else None,
                tenant=tool_tenant(input.org_id, input.owner_user_id),
                allowed_hosts=policy.allowed_hosts if policy else None,
            )
            turn = asyncio.ensure_future(
                asyncio.to_thread(
                    run_agent_turn,
                    provider,
                    credential,
                    agent,
                    input.context,
                    limits=limits,
                    on_event=recorder.emit if recorder.enabled else None,
                    journal=journal,
                    limit=limit,
                )
            )
            turn.add_done_callback(_ignore_result)
            output = await _finished(turn, limit)
        except Exception as failure:
            exc = _as_time_limit(failure, limit, journal)
            classified = classify_activity_error(exc)
            recorder.emit(
                "agent_failed",
                {
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                    "retryable": not getattr(classified, "non_retryable", False),
                    "duration_ms": round((time.perf_counter() - started) * 1000),
                },
            )
            raise classified from exc
        finally:
            # However the activity ends (a timeout or a cancel included),
            # its thread may still be running: it mustn't start another
            # call, or write any more.
            limit.stop()
            if journal is not None:
                journal.close()
        if journal is not None:
            try:
                await journal.finish()
            except Exception:  # the turn is done either way
                logger.warning(
                    "could not clear the journal of step %s of run %s", input.step, input.run_id
                )
        recorder.emit(
            "agent_finished",
            {"output": output, "duration_ms": round((time.perf_counter() - started) * 1000)},
        )
        return output


def _as_time_limit(
    exc: Exception, limit: TurnLimit, journal: DatabaseTurnJournal | None
) -> Exception:
    """The error to report for a turn that failed. Once its time is up,
    that's the reason, whichever call noticed it first (a model call gets
    only the time that is left, so it often fails with a timeout of its
    own just before); an error that would happen again anyway stays."""
    timed_out = isinstance(exc, TurnTimedOut)
    if limit.seconds is None or not (
        timed_out or (limit.expired() and not is_permanent_error(exc))
    ):
        return exc
    return TurnTimedOut(limit.seconds, writing=journal.writing if journal else None)


def _attempt() -> int:
    try:
        return activity.info().attempt
    except RuntimeError:  # called outside an activity (tests)
        return 1


@dataclass
class ResolveRouteInput:
    """Input for `resolve_route`.

    `steps` is a list of plain `{"agent", "output"}` dicts (not
    `app.durable.workflows.StepResult` dataclasses) so the state dict built
    here matches `app.agents.state.SwarmState`'s shape exactly — the same
    router callable can be registered once and used by both the LangGraph
    graph (called directly, in-process) and this activity (resolved by name
    from the worker-local registry, same reasoning as `get_tool`).
    """

    router_name: str
    task: str
    steps: list[dict[str, str]]
    step_count: int
    # For the `routed` live event (app/durable/run_events.py). Not secret.
    run_id: str | None = None
    org_id: str | None = None
    agent_name: str | None = None


@activity.defn
async def resolve_route(input: ResolveRouteInput) -> str | None:
    try:
        router = get_router(input.router_name)
    except Exception as exc:
        raise classify_activity_error(exc) from exc
    state = {
        "task": input.task,
        "steps": input.steps,
        "result": "",
        "error": None,
        "step_count": input.step_count,
        "next_node": "",
    }
    next_agent = router(state)
    async with RunEventRecorder(
        run_id=input.run_id,
        org_id=input.org_id,
        agent=input.agent_name,
        step=input.step_count,
        attempt=_attempt(),
    ) as recorder:
        recorder.emit("routed", {"next_agent": next_agent})
    return next_agent
