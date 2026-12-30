"""How long one agent turn may take: the swarm's setting, the clock the
turn runs against, and how a worker that died is noticed.
"""

import asyncio
import threading
import time
import uuid
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from temporalio import activity
from temporalio.client import WorkflowHistory
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment
from temporalio.worker import Replayer, UnsandboxedWorkflowRunner, Worker

from app.agents.spec import AgentSpec
from app.agents.turn import TurnLimit, TurnStopped, TurnTimedOut, run_agent_turn
from app.api.config import Settings
from app.durable import activities, workflows
from app.durable.activities import RunAgentStepInput, run_agent_step
from app.durable.workflows import SwarmAgentConfig, SwarmWorkflow, SwarmWorkflowInput
from app.providers import (
    ApiKeyCredential,
    LLMMessage,
    LLMResponse,
    LocalCredential,
    ToolCall,
    get_provider,
)
from app.tools import ToolSpec, register_tool

CREDENTIAL = ApiKeyCredential(api_key="k")
ANSWER = LLMResponse(content="done", model="m", raw={})


def _calls(*names: str) -> LLMResponse:
    calls = tuple(ToolCall(id=f"c{i}", name=n, arguments={}) for i, n in enumerate(names))
    return LLMResponse(content="", model="m", raw={}, tool_calls=calls)


def _input(**extra) -> RunAgentStepInput:
    return RunAgentStepInput(
        agent_name="a",
        model="m",
        system_prompt="s",
        context="c",
        credential_kind="api_key",
        api_key="k",
        **extra,
    )


# --- the turn's clock ---------------------------------------------------------


def test_a_model_call_gets_only_the_time_that_is_left():
    provider = MagicMock()
    provider.complete.side_effect = [_calls("wait"), ANSWER]
    tool = ToolSpec("wait", "", {}, lambda _: time.sleep(0.2) or "ok")
    agent = AgentSpec(name="a", model="m", system_prompt="s", tools=[tool])

    assert run_agent_turn(provider, CREDENTIAL, agent, "t", limit=TurnLimit(30)) == "done"

    first, second = (c.kwargs["timeout"] for c in provider.complete.call_args_list)
    assert 29 < first <= 30
    assert second <= first - 0.2


def test_without_a_limit_the_model_call_keeps_its_own_timeout():
    provider = MagicMock()
    provider.complete.return_value = ANSWER
    run_agent_turn(provider, CREDENTIAL, AgentSpec(name="a", model="m", system_prompt="s"), "t")
    assert "timeout" not in provider.complete.call_args.kwargs


@pytest.mark.parametrize("ending", ["time is up", "nobody waits"])
def test_a_turn_that_is_over_starts_no_more_tool_calls(ending):
    limit = TurnLimit(0.1 if ending == "time is up" else None)
    ran = []

    def first(_):
        ran.append("first")
        time.sleep(0.15)
        if ending == "nobody waits":
            limit.stop()
        return "ok"

    tools = [
        ToolSpec("first", "", {}, first),
        ToolSpec("second", "", {}, lambda _: ran.append("second") or "ok"),
    ]
    provider = MagicMock()
    provider.complete.return_value = _calls("first", "second")
    agent = AgentSpec(name="a", model="m", system_prompt="s", tools=tools)

    with pytest.raises(TurnTimedOut if ending == "time is up" else TurnStopped):
        run_agent_turn(provider, CREDENTIAL, agent, "t", limit=limit)
    assert ran == ["first"]
    assert provider.complete.call_count == 1


