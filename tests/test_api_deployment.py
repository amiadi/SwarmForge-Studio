"""Tests for app/api/routers/deployment.py."""

import pytest

from app.api.routers import deployment
from app.api.zitadel_system import DomainRejected, SystemApiNotConfigured
from tests.conftest import DEFAULT_TEST_ORG


@pytest.fixture(autouse=True)
def _as_system_admin(api_client, make_token):
    """Everything here needs the system_admin role: the default client
    is a system admin (and an org admin) of the test org."""
    api_client.headers["Authorization"] = (
        f"Bearer {make_token(roles=('admin', 'system_admin'))}"
    )


@pytest.mark.asyncio
async def test_deployment_settings_reports_the_configured_issuer(api_client):
    resp = await api_client.get("/v1/deployment/settings")

    assert resp.status_code == 200
    body = resp.json()
    assert body["trusted_issuers"] == ["http://localhost:8081"]
    assert body["api_base_urls"] == ["http://localhost:8000"]
    assert "dev_stack_up.sh" in body["add_domain_command"]


@pytest.mark.asyncio
async def test_deployment_settings_lists_every_extra_issuer(api_client, monkeypatch):
    monkeypatch.setenv(
        "SWARMFORGE_ZITADEL_EXTRA_ISSUERS", "http://192.168.1.50:8081, http://my.domain:8081"
    )

    resp = await api_client.get("/v1/deployment/settings")

    assert resp.status_code == 200
    body = resp.json()
    assert body["trusted_issuers"] == [
        "http://localhost:8081",
        "http://192.168.1.50:8081",
        "http://my.domain:8081",
    ]
    assert body["api_base_urls"] == [
        "http://localhost:8000",
        "http://192.168.1.50:8000",
        "http://my.domain:8000",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("roles", [("viewer",), ("admin",), ("editor", "admin")])
async def test_deployment_settings_refuses_anyone_without_system_admin(
    api_client, make_token, roles
):
    # An org admin is not a system admin.
    token = make_token(roles=roles)

    resp = await api_client.get(
        "/v1/deployment/settings", headers={"Authorization": f"Bearer {token}"}
    )

    assert resp.status_code == 403
    assert "system_admin" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_system_admin_alone_is_enough(api_client, make_token):
    token = make_token(roles=("system_admin",))

    resp = await api_client.get(
        "/v1/deployment/settings", headers={"Authorization": f"Bearer {token}"}
    )

    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_system_admin_counts_only_from_the_platform_org(
    api_client, make_token, monkeypatch
):
    monkeypatch.setenv("SWARMFORGE_PLATFORM_ORG_ID", "platform-org")
    elsewhere = make_token(org_id="other-org", roles=("admin", "system_admin"))
    platform = make_token(org_id="platform-org", roles=("system_admin",))

    refused = await api_client.get(
        "/v1/deployment/settings", headers={"Authorization": f"Bearer {elsewhere}"}
    )
    allowed = await api_client.get(
        "/v1/deployment/settings", headers={"Authorization": f"Bearer {platform}"}
    )

    assert refused.status_code == 403
    assert allowed.status_code == 200


@pytest.mark.asyncio
async def test_unlimited_org_stands_in_for_the_platform_org(api_client, make_token, monkeypatch):
    monkeypatch.setenv("SWARMFORGE_UNLIMITED_ORG_ID", "seed-org")
    token = make_token(org_id=DEFAULT_TEST_ORG, roles=("system_admin",))

    resp = await api_client.get(
        "/v1/deployment/settings", headers={"Authorization": f"Bearer {token}"}
    )

    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_refusal_is_audited(api_client, make_token, sqlite_session_factory):
    from sqlalchemy import select

    from app.security.models import AuditEvent

    token = make_token(roles=("admin",))
    await api_client.get("/v1/deployment/settings", headers={"Authorization": f"Bearer {token}"})

    async with sqlite_session_factory() as session:
        events = (await session.execute(select(AuditEvent))).scalars().all()
    denied = [e for e in events if e.action == "authz.denied"]
    assert denied and denied[-1].details["required"] == "system_admin"


@pytest.mark.asyncio
async def test_settings_list_the_operations_tools(api_client, monkeypatch):
    monkeypatch.setenv("SWARMFORGE_GRAFANA_URL", "https://grafana.example.com")
    monkeypatch.setenv("SWARMFORGE_TEMPORAL_UI_URL", "https://temporal.example.com")

    body = (await api_client.get("/v1/deployment/settings")).json()

    assert body["tools"] == {
        "grafana_url": "https://grafana.example.com",
        "temporal_ui_url": "https://temporal.example.com",
    }


@pytest.mark.asyncio
async def test_settings_tools_are_null_when_not_set_up(api_client):
    body = (await api_client.get("/v1/deployment/settings")).json()

    assert body["tools"] == {"grafana_url": None, "temporal_ui_url": None}


@pytest.mark.asyncio
async def test_deployment_page_asks_for_each_role_by_name(api_client):
    html = (await api_client.get("/admin/deployment?classic=1")).text

    for role in ("admin", "editor", "viewer", "system_admin"):
        assert f"urn:zitadel:iam:org:project:role:{role}" in html
    assert "__ROLE_SCOPES__" not in html


@pytest.mark.asyncio
async def test_deployment_page_serves_without_auth(api_client):
    # It's a static shell with no data in it; the data call it makes from
    # the browser is the one that needs a token.
    resp = await api_client.get("/admin/deployment?classic=1")

    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "/v1/deployment/settings" in resp.text


@pytest.mark.asyncio
async def test_deployment_page_has_no_login_button_without_a_client_id(api_client):
    resp = await api_client.get("/admin/deployment?classic=1")

    assert 'const LOGIN_CLIENT_ID = "";' in resp.text


@pytest.mark.asyncio
async def test_deployment_page_embeds_the_configured_client_id(api_client, monkeypatch):
    monkeypatch.setenv("SWARMFORGE_ZITADEL_LOGIN_CLIENT_ID", "my-client-id-123")

    resp = await api_client.get("/admin/deployment?classic=1")

    assert 'const LOGIN_CLIENT_ID = "my-client-id-123";' in resp.text


@pytest.mark.asyncio
async def test_deployment_page_escapes_the_client_id(api_client, monkeypatch):
    # Defensive: a client_id is never going to contain a quote in
    # practice, but this guarantees it can't break out of the JS string
    # literal it's interpolated into even if it somehow did.
    monkeypatch.setenv("SWARMFORGE_ZITADEL_LOGIN_CLIENT_ID", '"; alert(1); "')

    resp = await api_client.get("/admin/deployment?classic=1")

    assert '<script>alert' not in resp.text.replace(" ", "")
    assert r'\"; alert(1); \"' in resp.text


@pytest.mark.asyncio
async def test_settings_reports_add_domain_live_disabled_by_default(api_client):
    resp = await api_client.get("/v1/deployment/settings")

    assert resp.json()["can_add_domain_live"] is False


@pytest.mark.asyncio
async def test_settings_reports_add_domain_live_enabled_when_configured(
    api_client, monkeypatch
):
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_USER_ID", "sys-user")
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_KEY_PATH", "/run/secrets/key.pem")
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_API_URL", "http://zitadel:8080")
    monkeypatch.setenv("SWARMFORGE_DEPLOYMENT_STATE_PATH", "/tmp/deployment-state.json")

    resp = await api_client.get("/v1/deployment/settings")

    assert resp.json()["can_add_domain_live"] is True


@pytest.mark.asyncio
async def test_add_domain_disabled_by_default(api_client):
    resp = await api_client.post("/v1/deployment/domains", json={"domain": "my.host"})

    assert resp.status_code == 501


@pytest.mark.asyncio
async def test_add_domain_requires_system_admin(api_client, make_token):
    token = make_token(roles=("admin",))

    resp = await api_client.post(
        "/v1/deployment/domains",
        json={"domain": "my.host"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_add_domain_rejects_a_malformed_domain(api_client, monkeypatch):
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_USER_ID", "sys-user")
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_KEY_PATH", "/run/secrets/key.pem")
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_API_URL", "http://zitadel:8080")
    monkeypatch.setenv("SWARMFORGE_DEPLOYMENT_STATE_PATH", "/tmp/deployment-state.json")

    async def fake_add(settings, domain):
        raise DomainRejected("domain must be a bare hostname or IP address")

    monkeypatch.setattr(deployment, "add_instance_domain", fake_add)

    resp = await api_client.post(
        "/v1/deployment/domains", json={"domain": "http://evil.example/x"}
    )

    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_add_domain_translates_a_zitadel_failure_to_502(api_client, monkeypatch):
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_USER_ID", "sys-user")
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_KEY_PATH", "/run/secrets/key.pem")
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_API_URL", "http://zitadel:8080")
    monkeypatch.setenv("SWARMFORGE_DEPLOYMENT_STATE_PATH", "/tmp/deployment-state.json")

    async def fake_add(settings, domain):
        raise RuntimeError("zitadel is unreachable")

    monkeypatch.setattr(deployment, "add_instance_domain", fake_add)

    resp = await api_client.post("/v1/deployment/domains", json={"domain": "my.host"})

    assert resp.status_code == 502


@pytest.mark.asyncio
async def test_add_domain_persists_and_returns_the_new_issuer(api_client, monkeypatch, tmp_path):
    state_file = tmp_path / "deployment-state.json"
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_USER_ID", "sys-user")
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_KEY_PATH", "/run/secrets/key.pem")
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_API_URL", "http://zitadel:8080")
    monkeypatch.setenv("SWARMFORGE_DEPLOYMENT_STATE_PATH", str(state_file))

    async def fake_add(settings, domain):
        return domain

    monkeypatch.setattr(deployment, "add_instance_domain", fake_add)

    resp = await api_client.post("/v1/deployment/domains", json={"domain": "my.new.host"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["domain"] == "my.new.host"
    assert body["trusted_issuers"][-1] == "http://my.new.host:8081"

    # Survives a fresh Settings() object, same as a process restart would.
    settings_resp = await api_client.get("/v1/deployment/settings")
    assert settings_resp.json()["trusted_issuers"][-1] == "http://my.new.host:8081"


@pytest.mark.asyncio
async def test_add_domain_writes_an_audit_event_on_success(api_client, monkeypatch, tmp_path):
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_USER_ID", "sys-user")
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_KEY_PATH", "/run/secrets/key.pem")
    monkeypatch.setenv("SWARMFORGE_ZITADEL_SYSTEM_API_URL", "http://zitadel:8080")
    monkeypatch.setenv("SWARMFORGE_DEPLOYMENT_STATE_PATH", str(tmp_path / "state.json"))

    async def fake_add(settings, domain):
        return domain

    monkeypatch.setattr(deployment, "add_instance_domain", fake_add)

    await api_client.post("/v1/deployment/domains", json={"domain": "audited.host"})

    events = await api_client.get("/v1/audit/events?action=deployment.domain.add")
    bodies = events.json()
    assert any(
        e["resource_id"] == "audited.host" and e["outcome"] == "success" for e in bodies
    )


def test_system_api_not_configured_is_raised_without_crashing():
    # Sanity check on the exception types the router translates — a plain
    # import/construct check, not an httpx call.
    assert issubclass(SystemApiNotConfigured, RuntimeError)
    assert issubclass(DomainRejected, ValueError)
