"""HTTP-level tests for the API layer, against an in-memory SQLite DB and a
mocked Temporal client (Temporal's own correctness is covered elsewhere —
test_durable_workflows_integration.py — against a real time-skipping
server; these tests are about the API's own routing, validation, and
status-mapping logic).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from temporalio.client import WorkflowExecutionStatus

from app.durable.workflows import SwarmWorkflowResult


def _make_swarm_payload(**overrides):
    payload = {
        "name": "test-swarm",
        "description": "a test swarm",
        "agents": [{"name": "planner", "model": "m", "system_prompt": "s"}],
    }
    payload.update(overrides)
    return payload


async def test_create_and_get_swarm(api_client):
    create_resp = await api_client.post("/v1/swarms", json=_make_swarm_payload())
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["name"] == "test-swarm"
    assert created["agents"][0]["name"] == "planner"
    assert created["max_steps"] == 50

    get_resp = await api_client.get(f"/v1/swarms/{created['id']}")
    assert get_resp.status_code == 200
    assert get_resp.json() == created


async def test_get_unknown_swarm_is_404(api_client):
    resp = await api_client.get("/v1/swarms/does-not-exist")
    assert resp.status_code == 404


async def test_list_swarms(api_client):
    await api_client.post("/v1/swarms", json=_make_swarm_payload(name="s1"))
    await api_client.post("/v1/swarms", json=_make_swarm_payload(name="s2"))

    resp = await api_client.get("/v1/swarms")
    assert resp.status_code == 200
    names = {swarm["name"] for swarm in resp.json()}
    assert names == {"s1", "s2"}


async def test_create_swarm_requires_at_least_one_agent(api_client):
    resp = await api_client.post("/v1/swarms", json=_make_swarm_payload(agents=[]))
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "credential",
    [
        {"kind": "api_key"},  # missing api_key
        {"kind": "subscription", "subscription_provider": "openai"},  # missing access_token
        {"kind": "local"},  # missing api_base
    ],
)
async def test_run_rejects_incomplete_credential(api_client, credential):
    create_resp = await api_client.post("/v1/swarms", json=_make_swarm_payload())
    swarm_id = create_resp.json()["id"]

    resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs", json={"task": "do it", "credential": credential}
    )
    assert resp.status_code == 422


async def test_start_run_for_unknown_swarm_is_404(api_client):
    resp = await api_client.post(
        "/v1/swarms/does-not-exist/runs",
        json={"task": "do it", "credential": {"kind": "api_key", "api_key": "k"}},
    )
    assert resp.status_code == 404


async def test_list_runs_for_unknown_swarm_is_404(api_client):
    resp = await api_client.get("/v1/swarms/does-not-exist/runs")
    assert resp.status_code == 404


@patch("app.api.service.Client")
async def test_start_run_submits_workflow_and_persists_it(mock_client_cls, api_client):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    create_resp = await api_client.post("/v1/swarms", json=_make_swarm_payload())
    swarm_id = create_resp.json()["id"]

    run_resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs",
        json={"task": "do it", "credential": {"kind": "api_key", "api_key": "sk-test"}},
    )
    assert run_resp.status_code == 201
    run = run_resp.json()
    assert run["status"] == "running"
    assert run["swarm_id"] == swarm_id
    assert run["temporal_workflow_id"]

    mock_client.start_workflow.assert_awaited_once()
    _, call_kwargs = mock_client.start_workflow.call_args
    workflow_input = mock_client.start_workflow.call_args.args[1]
    assert workflow_input.task == "do it"
    assert workflow_input.credential_kind == "api_key"
    assert workflow_input.api_key == "sk-test"
    assert call_kwargs["id"] == run["temporal_workflow_id"]

    list_resp = await api_client.get(f"/v1/swarms/{swarm_id}/runs")
    assert [r["id"] for r in list_resp.json()] == [run["id"]]


@patch("app.api.service.Client")
async def test_get_run_syncs_succeeded_status_from_temporal(mock_client_cls, api_client):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    create_resp = await api_client.post("/v1/swarms", json=_make_swarm_payload())
    swarm_id = create_resp.json()["id"]
    run_resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs",
        json={"task": "do it", "credential": {"kind": "api_key", "api_key": "sk-test"}},
    )
    run_id = run_resp.json()["id"]

    handle = AsyncMock()
    handle.describe = AsyncMock(
        return_value=MagicMock(status=WorkflowExecutionStatus.COMPLETED)
    )
    handle.result = AsyncMock(
        return_value=SwarmWorkflowResult(steps=[], result="done!", error=None)
    )
    mock_client.get_workflow_handle = MagicMock(return_value=handle)

    get_resp = await api_client.get(f"/v1/runs/{run_id}")
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body["status"] == "succeeded"
    assert body["result"] == "done!"
    assert body["error"] is None


@patch("app.api.service.Client")
async def test_get_run_syncs_failed_status_from_temporal(mock_client_cls, api_client):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    create_resp = await api_client.post("/v1/swarms", json=_make_swarm_payload())
    swarm_id = create_resp.json()["id"]
    run_resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs",
        json={"task": "do it", "credential": {"kind": "api_key", "api_key": "sk-test"}},
    )
    run_id = run_resp.json()["id"]

    handle = AsyncMock()
    handle.describe = AsyncMock(return_value=MagicMock(status=WorkflowExecutionStatus.TERMINATED))
    mock_client.get_workflow_handle = MagicMock(return_value=handle)

    get_resp = await api_client.get(f"/v1/runs/{run_id}")
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body["status"] == "failed"
    assert "TERMINATED" in body["error"]


async def test_get_unknown_run_is_404(api_client):
    resp = await api_client.get("/v1/runs/does-not-exist")
    assert resp.status_code == 404


async def test_healthz(api_client):
    resp = await api_client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
