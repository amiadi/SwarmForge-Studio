"""Security response headers (app/security/headers.py)."""

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from httpx import ASGITransport, AsyncClient

from app.security.headers import SecurityHeadersMiddleware


async def test_api_responses_carry_security_headers(api_client):
    resp = await api_client.get("/v1/swarms")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in resp.headers["content-security-policy"]
    assert resp.headers["cache-control"] == "no-store"
    assert "strict-transport-security" not in resp.headers


async def test_admin_deployment_page_allows_its_own_inline_script_and_style(api_client):
    resp = await api_client.get("/admin/deployment?classic=1")
    assert resp.status_code == 200
    csp = resp.headers["content-security-policy"]
    assert "script-src 'unsafe-inline'" in csp
    assert "style-src 'unsafe-inline'" in csp
    assert "default-src 'none'" in csp  # still locked down otherwise


async def test_docs_page_keeps_working(api_client):
    resp = await api_client.get("/docs")
    assert resp.status_code == 200
    assert "content-security-policy" not in resp.headers
    assert resp.headers["x-content-type-options"] == "nosniff"


async def test_hsts_and_existing_headers():
    app = FastAPI()

    @app.get("/stream")
    async def stream():
        return PlainTextResponse("x", headers={"Cache-Control": "no-cache"})

    app.add_middleware(SecurityHeadersMiddleware, hsts_max_age_seconds=31536000)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        resp = await client.get("/stream")
    assert resp.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"
    assert resp.headers["cache-control"] == "no-cache"
