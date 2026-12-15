"""Live agent events: what each agent did, recorded by the worker as it
happens (app/durable/run_events.py) and streamed by
`GET /v1/runs/{id}/events` / listed by `GET /v1/runs/{id}/timeline`.
"""

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select
from temporalio.client import WorkflowExecutionStatus
from temporalio.testing import ActivityEnvironment

from app.agents.spec import AgentSpec
from app.agents.turn import run_agent_turn
from app.api.config import Settings
from app.api.models import RunEvent
from app.durable import run_events
from app.durable.activities import (
    ResolveRouteInput,
    RunAgentStepInput,
    resolve_route,
    run_agent_step,
)
from app.durable.workflows import SwarmWorkflowResult
from app.providers import ApiKeyCredential, LLMResponse, ToolCall
from app.tools import ToolSpec, register_tool

SECRET_KEY = "sk-test-not-a-real-key-1234567890abcdef"


@pytest.fixture(autouse=True)
def _fast_event_polling(monkeypatch):
    from app.api.routers import runs

    monkeypatch.setattr(
        runs,
        "get_settings",
        lambda: Settings(run_events_poll_seconds=0, run_events_heartbeat_seconds=0.5),
    )


@pytest.fixture
def lookup_tool():
    register_tool(
        ToolSpec(
            name="live_events_lookup",
            description="d",
            parameters={"type": "object", "properties": {"q": {"type": "string"}}},
            handler=lambda args: f"found {args.get('q')} with token=abcd1234secret",
        )
    )
    return "live_events_lookup"


def _tool_then_answer_provider(tool_name: str) -> MagicMock:
    provider = MagicMock()
    provider.complete.side_effect = [
        LLMResponse(
            content="let me look",
            model="m",
            raw={},
            tool_calls=(ToolCall(id="call_1", name=tool_name, arguments={"q": "cats"}),),
        ),
        LLMResponse(content="cats are great", model="m", raw={}),
    ]
    return provider


async def _stored_events(factory) -> list[RunEvent]:
    async with factory() as session:
        return list((await session.scalars(select(RunEvent).order_by(RunEvent.id))).all())


def _step_input(tool_name: str, **overrides) -> RunAgentStepInput:
    values = dict(
        agent_name="researcher",
        model="m",
        system_prompt="the secret system prompt",
        context="Task: the task text",
        credential_kind="api_key",
        api_key=SECRET_KEY,
        tool_names=[tool_name],
        org_id="org-a",
        run_id="run-1",
        step=1,
    )
    values.update(overrides)
    return RunAgentStepInput(**values)


@patch("app.durable.activities.get_provider")
async def test_activity_records_each_step_and_tool_call_in_order(
    mock_get_provider, sqlite_session_factory, lookup_tool
):
    mock_get_provider.return_value = _tool_then_answer_provider(lookup_tool)

    result = await ActivityEnvironment().run(run_agent_step, _step_input(lookup_tool))

    assert result == "cats are great"
    events = await _stored_events(sqlite_session_factory)
    assert [e.type for e in events] == [
        "agent_started",
        "model_response",
        "tool_call",
        "tool_result",
        "model_response",
        "agent_finished",
    ]
    assert {(e.run_id, e.org_id, e.agent, e.step, e.attempt) for e in events} == {
        ("run-1", "org-a", "researcher", 1, 1)
    }
    data = [run_events.decode_payload(e.encrypted_payload) for e in events]
    assert data[0] == {"model": "m", "tools": [lookup_tool]}
    assert data[1]["tool_calls"] == [
        {"id": "call_1", "name": lookup_tool, "arguments": {"q": "cats"}}
    ]
    assert data[2] == {
        "round": 1,
        "call_id": "call_1",
        "tool": lookup_tool,
        "arguments": {"q": "cats"},
    }
    assert data[3]["outcome"] == "ok"
    assert data[3]["result"].startswith("found cats")
    assert data[4]["content"] == "cats are great"
    assert data[4]["tool_calls"] == []
    assert data[5]["output"] == "cats are great"