@pytest.mark.parametrize("model, path", [("openai/m", "/v1"), ("ollama/m", "")])
def test_a_slow_local_server_gets_the_request_once(model, path):
    """The OpenAI client would send it three times, and the server would
    work on all three."""
    requests = []

    class Slow(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            requests.append(self.path)
            time.sleep(1.5)

        def do_GET(self):  # noqa: N802
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    credential = LocalCredential(api_base=f"http://127.0.0.1:{server.server_port}{path}")
    try:
        with pytest.raises(Exception, match="(?i)time"):
            get_provider(credential).complete(
                model, [LLMMessage(role="user", content="x")], credential, timeout=0.5
            )
        time.sleep(1.5)  # a retry would have come by now
    finally:
        server.shutdown()
    assert len(requests) == 1


# --- the activity -------------------------------------------------------------


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(activities, "LIMIT_CHECK_SECONDS", 0.05)
    monkeypatch.setattr(activities, "HEARTBEAT_SECONDS", 0.1)


async def test_a_model_that_never_answers_ends_the_turn_with_a_clear_reason(quick):
    release = threading.Event()
    provider = MagicMock()
    provider.complete.side_effect = lambda **_: release.wait(10) and ANSWER

    started = time.monotonic()
    with (
        patch("app.durable.activities.get_provider", return_value=provider),
        pytest.raises(ApplicationError) as caught,
    ):
        await ActivityEnvironment().run(run_agent_step, _input(turn_timeout_seconds=1))
    release.set()

    assert time.monotonic() - started < 5
    assert caught.value.non_retryable  # it would take as long again
    assert "this swarm allows" in str(caught.value)


async def test_a_model_timeout_at_the_end_is_reported_as_the_turns(quick):
    def late(**kwargs):
        time.sleep(kwargs["timeout"] + 0.01)
        raise TimeoutError("read timed out")

    provider = MagicMock()
    provider.complete.side_effect = late
    with (
        patch("app.durable.activities.get_provider", return_value=provider),
        pytest.raises(ApplicationError, match="this swarm allows"),
    ):
        await ActivityEnvironment().run(run_agent_step, _input(turn_timeout_seconds=1))


async def test_an_early_failure_is_still_retried(quick):
    provider = MagicMock()
    provider.complete.side_effect = TimeoutError("connection timed out")
    with (
        patch("app.durable.activities.get_provider", return_value=provider),
        pytest.raises(TimeoutError),
    ):
        await ActivityEnvironment().run(run_agent_step, _input(turn_timeout_seconds=60))


async def test_time_running_out_in_the_middle_of_a_write_says_so(quick, sqlite_session_factory):
    release = threading.Event()
    name = "turn_timeout_send"
    register_tool(
        ToolSpec(
            name,
            "",
            {},
            lambda _: release.wait(10) and "sent",
            permissions=frozenset({"external_write"}),
        )
    )
    provider = MagicMock()
    provider.complete.return_value = _calls(name)
    with (
        patch("app.durable.activities.get_provider", return_value=provider),
        pytest.raises(ApplicationError, match=f"in the middle of '{name}'") as caught,
    ):
        await ActivityEnvironment().run(
            run_agent_step,
            _input(
                turn_timeout_seconds=1, tool_names=[name], run_id="run-1", org_id="org-a", step=1
            ),
        )
    release.set()
    assert caught.value.non_retryable


async def test_a_turn_sends_heartbeats_while_the_model_works(quick):
    beats = []
    env = ActivityEnvironment()
    env.on_heartbeat = lambda *_: beats.append(1)
    provider = MagicMock()
    provider.complete.side_effect = lambda **_: time.sleep(0.6) or ANSWER
    with patch("app.durable.activities.get_provider", return_value=provider):
        assert await env.run(run_agent_step, _input(turn_timeout_seconds=60)) == "done"
    assert len(beats) >= 3


async def test_a_cancelled_turn_makes_no_more_model_calls(quick):
    in_tool, release = threading.Event(), threading.Event()
    name = "turn_timeout_wait"
    register_tool(ToolSpec(name, "", {}, lambda _: in_tool.set() or release.wait(10) and "ok"))
    provider = MagicMock()
    provider.complete.return_value = _calls(name)
    env = ActivityEnvironment()
    with patch("app.durable.activities.get_provider", return_value=provider):
        running = asyncio.ensure_future(env.run(run_agent_step, _input(tool_names=[name])))
        await asyncio.to_thread(in_tool.wait, 5)
        env.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        release.set()
        await asyncio.sleep(0.2)
    assert provider.complete.call_count == 1


# --- the workflow -------------------------------------------------------------


def _workflow_input(**extra) -> SwarmWorkflowInput:
    agent = SwarmAgentConfig(name="a", model="m", system_prompt="s")
    return SwarmWorkflowInput(
        task="t", agents=[agent], credential_kind="api_key", api_key="k", **extra
    )


async def _run(step, data: SwarmWorkflowInput):
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        # Unsandboxed, so the shorter heartbeat timeout set here is seen.
        Worker(
            env.client,
            task_queue="q",
            workflows=[SwarmWorkflow],
            activities=[step],
            workflow_runner=UnsandboxedWorkflowRunner(),
        ),
    ):
        return await env.client.execute_workflow(
            SwarmWorkflow.run, data, id=f"w-{uuid.uuid4()}", task_queue="q"
        )


async def test_the_swarms_limit_reaches_the_turn():
    seen = []

    @activity.defn(name="run_agent_step")
    async def step(input: RunAgentStepInput) -> str:
        info = activity.info()
        seen.append(
            (input.turn_timeout_seconds, info.start_to_close_timeout, info.heartbeat_timeout)
        )
        return "ok"

    await _run(step, _workflow_input(turn_timeout_seconds=1200))
    await _run(step, _workflow_input())
    assert [s[0] for s in seen] == [1200, 300]
    # Temporal's own limit is only a backstop behind the turn's clock.
    assert all(s[1] > timedelta(seconds=s[0]) for s in seen)
    assert all(s[2] == timedelta(seconds=60) for s in seen)


