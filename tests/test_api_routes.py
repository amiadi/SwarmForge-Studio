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


async def test_me_reports_caller_identity(api_client):
    resp = await api_client.get("/v1/me")
    assert resp.status_code == 200
    body = resp.json()
    assert body["user_id"] == "user-test"
    assert body["org_id"] == "org-test"
    assert body["roles"] == ["admin"]


async def test_no_bearer_token_is_401(api_client):
    resp = await api_client.get("/v1/swarms", headers={"Authorization": ""})
    assert resp.status_code == 401


async def test_malformed_bearer_token_is_401(api_client):
    resp = await api_client.get(
        "/v1/swarms", headers={"Authorization": "Bearer not-a-real-jwt"}
    )
    assert resp.status_code == 401


async def test_viewer_role_cannot_create_swarm(api_client, make_token):
    viewer_token = make_token(roles=("viewer",))
    resp = await api_client.post(
        "/v1/swarms",
        json=_make_swarm_payload(),
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    assert resp.status_code == 403


async def test_viewer_role_can_list_swarms(api_client, make_token):
    viewer_token = make_token(roles=("viewer",))
    resp = await api_client.get("/v1/swarms", headers={"Authorization": f"Bearer {viewer_token}"})
    assert resp.status_code == 200


async def test_swarms_are_isolated_between_orgs(api_client, make_token):
    org_a_token = make_token(org_id="org-a")
    org_b_token = make_token(org_id="org-b")

    create_resp = await api_client.post(
        "/v1/swarms",
        json=_make_swarm_payload(name="org-a-swarm"),
        headers={"Authorization": f"Bearer {org_a_token}"},
    )
    swarm_id = create_resp.json()["id"]

    # org-b can't see it at all...
    list_resp = await api_client.get(
        "/v1/swarms", headers={"Authorization": f"Bearer {org_b_token}"}
    )
    assert list_resp.json() == []

    # ...and a direct fetch by id is a 404, not a 403 — org-b shouldn't
    # learn that a swarm with this id exists in some other org.
    get_resp = await api_client.get(
        f"/v1/swarms/{swarm_id}", headers={"Authorization": f"Bearer {org_b_token}"}
    )
    assert get_resp.status_code == 404

    # org-a can still see its own.
    own_get_resp = await api_client.get(
        f"/v1/swarms/{swarm_id}", headers={"Authorization": f"Bearer {org_a_token}"}
    )
    assert own_get_resp.status_code == 200


async def test_same_swarm_name_allowed_in_different_orgs(api_client, make_token):
    org_a_token = make_token(org_id="org-a")
    org_b_token = make_token(org_id="org-b")

    resp_a = await api_client.post(
        "/v1/swarms",
        json=_make_swarm_payload(name="shared-name"),
        headers={"Authorization": f"Bearer {org_a_token}"},
    )
    resp_b = await api_client.post(
        "/v1/swarms",
        json=_make_swarm_payload(name="shared-name"),
        headers={"Authorization": f"Bearer {org_b_token}"},
    )
    assert resp_a.status_code == 201
    assert resp_b.status_code == 201


async def test_list_swarms_pages_with_limit_offset_and_total_header(api_client):
    for i in range(5):
        await api_client.post("/v1/swarms", json=_make_swarm_payload(name=f"s{i}"))

    first = await api_client.get("/v1/swarms", params={"limit": 2})
    assert first.status_code == 200
    assert first.headers["X-Total-Count"] == "5"
    assert len(first.json()) == 2

    rest = await api_client.get("/v1/swarms", params={"limit": 10, "offset": 2})
    assert rest.headers["X-Total-Count"] == "5"
    assert len(rest.json()) == 3

    all_ids = [s["id"] for s in first.json()] + [s["id"] for s in rest.json()]
    assert len(set(all_ids)) == 5  # no row repeated or skipped across pages


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 501}, {"offset": -1}])
async def test_list_swarms_rejects_out_of_range_paging(api_client, params):
    resp = await api_client.get("/v1/swarms", params=params)
    assert resp.status_code == 422


@patch("app.api.service.Client")
async def test_list_runs_pages_with_limit_offset_and_total_header(mock_client_cls, api_client):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    swarm_id = (await api_client.post("/v1/swarms", json=_make_swarm_payload())).json()["id"]
    for i in range(3):
        await api_client.post(
            f"/v1/swarms/{swarm_id}/runs",
            json={"task": f"t{i}", "credential": {"kind": "api_key", "api_key": "k"}},
        )

    page = await api_client.get(f"/v1/swarms/{swarm_id}/runs", params={"limit": 2, "offset": 1})
    assert page.status_code == 200
    assert page.headers["X-Total-Count"] == "3"
    assert len(page.json()) == 2


async def test_readyz_ok_when_postgres_and_temporal_answer(api_client):
    temporal = MagicMock()
    temporal.service_client.check_health = AsyncMock(return_value=True)
    with patch("app.api.main.Client.connect", AsyncMock(return_value=temporal)):
        resp = await api_client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "checks": {"postgres": "ok", "temporal": "ok"}}


async def test_readyz_503_names_the_dependency_that_is_down(api_client):
    with patch(
        "app.api.main.Client.connect", AsyncMock(side_effect=RuntimeError("connection refused"))
    ):
        resp = await api_client.get("/readyz")
    assert resp.status_code == 503
    body = resp.json()
    assert body == {
        "status": "unavailable",
        "checks": {"postgres": "ok", "temporal": "unavailable"},
    }
    assert "connection refused" not in resp.text  # unauthenticated: no error details


async def test_readyz_treats_a_hanging_dependency_as_unavailable(api_client, monkeypatch):
    import asyncio

    from app.api import main

    async def hang() -> None:
        await asyncio.sleep(10)

    monkeypatch.setattr(main, "READINESS_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setitem(main.READINESS_CHECKS, "temporal", hang)
    resp = await api_client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["checks"]["temporal"] == "unavailable"


async def test_healthz_stays_up_when_dependencies_are_down(api_client):
    with patch("app.api.main.Client.connect", AsyncMock(side_effect=RuntimeError("down"))):
        resp = await api_client.get("/healthz")
    assert resp.status_code == 200