@patch("app.durable.activities.get_provider")
async def test_events_hold_no_key_prompt_or_task_and_are_encrypted_and_redacted(
    mock_get_provider, sqlite_session_factory, lookup_tool
):
    mock_get_provider.return_value = _tool_then_answer_provider(lookup_tool)

    await ActivityEnvironment().run(run_agent_step, _step_input(lookup_tool))

    events = await _stored_events(sqlite_session_factory)
    for event in events:
        # Encrypted at rest: nothing readable in the stored column.
        assert "cats" not in event.encrypted_payload
        decoded = json.dumps(run_events.decode_payload(event.encrypted_payload))
        assert SECRET_KEY not in decoded
        assert "the secret system prompt" not in decoded
        assert "the task text" not in decoded
    tool_result = run_events.decode_payload(events[3].encrypted_payload)
    # A secret-looking value a tool returned is redacted in the event.
    assert "abcd1234secret" not in tool_result["result"]
    assert "[REDACTED]" in tool_result["result"]


@patch("app.durable.activities.get_provider")
async def test_metadata_detail_keeps_no_content(
    mock_get_provider, sqlite_session_factory, lookup_tool, monkeypatch
):
    monkeypatch.setattr(run_events, "_detail_settings", lambda: ("metadata", 4000))
    mock_get_provider.return_value = _tool_then_answer_provider(lookup_tool)

    await ActivityEnvironment().run(run_agent_step, _step_input(lookup_tool))

    events = await _stored_events(sqlite_session_factory)
    data = [run_events.decode_payload(e.encrypted_payload) for e in events]
    flat = json.dumps(data)
    assert "cats" not in flat
    assert "let me look" not in flat
    assert data[1]["tool_calls"] == [{"id": "call_1", "name": lookup_tool}]
    assert data[1]["content_chars"] == len("let me look")
    assert data[3]["outcome"] == "ok"
    assert data[5]["output_chars"] == len("cats are great")


@patch("app.durable.activities.get_provider")
async def test_long_content_is_cut_to_the_limit(
    mock_get_provider, sqlite_session_factory, monkeypatch
):
    monkeypatch.setattr(run_events, "_detail_settings", lambda: ("full", 100))
    provider = MagicMock()
    provider.complete.return_value = LLMResponse(content="x" * 5000, model="m", raw={})
    mock_get_provider.return_value = provider

    await ActivityEnvironment().run(run_agent_step, _step_input("unused", tool_names=[]))

    events = await _stored_events(sqlite_session_factory)
    finished = run_events.decode_payload(events[-1].encrypted_payload)
    assert len(finished["output"]) <= 101


@patch("app.durable.activities.get_provider")
async def test_a_failed_turn_records_agent_failed(mock_get_provider, sqlite_session_factory):
    provider = MagicMock()
    provider.complete.side_effect = RuntimeError(f"boom api_key={SECRET_KEY}")
    mock_get_provider.return_value = provider

    with pytest.raises(Exception):  # noqa: B017 - classified by errors.py
        await ActivityEnvironment().run(run_agent_step, _step_input("x", tool_names=[]))

    events = await _stored_events(sqlite_session_factory)
    assert [e.type for e in events] == ["agent_started", "agent_failed"]
    failed = run_events.decode_payload(events[-1].encrypted_payload)
    assert failed["error_type"] == "RuntimeError"
    assert SECRET_KEY not in failed["error"]


@patch("app.durable.activities.get_provider")
async def test_no_run_id_records_nothing(mock_get_provider, sqlite_session_factory):
    provider = MagicMock()
    provider.complete.return_value = LLMResponse(content="ok", model="m", raw={})
    mock_get_provider.return_value = provider

    result = await ActivityEnvironment().run(
        run_agent_step, _step_input("x", tool_names=[], run_id=None)
    )

    assert result == "ok"
    assert await _stored_events(sqlite_session_factory) == []


@patch("app.durable.activities.get_provider")
async def test_a_failing_event_write_never_fails_the_turn(
    mock_get_provider, sqlite_session_factory, monkeypatch
):
    provider = MagicMock()
    provider.complete.return_value = LLMResponse(content="still fine", model="m", raw={})
    mock_get_provider.return_value = provider

    async def broken_write(self, pending):
        raise RuntimeError("database is down")

    monkeypatch.setattr(run_events.RunEventRecorder, "_write", broken_write)

    result = await ActivityEnvironment().run(run_agent_step, _step_input("x", tool_names=[]))
    assert result == "still fine"