async def test_a_dead_workers_turn_is_given_to_another_long_before_its_limit(monkeypatch):
    monkeypatch.setattr(workflows, "HEARTBEAT_TIMEOUT", timedelta(seconds=1))
    attempts = []

    @activity.defn(name="run_agent_step")
    async def step(input: RunAgentStepInput) -> str:
        attempts.append(activity.info().attempt)
        if len(attempts) == 1:  # the worker is gone: no answer, no heartbeat
            activity.raise_complete_async()
        return "from the next worker"

    started = time.monotonic()
    result = await _run(step, _workflow_input(turn_timeout_seconds=3600))
    assert result.result == "from the next worker"
    assert attempts == [1, 2]
    assert time.monotonic() - started < 30


async def test_a_slow_turn_on_a_live_worker_isnt_taken_away(monkeypatch, quick):
    monkeypatch.setattr(workflows, "HEARTBEAT_TIMEOUT", timedelta(seconds=1))
    provider = MagicMock()
    provider.complete.side_effect = lambda **_: time.sleep(3) or ANSWER
    with patch("app.durable.activities.get_provider", return_value=provider):
        result = await _run(run_agent_step, _workflow_input(turn_timeout_seconds=60))
    assert result.result == "done", result.error
    assert provider.complete.call_count == 1


async def test_a_run_started_before_the_change_carries_on():
    """The history was recorded with the code of commit 9be654c: replaying
    it fails if the workflow no longer makes the same decisions."""
    history = Path(__file__).parent / "data" / "workflow_history_before_0022.json"
    await Replayer(workflows=[SwarmWorkflow]).replay_workflow(
        WorkflowHistory.from_json("old-run", history.read_text())
    )


# --- the swarm's setting ------------------------------------------------------

AGENT = {"name": "writer", "model": "m", "system_prompt": "write"}


@pytest.fixture
def maximum(monkeypatch):
    def set_to(seconds: int) -> None:
        settings = Settings(max_turn_timeout_seconds=seconds)
        monkeypatch.setattr("app.api.service.get_settings", lambda: settings)

    return set_to


async def _create(api_client, **extra):
    return await api_client.post("/v1/swarms", json={"name": "s", "agents": [AGENT], **extra})


async def test_a_swarm_keeps_its_turn_time(api_client):
    created = await _create(api_client, turn_timeout_seconds=1200)
    assert created.status_code == 201, created.text
    url = f"/v1/swarms/{created.json()['id']}"
    assert (await api_client.get(url)).json()["turn_timeout_seconds"] == 1200

    patched = await api_client.patch(url, json={"turn_timeout_seconds": 900})
    assert patched.json()["turn_timeout_seconds"] == 900
    assert patched.json()["version"] == 2
    events = (await api_client.get("/v1/audit/events?action=swarm.update")).json()
    assert events[0]["details"]["changed"] == ["turn_timeout_seconds"]

    replaced = await api_client.put(url, json={"name": "s", "agents": [AGENT]})
    assert replaced.json()["turn_timeout_seconds"] == 300  # not sent: the default


async def test_a_turn_time_out_of_range_is_refused(api_client):
    for seconds in (0, 59, None):
        assert (await _create(api_client, turn_timeout_seconds=seconds)).status_code == 422
    too_long = await _create(api_client, turn_timeout_seconds=3601)
    assert too_long.status_code == 422
    assert "at most 3600" in too_long.json()["detail"]

    swarm = (await _create(api_client)).json()
    url = f"/v1/swarms/{swarm['id']}"
    resp = await api_client.patch(url, json={"turn_timeout_seconds": 3601})
    assert resp.status_code == 422
    assert (await api_client.get(url)).json()["turn_timeout_seconds"] == 300


@patch("app.api.service.Client")
async def test_a_lowered_maximum_reaches_swarms_saved_before(mock_client_cls, api_client, maximum):
    client = AsyncMock()
    client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=client)
    swarm = (await _create(api_client, turn_timeout_seconds=3000)).json()
    url = f"/v1/swarms/{swarm['id']}"

    maximum(120)
    run = {"task": "t", "credential": {"kind": "api_key", "api_key": "k"}}
    assert (await api_client.post(f"{url}/runs", json=run)).status_code < 300
    assert client.start_workflow.call_args.args[1].turn_timeout_seconds == 120

    # It can still be edited, sent whole with the value it already has.
    whole = {"name": "renamed", "agents": [AGENT], "turn_timeout_seconds": 3000}
    assert (await api_client.put(url, json=whole)).status_code == 200


async def test_the_default_gives_way_to_a_lower_maximum(api_client, maximum):
    maximum(120)
    assert (await _create(api_client)).json()["turn_timeout_seconds"] == 120


async def test_the_interface_is_told_the_maximum(api_client):
    assert (await api_client.get("/app/config.json")).json()["max_turn_timeout_seconds"] == 3600
