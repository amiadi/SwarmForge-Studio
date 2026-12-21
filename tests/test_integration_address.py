"""The system's address for connecting services (Slack, Confluence):
where it comes from, and setting it from the admin area
(app/integrations/config.py, app/api/routers/admin_integrations.py)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.integrations.config import DEFAULT_PUBLIC_BASE_URL, IntegrationSettings
from app.security.models import AuditEvent


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("SWARMFORGE_PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("SWARMFORGE_INTEGRATION_REDIRECT_ALLOWLIST", raising=False)
    monkeypatch.setenv("SWARMFORGE_SLACK_CLIENT_ID", "slack-client")
    monkeypatch.setenv("SWARMFORGE_SLACK_CLIENT_SECRET", "slack-secret")


@pytest.fixture
def as_root(api_client, make_token):
    api_client.headers["Authorization"] = (
        f"Bearer {make_token(roles=('admin', 'system_admin'), user_id='u-root')}"
    )
    return api_client


def test_an_empty_address_means_not_set(monkeypatch):
    monkeypatch.setenv("SWARMFORGE_PUBLIC_BASE_URL", "")
    assert IntegrationSettings().public_base_url == DEFAULT_PUBLIC_BASE_URL
    monkeypatch.setenv("SWARMFORGE_PUBLIC_BASE_URL", "https://api.example.com/")
    assert IntegrationSettings().public_base_url == "https://api.example.com"


@pytest.mark.asyncio
async def test_a_wrong_address_says_what_to_do(api_client, sqlite_session_factory):
    resp = await api_client.post(
        "/v1/me/integrations/slack/connect",
        json={"redirect_after": "https://api.sf.internal/app/connections"},
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert detail.startswith(
        "return address not allowed: https://api.sf.internal is neither this system's "
        f"address ({DEFAULT_PUBLIC_BASE_URL})"
    )
    assert "System > Integrations" in detail


@pytest.mark.asyncio
async def test_only_system_admins_see_or_set_the_address(api_client, sqlite_session_factory):
    assert (await api_client.get("/v1/admin/integrations/address")).status_code == 403
    resp = await api_client.put(
        "/v1/admin/integrations/address", json={"public_base_url": "https://x.example.com"}
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_address_from_the_environment(as_root, sqlite_session_factory, monkeypatch):
    body = (await as_root.get("/v1/admin/integrations/address")).json()
    assert body["source"] == "default" and body["environment_value"] is None
    monkeypatch.setenv("SWARMFORGE_PUBLIC_BASE_URL", "https://api.sf.internal")
    body = (await as_root.get("/v1/admin/integrations/address")).json()
    assert body["source"] == "environment"
    assert body["public_base_url"] == "https://api.sf.internal"
    assert body["callback_urls"] == {
        "slack": "https://api.sf.internal/v1/integrations/slack/callback",
        "confluence": "https://api.sf.internal/v1/integrations/confluence/callback",
        "bitbucket": "https://api.sf.internal/v1/integrations/bitbucket/callback",
        "microsoft365": "https://api.sf.internal/v1/integrations/microsoft365/callback",
    }
    assert body["slack_events_url"] == "https://api.sf.internal/v1/integrations/slack/events"


@pytest.mark.asyncio
async def test_admin_sets_the_address_and_people_can_connect(
    as_root, api_client, sqlite_session_factory
):
    resp = await as_root.put(
        "/v1/admin/integrations/address",
        json={
            "public_base_url": "https://API.sf.internal:8443/",
            "return_origins": ["https://app.sf.internal", "https://app.sf.internal/", " "],
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["source"] == "admin"
    assert body["public_base_url"] == "https://api.sf.internal:8443"
    assert body["return_origins"] == ["https://app.sf.internal"]
    assert body["updated_by"] == "u-root"
    apps = {a["provider"]: a for a in (await as_root.get("/v1/admin/integrations")).json()}
    assert apps["slack"]["redirect_uri"] == (
        "https://api.sf.internal:8443/v1/integrations/slack/callback"
    )

    for page in (
        "https://api.sf.internal:8443/app/connections",
        "https://app.sf.internal/connections",
    ):
        resp = await as_root.post(
            "/v1/me/integrations/slack/connect", json={"redirect_after": page}
        )
        assert resp.status_code == 200, resp.text
    assert (
        "api.sf.internal%3A8443%2Fv1%2Fintegrations%2Fslack%2Fcallback"
        in (resp.json()["authorize_url"])
    )

    async with sqlite_session_factory() as session:
        events = (await session.scalars(select(AuditEvent))).all()
    assert any(e.action == "admin.integration.address_update" for e in events)

    # Clearing it goes back to the environment's (here: none).
    body = (
        await as_root.put("/v1/admin/integrations/address", json={"public_base_url": ""})
    ).json()
    assert body["source"] == "default" and body["return_origins"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        "api.sf.internal",
        "ftp://api.sf.internal",
        "https://api.sf.internal/app",
        "https://api.sf.internal?x=1",
        "https://user:pw@api.sf.internal",
        "https://api.sf.internal:port",
    ],
)
async def test_the_address_must_be_just_an_address(as_root, sqlite_session_factory, value):
    resp = await as_root.put("/v1/admin/integrations/address", json={"public_base_url": value})
    assert resp.status_code == 422
    resp = await as_root.put(
        "/v1/admin/integrations/address",
        json={"public_base_url": None, "return_origins": [value]},
    )
    assert resp.status_code == 422