async def test_resolve_route_records_the_choice(sqlite_session_factory):
    from app.agents import register_router

    register_router("live_events_router", lambda state: "reviewer")

    chosen = await ActivityEnvironment().run(
        resolve_route,
        ResolveRouteInput(
            router_name="live_events_router",
            task="t",
            steps=[{"agent": "writer", "output": "draft"}],
            step_count=1,
            run_id="run-1",
            org_id="org-a",
            agent_name="writer",
        ),
    )

    assert chosen == "reviewer"
    events = await _stored_events(sqlite_session_factory)
    assert [e.type for e in events] == ["routed"]
    assert run_events.decode_payload(events[0].encrypted_payload) == {"next_agent": "reviewer"}


def test_a_raising_event_sink_does_not_break_the_turn():
    provider = MagicMock()
    provider.complete.return_value = LLMResponse(content="answer", model="m", raw={})

    def sink(type, data):
        raise RuntimeError("viewer went away")

    answer = run_agent_turn(
        provider,
        ApiKeyCredential(api_key="k"),
        AgentSpec(name="a", model="m", system_prompt="s"),
        "c",
        on_event=sink,
    )
    assert answer == "answer"


# --- The API side ------------------------------------------------------------


def _parse(body: str) -> list[dict]:
    events = []
    for block in body.split("\n\n"):
        lines = [line for line in block.splitlines() if line and not line.startswith(":")]
        if not lines:
            continue
        fields = dict(line.split(": ", 1) for line in lines)
        events.append(
            {"id": fields.get("id"), "event": fields["event"], "data": json.loads(fields["data"])}
        )
    return events


async def _start_run(api_client, mock_client_cls) -> tuple[str, AsyncMock]:
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)
    swarm = await api_client.post(
        "/v1/swarms",
        json={"name": "s", "agents": [{"name": "a", "model": "m", "system_prompt": "s"}]},
    )
    run = await api_client.post(
        f"/v1/swarms/{swarm.json()['id']}/runs",
        json={"task": "t", "credential": {"kind": "api_key", "api_key": "k"}},
    )
    return run.json()["id"], mock_client


async def _add_event(factory, run_id, type, data, org_id="org-test", agent="a", step=1) -> int:
    async with factory() as session:
        event = RunEvent(
            run_id=run_id,
            org_id=org_id,
            type=type,
            agent=agent,
            step=step,
            attempt=1,
            encrypted_payload=run_events.encode_payload(data),
            created_at=datetime.now(timezone.utc),
        )
        session.add(event)
        await session.commit()
        return event.id


@patch("app.api.service.Client")
async def test_start_run_passes_the_run_id_to_the_workflow(mock_client_cls, api_client):
    run_id, mock_client = await _start_run(api_client, mock_client_cls)
    workflow_input = mock_client.start_workflow.call_args.args[1]
    assert workflow_input.run_id == run_id


@patch("app.api.service.Client")
async def test_stream_replays_agent_events_then_sends_the_final_status(
    mock_client_cls, api_client, sqlite_session_factory
):
    run_id, mock_client = await _start_run(api_client, mock_client_cls)
    await _add_event(sqlite_session_factory, run_id, "agent_started", {"model": "m"})
    await _add_event(sqlite_session_factory, run_id, "tool_call", {"tool": "search"})

    handle = AsyncMock()
    describes = iter(
        [WorkflowExecutionStatus.RUNNING, WorkflowExecutionStatus.RUNNING]
        + [WorkflowExecutionStatus.COMPLETED] * 5
    )

    async def describe():
        status = next(describes)
        if status == WorkflowExecutionStatus.COMPLETED:
            # Written just before the workflow finished.
            if not getattr(describe, "added", False):
                describe.added = True
                await _add_event(sqlite_session_factory, run_id, "agent_finished", {"output": "o"})
        return MagicMock(status=status)

    handle.describe = describe
    handle.result = AsyncMock(return_value=SwarmWorkflowResult(result="o"))
    mock_client.get_workflow_handle = MagicMock(return_value=handle)

    resp = await api_client.get(f"/v1/runs/{run_id}/events")

    events = _parse(resp.text)
    assert [e["event"] for e in events] == [
        "run",
        "agent_started",
        "tool_call",
        "agent_finished",
        "run",
    ]
    assert events[-1]["data"]["status"] == "succeeded"
    assert events[2]["data"]["data"] == {"tool": "search"}
    assert events[2]["data"]["agent"] == "a"
    ids = [int(e["id"]) for e in events if e["id"]]
    assert ids == sorted(ids)


