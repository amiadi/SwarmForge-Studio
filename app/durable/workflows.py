"""Temporal workflow for a durable multi-agent swarm run (Phase 1c).

This is the Temporal-backed counterpart to app/agents/graph.py's in-process
LangGraph pipeline: same sequential agent-handoff shape (and the same
run_agent_turn tool-calling loop, via the activity), but each agent's turn
runs as a retried, durably-recorded activity, and the workflow itself
survives a worker crash/restart (Temporal replays it from history).

Targets a self-hosted Temporal server only (see docker-compose.temporal.yml
and app/durable/worker.py) — Temporal Cloud is out of scope for now.

`SwarmAgentConfig` (not `app.agents.spec.AgentSpec`) describes an agent here
on purpose: Temporal must serialize workflow input, and `AgentSpec.tools`
holds `ToolSpec`s whose `handler` is a Python callable — not serializable.
`SwarmAgentConfig.tool_names` carries just the names; the activity resolves
them against the worker's tool registry (see app/durable/activities.py).
"""

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from app.durable.activities import (
        ResolveRouteInput,
        RunAgentStepInput,
        resolve_route,
        run_agent_step,
    )

# Only transient failures (a provider's 429, a 5xx, a timeout, a dropped
# connection) ever reach this policy's retries: the activities raise
# permanent ones (an invalid key, an unknown model or tool, a malformed
# request) as non-retryable, so those fail on the first attempt instead
# of burning the budget — see app/durable/errors.py. That's why the
# budget can be a little larger than before, with exponential backoff so
# a rate-limited provider gets room to recover: waits of 1s, 2s, 4s, 8s.
DEFAULT_RETRY_POLICY = RetryPolicy(
    maximum_attempts=5,
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
)
DEFAULT_ACTIVITY_TIMEOUT = timedelta(minutes=5)
# How long one agent turn may take when the swarm doesn't say.
DEFAULT_TURN_TIMEOUT_SECONDS = 300
# No heartbeat for this long means the turn's worker is gone, and Temporal
# gives the turn to another one. A running turn sends one every few
# seconds (app/durable/activities.py), however slow its model is.
HEARTBEAT_TIMEOUT = timedelta(seconds=60)


def turn_activity_timeout(seconds: int) -> timedelta:
    """Temporal's own limit on the activity. Only a backstop: the activity
    keeps the turn's clock itself and fails with a clear reason. The room
    on top is for waiting for a free thread and for saving the events."""
    return timedelta(seconds=2 * seconds + 60)


DEFAULT_MAX_STEPS = 50


@dataclass
class SwarmAgentConfig:
    """One agent's configuration in a Temporal swarm run.

    `router_name`, when set, names a routing callable registered with
    `app.agents.register_router` — the Temporal counterpart to
    `app.agents.AgentSpec.router` on the LangGraph side. It's a name, not a
    callable, for the same reason `tool_names` is: a Python callable can't
    cross the workflow/activity serialization boundary. The activity that
    resolves it (`app.durable.activities.resolve_route`) builds the exact
    same state-dict shape LangGraph's `SwarmState` uses, so one router
    function, registered once, works unchanged on both executors.
    """

    name: str
    model: str
    system_prompt: str
    tool_names: list[str] = field(default_factory=list)
    max_tool_rounds: int = 5
    router_name: str | None = None


@dataclass
class StepResult:
    agent: str
    output: str


@dataclass
class SwarmWorkflowInput:
    task: str
    agents: list[SwarmAgentConfig]
    credential_kind: str  # "api_key" | "subscription" | "local" | "stored"
    api_key: str | None = None
    subscription_provider: str | None = None
    access_token: str | None = None
    api_base: str | None = None
    # credential_kind="stored": a saved model credential's id (never the
    # key) — see RunAgentStepInput.credential_id.
    credential_id: str | None = None
    max_steps: int = DEFAULT_MAX_STEPS
    # Phase 8: who started the run (a Zitadel user id, not a secret) —
    # see RunAgentStepInput.owner_user_id.
    owner_user_id: str | None = None
    # Phase 5: snapshot of the org's tool policy when the run started —
    # see RunAgentStepInput.tool_policy.
    tool_policy: dict | None = None
    # Phase 5: the swarm's org (or `personal:<user id>`) — see
    # RunAgentStepInput.org_id.
    org_id: str | None = None
    # The API's run id, so each agent turn can record its live events
    # against it (app/durable/run_events.py). Not a secret.
    run_id: str | None = None
    # How long one agent turn may take: the swarm's setting, within the
    # installation's maximum.
    turn_timeout_seconds: int = DEFAULT_TURN_TIMEOUT_SECONDS


