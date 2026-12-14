"""Tests for GET /v1/deployment/settings (app/api/routers/deployment.py)."""

import pytest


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
async def test_deployment_settings_requires_admin(api_client, make_token):
    token = make_token(roles=("viewer",))

    resp = await api_client.get(
        "/v1/deployment/settings", headers={"Authorization": f"Bearer {token}"}
    )

    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_deployment_page_serves_without_auth(api_client):
    # It's a static shell with no data in it; the data call it makes from
    # the browser is the one that needs a token.
    resp = await api_client.get("/admin/deployment")

    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "/v1/deployment/settings" in resp.text
