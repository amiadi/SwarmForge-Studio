"""End-to-end tests for `SwarmWorkflow` against a real Temporal server.

These run the actual `@workflow.defn` (not just its pure helpers, as in
test_durable_workflows.py) inside Temporal's time-skipping test environment
— a real, embedded Temporal server, not a mock. The previous gap (see the
note at the top of test_durable_workflows.py) was that the test-server
binary download was blocked in CI; now that it isn't, this fills it in.

`run_agent_step` and `resolve_route` are swapped for fakes registered on
the test `Worker` in place of the real activities. This is the standard
Temporal testing pattern: the workflow only depends on each activity's
input/output contract, not its implementation, so substituting a fake
activity exercises the *workflow's* control flow (sequencing, dynamic
routing, max_steps, error propagation) without needing a real LLM provider
or API key.
"""

import uuid

import pytest
import pytest_asyncio
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from app.durable.activities import ResolveRouteInput, RunAgentStepInput
from app.durable.workflows import (
    SwarmAgentConfig,
    SwarmWorkflow,
    SwarmWorkflowInput,
)

pytestmark = pytest.mark.asyncio(loop_scope="module")

TASK_QUEUE = "swarmforge-swarm-test"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    async with await WorkflowEnvironment.start_time_skipping() as environment:
        yield environment


def _agent(name: str, router_name: str | None = None) -> SwarmAgentConfig:
    return SwarmAgentConfig(name=name, model="m", system_prompt="s", router_name=router_name)


async def _run(env: WorkflowEnvironment, workflow_input: SwarmWorkflowInput, activities: list):
    async with Worker(
        env.client,
        task_queue=TASK_QUEUE,
        workflows=[SwarmWorkflow],
        activities=activities,
    ):
        return await env.client.execute_workflow(
            SwarmWorkflow.run,
            workflow_input,
            id=f"test-swarm-{uuid.uuid4()}",
            task_queue=TASK_QUEUE,
        )


async def test_package_level_reexports_do_not_break_sandbox_prep(env: WorkflowEnvironment):
    """Regression test: `app/durable/__init__.py` re-exports `SwarmWorkflow`
    et al. (README documents `from app.durable import ... submit_swarm_run`)
    without eagerly importing `app.durable.client` at module level, which
    previously dragged litellm/langgraph/requests/urllib3 into Temporal's
    workflow sandbox and crashed `SwarmWorkflow` validation (see the
    `app/durable/__init__.py` docstring). Importing through the package
    root, then actually preparing the workflow in the sandbox via a real
    Worker, exercises both the public API and the fix together.
    """
    from app.durable import SwarmAgentConfig as PackageSwarmAgentConfig
    from app.durable import SwarmWorkflow as PackageSwarmWorkflow
    from app.durable import SwarmWorkflowInput as PackageSwarmWorkflowInput
    from app.durable import submit_swarm_run

    assert callable(submit_swarm_run)

    from temporalio import activity

    @activity.defn(name="run_agent_step")
    async def fake_run_agent_step(input: RunAgentStepInput) -> str:
        return f"{input.agent_name}-output"

    @activity.defn(name="resolve_route")
    async def fake_resolve_route(input: ResolveRouteInput) -> str | None:
        return None

    async with Worker(
        env.client,
        task_queue=TASK_QUEUE,
        workflows=[PackageSwarmWorkflow],
        activities=[fake_run_agent_step, fake_resolve_route],
    ):
        result = await env.client.execute_workflow(
            PackageSwarmWorkflow.run,
            PackageSwarmWorkflowInput(
                task="exercise the package-level import path",
                agents=[PackageSwarmAgentConfig(name="solo", model="m", system_prompt="s")],
                credential_kind="api_key",
                api_key="unused",
            ),
            id=f"test-swarm-{uuid.uuid4()}",
            task_queue=TASK_QUEUE,
        )

    assert result.error is None
    assert result.result == "solo-output"


async def test_sequential_run_with_no_routers(env: WorkflowEnvironment):
    from temporalio import activity

    @activity.defn(name="run_agent_step")
    async def fake_run_agent_step(input: RunAgentStepInput) -> str:
        return f"{input.agent_name}-output"

    @activity.defn(name="resolve_route")
    async def fake_resolve_route(input: ResolveRouteInput) -> str | None:
        raise AssertionError("no router configured; resolve_route should not be called")

    workflow_input = SwarmWorkflowInput(
        task="do the thing",
        agents=[_agent("planner"), _agent("coder"), _agent("reviewer")],
        credential_kind="api_key",
        api_key="unused",
    )

    result = await _run(env, workflow_input, [fake_run_agent_step, fake_resolve_route])

    assert result.error is None
    assert [s.agent for s in result.steps] == ["planner", "coder", "reviewer"]
    assert [s.output for s in result.steps] == [
        "planner-output",
        "coder-output",
        "reviewer-output",
    ]
    assert result.result == "reviewer-output"


