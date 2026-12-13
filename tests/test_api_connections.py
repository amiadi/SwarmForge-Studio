"""Tests for the connections CRUD API (Phase 4): RBAC, org isolation,
secret never coming back out, and the one-time webhook token reveal.
"""

from unittest.mock import AsyncMock, MagicMock, patch


async def test_create_github_connection_never_returns_the_secret(api_client):
    resp = await api_client.post(
        "/v1/connections",
        json={
            "kind": "github",
            "name": "acme repo",
            "config": {"repo": "acme/widgets"},
            "secret": {"token": "ghp_supersecret", "webhook_secret": "whsec"},
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["kind"] == "github"
    assert body["config"] == {"repo": "acme/widgets"}
    assert "secret" not in body
    assert "ghp_supersecret" not in str(body)
    assert "whsec" not in str(body)
    assert "encrypted_secret" not in body
    assert body["webhook_token"] is None


async def test_create_webhook_inbound_connection_reveals_token_once(api_client):
    create_resp = await api_client.post(
        "/v1/connections",
        json={
            "kind": "webhook_inbound",
            "name": "ci trigger",
            "config": {"swarm_id": "some-swarm-id"},
        },
    )
    assert create_resp.status_code == 201
    token = create_resp.json()["webhook_token"]
    assert token is not None
    assert len(token) > 20

    get_resp = await api_client.get(f"/v1/connections/{create_resp.json()['id']}")
    assert "webhook_token" not in get_resp.json()


async def test_create_connection_validates_required_secret_fields(api_client):
    resp = await api_client.post(
        "/v1/connections", json={"kind": "github", "name": "x", "secret": {}}
    )
    assert resp.status_code == 422

    resp = await api_client.post(
        "/v1/connections",
        json={"kind": "slack", "name": "x", "secret": {"bot_token": "xoxb"}},
    )
    assert resp.status_code == 422

    resp = await api_client.post(
        "/v1/connections", json={"kind": "webhook_outbound", "name": "x", "config": {}}
    )
    assert resp.status_code == 422


async def test_delete_unknown_connection_is_404(api_client):
    resp = await api_client.delete("/v1/connections/does-not-exist")
    assert resp.status_code == 404


async def test_viewer_cannot_create_connection(api_client, make_token):
    viewer_token = make_token(roles=("viewer",))
    resp = await api_client.post(
        "/v1/connections",
        json={
            "kind": "webhook_outbound",
            "name": "x",
            "config": {"callback_url": "https://example.com"},
        },
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    assert resp.status_code == 403


async def test_editor_cannot_delete_connection_only_admin_can(api_client, make_token):
    create_resp = await api_client.post(
        "/v1/connections",
        json={
            "kind": "webhook_outbound",
            "name": "x",
            "config": {"callback_url": "https://example.com"},
        },
    )
    connection_id = create_resp.json()["id"]

    editor_token = make_token(roles=("editor",))
    resp = await api_client.delete(
        f"/v1/connections/{connection_id}", headers={"Authorization": f"Bearer {editor_token}"}
    )
    assert resp.status_code == 403

    admin_resp = await api_client.delete(f"/v1/connections/{connection_id}")
    assert admin_resp.status_code == 204

    get_resp = await api_client.get(f"/v1/connections/{connection_id}")
    assert get_resp.status_code == 404


async def test_connections_are_isolated_between_orgs(api_client, make_token):
    org_a_token = make_token(org_id="org-a")
    org_b_token = make_token(org_id="org-b")

    create_resp = await api_client.post(
        "/v1/connections",
        json={
            "kind": "webhook_outbound",
            "name": "org-a callback",
            "config": {"callback_url": "https://example.com/a"},
        },
        headers={"Authorization": f"Bearer {org_a_token}"},
    )
    connection_id = create_resp.json()["id"]

    list_resp = await api_client.get(
        "/v1/connections", headers={"Authorization": f"Bearer {org_b_token}"}
    )
    assert list_resp.json() == []

    get_resp = await api_client.get(
        f"/v1/connections/{connection_id}", headers={"Authorization": f"Bearer {org_b_token}"}
    )
    assert get_resp.status_code == 404


def _patch_unlimited_org(monkeypatch, unlimited_org_id: str) -> None:
    from app.api import service
    from app.api.config import Settings

    # start_run/_resolve_credential never touch secrets_key, so this
    # override doesn't need to preserve the conftest-configured one.
    monkeypatch.setattr(
        service,
        "get_settings",
        lambda: Settings(
            unlimited_org_id=unlimited_org_id,
            platform_api_keys={"qwencloud": "platform-qwen-key"},
        ),
    )


@patch("app.api.service.Client")
async def test_platform_credential_works_for_the_unlimited_org(
    mock_client_cls, api_client, make_token, monkeypatch
):
    _patch_unlimited_org(monkeypatch, "org-vip")
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    vip_token = make_token(org_id="org-vip")
    create_resp = await api_client.post(
        "/v1/swarms",
        json={
            "name": "vip-swarm",
            "agents": [{"name": "planner", "model": "m", "system_prompt": "s"}],
        },
        headers={"Authorization": f"Bearer {vip_token}"},
    )
    swarm_id = create_resp.json()["id"]

    run_resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs",
        json={"task": "x", "credential": {"kind": "platform", "provider": "qwencloud"}},
        headers={"Authorization": f"Bearer {vip_token}"},
    )
    assert run_resp.status_code == 201

    workflow_input = mock_client.start_workflow.call_args.args[1]
    assert workflow_input.credential_kind == "api_key"
    assert workflow_input.api_key == "platform-qwen-key"


async def test_platform_credential_is_refused_for_any_other_org(
    api_client, make_token, monkeypatch
):
    _patch_unlimited_org(monkeypatch, "org-vip")

    other_token = make_token(org_id="org-other")
    create_resp = await api_client.post(
        "/v1/swarms",
        json={
            "name": "regular-swarm",
            "agents": [{"name": "planner", "model": "m", "system_prompt": "s"}],
        },
        headers={"Authorization": f"Bearer {other_token}"},
    )
    swarm_id = create_resp.json()["id"]

    run_resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs",
        json={"task": "x", "credential": {"kind": "platform", "provider": "qwencloud"}},
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert run_resp.status_code == 403
