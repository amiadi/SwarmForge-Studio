"""System-wide integration apps set from the admin area
(app/api/routers/admin_integrations.py, app/integrations/config.py)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.integrations.models import IntegrationApp
from app.security.models import AuditEvent


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("SWARMFORGE_PUBLIC_BASE_URL", "https://api.example.com")
    for name in (
        "SLACK_CLIENT_ID",
        "SLACK_CLIENT_SECRET",
        "SLACK_SIGNING_SECRET",
        "ATLASSIAN_CLIENT_ID",
        "ATLASSIAN_CLIENT_SECRET",
        "DISABLED_PROVIDERS",
    ):
        monkeypatch.delenv(f"SWARMFORGE_{name}", raising=False)


@pytest.fixture
def as_root(api_client, make_token):
    api_client.headers["Authorization"] = (
        f"Bearer {make_token(roles=('admin', 'system_admin'), user_id='u-root')}"
    )
    return api_client


def _by_name(body):
    return {item["provider"]: item for item in body}


@pytest.mark.asyncio
async def test_only_system_admins(api_client, sqlite_session_factory):
    assert (await api_client.get("/v1/admin/integrations")).status_code == 403
    resp = await api_client.put("/v1/admin/integrations/slack", json={"client_id": "x"})
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_nothing_set_lists_every_service_as_not_set_up(as_root, sqlite_session_factory):
    resp = await as_root.get("/v1/admin/integrations")
    assert resp.status_code == 200
    apps = _by_name(resp.json())
    assert set(apps) == {"slack", "confluence", "bitbucket", "microsoft365"}
    slack = apps["slack"]
    assert slack["source"] == "none" and slack["available"] is False
    assert slack["enabled"] is True
    assert slack["redirect_uri"] == "https://api.example.com/v1/integrations/slack/callback"
    assert slack["events_url"] == "https://api.example.com/v1/integrations/slack/events"
    assert slack["uses_signing_secret"] is True
    assert apps["confluence"]["uses_signing_secret"] is False


@pytest.mark.asyncio
async def test_environment_values_show_as_from_the_environment(
    as_root, sqlite_session_factory, monkeypatch
):
    monkeypatch.setenv("SWARMFORGE_SLACK_CLIENT_ID", "env-id")
    monkeypatch.setenv("SWARMFORGE_SLACK_CLIENT_SECRET", "env-secret")
    slack = _by_name((await as_root.get("/v1/admin/integrations")).json())["slack"]
    assert slack["source"] == "environment"
    assert slack["client_id"] == "env-id"
    assert slack["has_client_secret"] is True and slack["available"] is True
    assert "env-secret" not in str(slack)


@pytest.mark.asyncio
async def test_set_here_wins_is_encrypted_and_makes_it_connectable(as_root, sqlite_session_factory):
    resp = await as_root.put(
        "/v1/admin/integrations/slack",
        json={"client_id": "my-app", "client_secret": "s3cret", "signing_secret": "sign"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["source"] == "admin" and body["available"] is True
    assert body["has_client_secret"] and body["has_signing_secret"]
    assert "s3cret" not in resp.text and 'sign"' not in resp.text

    async with sqlite_session_factory() as session:
        row = await session.get(IntegrationApp, "slack")
        assert row is not None and row.updated_by == "u-root"
        assert "s3cret" not in (row.encrypted_secrets or "")
        (event,) = (
            await session.scalars(
                select(AuditEvent).where(AuditEvent.action == "admin.integration.update")
            )
        ).all()
        assert "s3cret" not in str(event.details)
        assert event.details["updated_fields"] == ["client_secret", "signing_secret"]

    providers = _by_name(
        [
            {"provider": p["name"], **p}
            for p in (await as_root.get("/v1/integrations/providers")).json()
        ]
    )
    assert providers["slack"]["configured"] is True
    resp = await as_root.post("/v1/me/integrations/slack/connect")
    assert resp.status_code == 200
    assert "client_id=my-app" in resp.json()["authorize_url"]


@pytest.mark.asyncio
async def test_secrets_are_kept_when_left_out(as_root, sqlite_session_factory):
    await as_root.put(
        "/v1/admin/integrations/confluence", json={"client_id": "a", "client_secret": "b"}
    )
    resp = await as_root.put("/v1/admin/integrations/confluence", json={"client_id": "a2"})
    assert resp.status_code == 200
    assert resp.json()["client_id"] == "a2" and resp.json()["has_client_secret"] is True


@pytest.mark.asyncio
async def test_a_client_id_needs_a_secret(as_root, sqlite_session_factory):
    resp = await as_root.put("/v1/admin/integrations/slack", json={"client_id": "x"})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_turned_off_for_everyone(as_root, sqlite_session_factory, monkeypatch):
    monkeypatch.setenv("SWARMFORGE_SLACK_CLIENT_ID", "env-id")
    monkeypatch.setenv("SWARMFORGE_SLACK_CLIENT_SECRET", "env-secret")
    resp = await as_root.put("/v1/admin/integrations/slack", json={"enabled": False})
    assert resp.status_code == 200
    assert resp.json()["enabled"] is False and resp.json()["available"] is False
    assert resp.json()["source"] == "environment"

    providers = {p["name"]: p for p in (await as_root.get("/v1/integrations/providers")).json()}
    assert providers["slack"]["configured"] is False
    resp = await as_root.post("/v1/me/integrations/slack/connect")
    assert resp.status_code == 503
    assert "turned off" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_reset_goes_back_to_the_environment(as_root, sqlite_session_factory, monkeypatch):
    monkeypatch.setenv("SWARMFORGE_SLACK_CLIENT_ID", "env-id")
    monkeypatch.setenv("SWARMFORGE_SLACK_CLIENT_SECRET", "env-secret")
    await as_root.put(
        "/v1/admin/integrations/slack", json={"client_id": "mine", "client_secret": "x"}
    )
    resp = await as_root.delete("/v1/admin/integrations/slack")
    assert resp.status_code == 200
    assert resp.json()["source"] == "environment" and resp.json()["client_id"] == "env-id"


@pytest.mark.asyncio
async def test_unknown_service_is_404(as_root, sqlite_session_factory):
    resp = await as_root.put("/v1/admin/integrations/nope", json={"enabled": False})
    assert resp.status_code == 404