@patch("app.api.service.Client")
async def test_stream_resumes_after_last_event_id(
    mock_client_cls, api_client, sqlite_session_factory
):
    run_id, mock_client = await _start_run(api_client, mock_client_cls)
    first = await _add_event(sqlite_session_factory, run_id, "agent_started", {})
    await _add_event(sqlite_session_factory, run_id, "agent_finished", {"output": "o"})
    handle = AsyncMock()
    handle.describe = AsyncMock(return_value=MagicMock(status=WorkflowExecutionStatus.COMPLETED))
    handle.result = AsyncMock(return_value=SwarmWorkflowResult(result="o"))
    mock_client.get_workflow_handle = MagicMock(return_value=handle)

    resp = await api_client.get(f"/v1/runs/{run_id}/events", headers={"Last-Event-ID": str(first)})

    assert [e["event"] for e in _parse(resp.text)] == ["run", "agent_finished"]
    resp = await api_client.get(f"/v1/runs/{run_id}/events?after=0")
    assert [e["event"] for e in _parse(resp.text)] == ["run", "agent_started", "agent_finished"]


@patch("app.api.service.Client")
async def test_timeline_lists_events_and_pages(mock_client_cls, api_client, sqlite_session_factory):
    run_id, mock_client = await _start_run(api_client, mock_client_cls)
    first = await _add_event(sqlite_session_factory, run_id, "agent_started", {"model": "m"})
    await _add_event(sqlite_session_factory, run_id, "agent_finished", {"output": "o"})
    handle = AsyncMock()
    handle.describe = AsyncMock(return_value=MagicMock(status=WorkflowExecutionStatus.RUNNING))
    mock_client.get_workflow_handle = MagicMock(return_value=handle)

    resp = await api_client.get(f"/v1/runs/{run_id}/timeline")
    assert resp.status_code == 200
    assert [e["type"] for e in resp.json()] == ["agent_started", "agent_finished"]
    assert resp.json()[0]["data"] == {"model": "m"}

    resp = await api_client.get(f"/v1/runs/{run_id}/timeline?after={first}")
    assert [e["type"] for e in resp.json()] == ["agent_finished"]


@patch("app.api.service.Client")
async def test_another_org_sees_neither_the_stream_nor_the_timeline(
    mock_client_cls, api_client, sqlite_session_factory, make_token
):
    run_id, _ = await _start_run(api_client, mock_client_cls)
    await _add_event(sqlite_session_factory, run_id, "agent_started", {})
    other = {"Authorization": f"Bearer {make_token(org_id='org-other')}"}

    assert (await api_client.get(f"/v1/runs/{run_id}/timeline", headers=other)).status_code == 404
    assert (await api_client.get(f"/v1/runs/{run_id}/events", headers=other)).status_code == 404


@patch("app.api.service.Client")
async def test_events_stored_under_another_org_are_never_listed(
    mock_client_cls, api_client, sqlite_session_factory
):
    run_id, mock_client = await _start_run(api_client, mock_client_cls)
    await _add_event(sqlite_session_factory, run_id, "agent_started", {"x": 1}, org_id="org-x")
    handle = AsyncMock()
    handle.describe = AsyncMock(return_value=MagicMock(status=WorkflowExecutionStatus.RUNNING))
    mock_client.get_workflow_handle = MagicMock(return_value=handle)

    resp = await api_client.get(f"/v1/runs/{run_id}/timeline")
    assert resp.json() == []


async def test_viewer_role_can_read_the_timeline(api_client, make_token, sqlite_session_factory):
    viewer = {"Authorization": f"Bearer {make_token(roles=('viewer',))}"}
    resp = await api_client.get("/v1/runs/no-such-run/timeline", headers=viewer)
    assert resp.status_code == 404  # allowed in, just nothing there