async def test_dynamic_routing_jumps_to_named_agent(env: WorkflowEnvironment):
    from temporalio import activity

    @activity.defn(name="run_agent_step")
    async def fake_run_agent_step(input: RunAgentStepInput) -> str:
        return f"{input.agent_name}-output"

    @activity.defn(name="resolve_route")
    async def fake_resolve_route(input: ResolveRouteInput) -> str | None:
        # From "planner", skip "coder" and jump straight to "reviewer".
        if input.steps[-1]["agent"] == "planner":
            return "reviewer"
        return None

    workflow_input = SwarmWorkflowInput(
        task="skip the middle agent",
        agents=[_agent("planner", router_name="jump"), _agent("coder"), _agent("reviewer")],
        credential_kind="api_key",
        api_key="unused",
    )

    result = await _run(env, workflow_input, [fake_run_agent_step, fake_resolve_route])

    assert result.error is None
    assert [s.agent for s in result.steps] == ["planner", "reviewer"]
    assert result.result == "reviewer-output"


async def test_dynamic_routing_can_loop_back(env: WorkflowEnvironment):
    from temporalio import activity

    @activity.defn(name="run_agent_step")
    async def fake_run_agent_step(input: RunAgentStepInput) -> str:
        return f"{input.agent_name}-output"

    @activity.defn(name="resolve_route")
    async def fake_resolve_route(input: ResolveRouteInput) -> str | None:
        # Loop "worker" back to itself twice, then fall through to default.
        worker_runs = sum(1 for s in input.steps if s["agent"] == "worker")
        if input.steps[-1]["agent"] == "worker" and worker_runs < 3:
            return "worker"
        return None

    workflow_input = SwarmWorkflowInput(
        task="loop a few times",
        agents=[_agent("worker", router_name="loop"), _agent("done")],
        credential_kind="api_key",
        api_key="unused",
    )

    result = await _run(env, workflow_input, [fake_run_agent_step, fake_resolve_route])

    assert result.error is None
    assert [s.agent for s in result.steps] == ["worker", "worker", "worker", "done"]
    assert result.result == "done-output"


async def test_router_returning_unknown_agent_is_an_error(env: WorkflowEnvironment):
    from temporalio import activity

    @activity.defn(name="run_agent_step")
    async def fake_run_agent_step(input: RunAgentStepInput) -> str:
        return f"{input.agent_name}-output"

    @activity.defn(name="resolve_route")
    async def fake_resolve_route(input: ResolveRouteInput) -> str | None:
        return "nonexistent-agent"

    workflow_input = SwarmWorkflowInput(
        task="bad route",
        agents=[_agent("planner", router_name="bad"), _agent("coder")],
        credential_kind="api_key",
        api_key="unused",
    )

    result = await _run(env, workflow_input, [fake_run_agent_step, fake_resolve_route])

    assert result.error == "planner: router returned unknown agent 'nonexistent-agent'"
    assert [s.agent for s in result.steps] == ["planner"]


async def test_exceeding_max_steps_is_reported_as_error(env: WorkflowEnvironment):
    from temporalio import activity

    @activity.defn(name="run_agent_step")
    async def fake_run_agent_step(input: RunAgentStepInput) -> str:
        return f"{input.agent_name}-output"

    @activity.defn(name="resolve_route")
    async def fake_resolve_route(input: ResolveRouteInput) -> str | None:
        # Always loop back to "worker" — would run forever without max_steps.
        return "worker"

    workflow_input = SwarmWorkflowInput(
        task="infinite loop",
        agents=[_agent("worker", router_name="infinite")],
        credential_kind="api_key",
        api_key="unused",
        max_steps=3,
    )

    result = await _run(env, workflow_input, [fake_run_agent_step, fake_resolve_route])

    assert result.error == "exceeded max_steps (3)"
    assert len(result.steps) == 3


async def test_agent_step_failure_is_reported_as_error(env: WorkflowEnvironment):
    from temporalio import activity

    @activity.defn(name="run_agent_step")
    async def fake_run_agent_step(input: RunAgentStepInput) -> str:
        if input.agent_name == "flaky":
            raise ValueError("provider boom")
        return f"{input.agent_name}-output"

    @activity.defn(name="resolve_route")
    async def fake_resolve_route(input: ResolveRouteInput) -> str | None:
        raise AssertionError("no router configured; resolve_route should not be called")

    workflow_input = SwarmWorkflowInput(
        task="first agent fails",
        agents=[_agent("flaky"), _agent("coder")],
        credential_kind="api_key",
        api_key="unused",
    )

    result = await _run(env, workflow_input, [fake_run_agent_step, fake_resolve_route])

    assert result.steps == []
    assert result.error is not None
    assert result.error.startswith("flaky:")


