"""Live run status: `GET /v1/runs/{id}/events` (Server-Sent Events), and
the conditional status update that keeps concurrent readers of the same
run from firing its outbound webhooks more than once.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from temporalio.client import WorkflowExecutionStatus

from app.api import service
from app.api.config import Settings
from app.api.models import RunStatus
from app.durable.workflows import SwarmWorkflowResult


@pytest.fixture(autouse=True)
def _fast_event_polling(monkeypatch):
    from app.api.routers import runs

    monkeypatch.setattr(
        runs,
        "get_settings",
        lambda: Settings(run_events_poll_seconds=0, run_events_heartbeat_seconds=0.5),
    )


def _parse_events(body: str) -> list[dict]:
    events = []
    for block in body.split("\n\n"):
        lines = [line for line in block.splitlines() if line and not line.startswith(":")]
        if not lines:
            continue
        fields = dict(line.split(": ", 1) for line in lines)
        events.append({"event": fields["event"], "data": json.loads(fields["data"])})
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


@patch("app.api.service.Client")
async def test_event_stream_sends_each_status_change_then_closes(mock_client_cls, api_client):
    run_id, mock_client = await _start_run(api_client, mock_client_cls)

    handle = AsyncMock()
    handle.describe = AsyncMock(
        side_effect=[
            MagicMock(status=WorkflowExecutionStatus.RUNNING),  # the initial read
            MagicMock(status=WorkflowExecutionStatus.RUNNING),  # first poll: no change
            MagicMock(status=WorkflowExecutionStatus.COMPLETED),
        ]
    )
    handle.result = AsyncMock(return_value=SwarmWorkflowResult(result="done!"))
    mock_client.get_workflow_handle = MagicMock(return_value=handle)

    resp = await api_client.get(f"/v1/runs/{run_id}/events")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = _parse_events(resp.text)
    assert [e["event"] for e in events] == ["run", "run"]
    assert [e["data"]["status"] for e in events] == ["running", "succeeded"]
    assert events[-1]["data"]["result"] == "done!"


@patch("app.api.service.Client")
async def test_event_stream_for_finished_run_sends_once_and_closes(mock_client_cls, api_client):
    run_id, mock_client = await _start_run(api_client, mock_client_cls)
    handle = AsyncMock()
    handle.describe = AsyncMock(return_value=MagicMock(status=WorkflowExecutionStatus.TERMINATED))
    mock_client.get_workflow_handle = MagicMock(return_value=handle)

    resp = await api_client.get(f"/v1/runs/{run_id}/events")

    events = _parse_events(resp.text)
    assert len(events) == 1
    assert events[0]["data"]["status"] == "failed"


async def test_event_stream_for_unknown_run_is_404(api_client):
    resp = await api_client.get("/v1/runs/does-not-exist/events")
    assert resp.status_code == 404


async def test_event_stream_of_another_orgs_run_is_404(api_client, make_token):
    with patch("app.api.service.Client") as mock_client_cls:
        run_id, mock_client = await _start_run(api_client, mock_client_cls)
    resp = await api_client.get(
        f"/v1/runs/{run_id}/events",
        headers={"Authorization": f"Bearer {make_token(org_id='org-other')}"},
    )
    assert resp.status_code == 404


@patch("app.api.service.Client")
async def test_concurrent_syncs_finish_the_run_and_notify_only_once(
    mock_client_cls, api_client, sqlite_session_factory
):
    run_id, mock_client = await _start_run(api_client, mock_client_cls)
    handle = AsyncMock()
    handle.describe = AsyncMock(return_value=MagicMock(status=WorkflowExecutionStatus.COMPLETED))
    handle.result = AsyncMock(return_value=SwarmWorkflowResult(result="done!"))
    mock_client.get_workflow_handle = MagicMock(return_value=handle)

    with patch.object(service, "_notify_outbound_webhooks", AsyncMock()) as notify:
        # Two readers (say an SSE stream and a GET) both loaded the run
        # while it was still running, then each syncs it from Temporal.
        async with sqlite_session_factory() as first, sqlite_session_factory() as second:
            run_a = await first.get(service.Run, run_id)
            run_b = await second.get(service.Run, run_id)
            assert run_a.status == run_b.status == RunStatus.running

            await service._sync_run_from_temporal(first, run_a)
            await service._sync_run_from_temporal(second, run_b)

    assert notify.await_count == 1
    assert run_a.status == run_b.status == RunStatus.succeeded
    assert run_b.result == "done!"


@patch("app.api.service.Client")
async def test_event_stream_sends_keep_alive_while_nothing_changes(
    mock_client_cls, api_client, monkeypatch
):
    from app.api.routers import runs

    monkeypatch.setattr(
        runs,
        "get_settings",
        lambda: Settings(run_events_poll_seconds=0, run_events_heartbeat_seconds=0),
    )
    run_id, mock_client = await _start_run(api_client, mock_client_cls)
    handle = AsyncMock()
    handle.describe = AsyncMock(
        side_effect=[
            MagicMock(status=WorkflowExecutionStatus.RUNNING),
            MagicMock(status=WorkflowExecutionStatus.RUNNING),
            MagicMock(status=WorkflowExecutionStatus.FAILED),
        ]
    )
    mock_client.get_workflow_handle = MagicMock(return_value=handle)

    resp = await api_client.get(f"/v1/runs/{run_id}/events")

    assert ": keep-alive" in resp.text
    assert [e["data"]["status"] for e in _parse_events(resp.text)] == ["running", "failed"]