@dataclass
class SwarmWorkflowResult:
    steps: list[StepResult] = field(default_factory=list)
    result: str = ""
    error: str | None = None


def _render_context(task: str, steps: list[StepResult]) -> str:
    lines = [f"Task: {task}"]
    for step in steps:
        lines.append(f"\n[{step.agent}]\n{step.output}")
    return "\n".join(lines)


@workflow.defn
class SwarmWorkflow:
    """Runs `input.agents`, one Temporal activity per agent turn.

    By default each agent hands off to the next one positionally, same as
    before. An agent with `router_name` set can instead jump to any other
    agent by name, or loop back — the Temporal counterpart to the
    LangGraph graph's dynamic routing (see `SwarmAgentConfig.router_name`).
    `input.max_steps` bounds the total number of turns so a routing bug, or
    an intentionally cyclic graph with no real exit condition, can't run
    forever; hitting it is reported as `error`, the same way an agent
    failure or an unknown-agent route is. Stops and returns with `error`
    set as soon as any of those happen, keeping whatever steps already
    completed instead of losing them.
    """

    @workflow.run
    async def run(self, input: SwarmWorkflowInput) -> SwarmWorkflowResult:
        if not input.agents:
            raise ValueError("at least one agent is required")

        names = [agent.name for agent in input.agents]
        agents_by_name = {agent.name: agent for agent in input.agents}
        if len(agents_by_name) != len(names):
            raise ValueError(f"agent names must be unique, got: {names}")
        default_next = {
            name: (names[i + 1] if i + 1 < len(names) else None) for i, name in enumerate(names)
        }

        steps: list[StepResult] = []
        current_name: str | None = names[0]
        step_count = 0

        while current_name is not None:
            step_count += 1
            if step_count > input.max_steps:
                return SwarmWorkflowResult(
                    steps=steps, result="", error=f"exceeded max_steps ({input.max_steps})"
                )

            agent = agents_by_name[current_name]
            context = _render_context(input.task, steps)
            activity_input = RunAgentStepInput(
                agent_name=agent.name,
                model=agent.model,
                system_prompt=agent.system_prompt,
                context=context,
                credential_kind=input.credential_kind,
                api_key=input.api_key,
                subscription_provider=input.subscription_provider,
                access_token=input.access_token,
                api_base=input.api_base,
                credential_id=input.credential_id,
                tool_names=agent.tool_names,
                max_tool_rounds=agent.max_tool_rounds,
                owner_user_id=input.owner_user_id,
                tool_policy=input.tool_policy,
                org_id=input.org_id,
                run_id=input.run_id,
                step=step_count,
                turn_timeout_seconds=input.turn_timeout_seconds,
            )
            try:
                output = await workflow.execute_activity(
                    run_agent_step,
                    activity_input,
                    start_to_close_timeout=turn_activity_timeout(input.turn_timeout_seconds),
                    heartbeat_timeout=HEARTBEAT_TIMEOUT,
                    retry_policy=DEFAULT_RETRY_POLICY,
                )
            except Exception as exc:
                return SwarmWorkflowResult(steps=steps, result="", error=f"{agent.name}: {exc}")
            steps.append(StepResult(agent=agent.name, output=output))

            next_name = default_next[current_name]
            if agent.router_name is not None:
                route_input = ResolveRouteInput(
                    router_name=agent.router_name,
                    task=input.task,
                    steps=[{"agent": s.agent, "output": s.output} for s in steps],
                    step_count=step_count,
                    run_id=input.run_id,
                    org_id=input.org_id,
                    agent_name=agent.name,
                )
                try:
                    routed = await workflow.execute_activity(
                        resolve_route,
                        route_input,
                        start_to_close_timeout=DEFAULT_ACTIVITY_TIMEOUT,
                        retry_policy=DEFAULT_RETRY_POLICY,
                    )
                except Exception as exc:
                    return SwarmWorkflowResult(
                        steps=steps, result="", error=f"{agent.name}: router failed: {exc}"
                    )
                if routed is not None:
                    if routed not in agents_by_name:
                        return SwarmWorkflowResult(
                            steps=steps,
                            result="",
                            error=f"{agent.name}: router returned unknown agent {routed!r}",
                        )
                    next_name = routed

            current_name = next_name

        return SwarmWorkflowResult(steps=steps, result=steps[-1].output, error=None)