async def test_permanent_activity_error_is_not_retried(env: WorkflowEnvironment):
    """A permanent failure (here: a provider rejecting the API key) is
    raised by the activity as non-retryable — see app/durable/errors.py —
    so the workflow reports it after one attempt instead of five.
    """
    from temporalio import activity

    from app.durable.errors import classify_activity_error

    attempts = 0

    class Unauthorized(Exception):
        status_code = 401

    @activity.defn(name="run_agent_step")
    async def fake_run_agent_step(input: RunAgentStepInput) -> str:
        nonlocal attempts
        attempts += 1
        raise classify_activity_error(Unauthorized("invalid api key"))

    @activity.defn(name="resolve_route")
    async def fake_resolve_route(input: ResolveRouteInput) -> str | None:
        return None

    workflow_input = SwarmWorkflowInput(
        task="bad key",
        agents=[_agent("solo")],
        credential_kind="api_key",
        api_key="wrong",
    )

    result = await _run(env, workflow_input, [fake_run_agent_step, fake_resolve_route])

    assert attempts == 1
    assert result.error is not None
    assert result.error.startswith("solo:")


async def test_transient_activity_error_is_retried(env: WorkflowEnvironment):
    from temporalio import activity

    attempts = 0

    class RateLimited(Exception):
        status_code = 429

    @activity.defn(name="run_agent_step")
    async def fake_run_agent_step(input: RunAgentStepInput) -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RateLimited("slow down")
        return "made it"

    @activity.defn(name="resolve_route")
    async def fake_resolve_route(input: ResolveRouteInput) -> str | None:
        return None

    workflow_input = SwarmWorkflowInput(
        task="rate limited twice",
        agents=[_agent("solo")],
        credential_kind="api_key",
        api_key="k",
    )

    result = await _run(env, workflow_input, [fake_run_agent_step, fake_resolve_route])

    assert attempts == 3
    assert result.error is None
    assert result.result == "made it"


async def test_saved_credential_id_reaches_every_agent_step(env: WorkflowEnvironment):
    from temporalio import activity

    seen: list[tuple[str, str | None, str | None, str | None]] = []

    @activity.defn(name="run_agent_step")
    async def fake_run_agent_step(input: RunAgentStepInput) -> str:
        seen.append((input.credential_kind, input.credential_id, input.org_id, input.api_key))
        return f"{input.agent_name}-output"

    @activity.defn(name="resolve_route")
    async def fake_resolve_route(input: ResolveRouteInput) -> str | None:
        return None

    workflow_input = SwarmWorkflowInput(
        task="t",
        agents=[_agent("planner"), _agent("coder")],
        credential_kind="stored",
        credential_id="cred-123",
        org_id="org-a",
    )
    result = await _run(env, workflow_input, [fake_run_agent_step, fake_resolve_route])

    assert result.error is None
    assert seen == [("stored", "cred-123", "org-a", None)] * 2


async def test_payloads_in_temporal_history_are_encrypted(monkeypatch):
    """With the codec on, Temporal's own history holds only ciphertext:
    no task text, no agent output, no inline key."""
    from cryptography.fernet import Fernet
    from temporalio import activity

    from app.api import secrets
    from app.api.config import Settings
    from app.durable import codec

    key = Fernet.generate_key().decode()
    monkeypatch.setattr(codec, "get_settings", lambda: Settings(secrets_keys=key))
    monkeypatch.setattr(secrets, "get_settings", lambda: Settings(secrets_keys=key))
    secrets.reload_keys()

    @activity.defn(name="run_agent_step")
    async def fake_run_agent_step(input: RunAgentStepInput) -> str:
        assert input.api_key == "sk-inline-very-secret"  # the worker still sees it
        return "agent-output-text"

    @activity.defn(name="resolve_route")
    async def fake_resolve_route(input: ResolveRouteInput) -> str | None:
        return None

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=codec.data_converter()
    ) as encrypted_env:
        async with Worker(
            encrypted_env.client,
            task_queue=TASK_QUEUE,
            workflows=[SwarmWorkflow],
            activities=[fake_run_agent_step, fake_resolve_route],
        ):
            handle = await encrypted_env.client.start_workflow(
                SwarmWorkflow.run,
                SwarmWorkflowInput(
                    task="confidential-task-text",
                    agents=[_agent("solo")],
                    credential_kind="api_key",
                    api_key="sk-inline-very-secret",
                ),
                id=f"test-swarm-{uuid.uuid4()}",
                task_queue=TASK_QUEUE,
            )
            result = await handle.result()
            history = await handle.fetch_history()

    assert result.result == "agent-output-text"
    raw = b"".join(event.SerializeToString() for event in history.events)
    assert b"sk-inline-very-secret" not in raw
    assert b"confidential-task-text" not in raw
    assert b"agent-output-text" not in raw
    assert codec.ENCODING in raw
