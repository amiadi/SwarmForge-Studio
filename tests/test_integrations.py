"""Tests for Phase 8: personal "Connect to X" connections.

Slack and Atlassian are stood in for by `httpx.MockTransport` handlers
(app/integrations/http.py is the one place every provider builds its
HTTP clients), so these prove the request shapes we *send* and how we
handle the answers we expect — not that the real services answer that
way today. Nothing here talks to the real Slack or Atlassian.
"""

import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt as pyjwt
import pytest
from temporalio.exceptions import ApplicationError

from app.api import db
from app.integrations import http as integrations_http
from app.integrations import service
from app.integrations.base import ConnectedAccount, IncomingUpdate, OAuthTokens
from app.integrations.models import UserConnection
from app.integrations.runtime import resolve_agent_tools
from app.tools import ToolSpec, register_tool
from app.tools import registry as tool_registry

SLACK_SIGNING_SECRET = "slack-signing-secret"
_RESOURCE_OWNER_CLAIM = "urn:zitadel:iam:user:resourceowner:id"


@pytest.fixture(autouse=True)
def _integration_env(monkeypatch):
    monkeypatch.setenv("SWARMFORGE_PUBLIC_BASE_URL", "https://api.example.com")
    monkeypatch.setenv("SWARMFORGE_SLACK_CLIENT_ID", "slack-client")
    monkeypatch.setenv("SWARMFORGE_SLACK_CLIENT_SECRET", "slack-secret")
    monkeypatch.setenv("SWARMFORGE_SLACK_SIGNING_SECRET", SLACK_SIGNING_SECRET)
    monkeypatch.setenv("SWARMFORGE_ATLASSIAN_CLIENT_ID", "atl-client")
    monkeypatch.setenv("SWARMFORGE_ATLASSIAN_CLIENT_SECRET", "atl-secret")
    monkeypatch.setenv("SWARMFORGE_INTEGRATION_REDIRECT_ALLOWLIST", '["https://app.example.com"]')


class FakeServices:
    """Routes every outbound request (async and sync) to a handler keyed
    by `(method, url without query)`, and records what was sent."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], object] = {}
        self.requests: list[httpx.Request] = []

    def on(self, method: str, url: str, response: object) -> None:
        self.routes[(method, url)] = response

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.method, str(request.url.copy_with(query=None)))
        route = self.routes.get(key)
        if route is None:
            return httpx.Response(404, json={"error": f"unmocked {key}"})
        if callable(route):
            route = route(request)
        if isinstance(route, httpx.Response):
            return route
        return httpx.Response(200, json=route)

    def sent(self, method: str, url: str) -> list[httpx.Request]:
        return [
            r
            for r in self.requests
            if r.method == method and str(r.url.copy_with(query=None)) == url
        ]


@pytest.fixture
def fake_services(monkeypatch):
    fake = FakeServices()
    transport = httpx.MockTransport(fake._handle)
    monkeypatch.setattr(
        integrations_http, "async_client", lambda: httpx.AsyncClient(transport=transport)
    )
    monkeypatch.setattr(integrations_http, "sync_client", lambda: httpx.Client(transport=transport))
    return fake


def _slack_oauth_ok(request: httpx.Request) -> dict:
    form = parse_qs(request.content.decode())
    assert form["client_id"] == ["slack-client"]
    assert form["client_secret"] == ["slack-secret"]
    if form.get("grant_type") == ["refresh_token"]:
        return {
            "ok": True,
            "access_token": "xoxp-refreshed",
            "refresh_token": "r2",
            "expires_in": 43200,
            "token_type": "user",
        }
    assert form["code"] == ["the-code"]
    assert form["redirect_uri"] == ["https://api.example.com/v1/integrations/slack/callback"]
    return {
        "ok": True,
        "team": {"id": "T1", "name": "Acme"},
        "authed_user": {
            "id": "U1",
            "scope": "chat:write,search:read",
            "access_token": "xoxp-user-token",
            "token_type": "user",
        },
    }


async def _connect(api_client, provider: str, **kwargs) -> dict:
    resp = await api_client.post(f"/v1/me/integrations/{provider}/connect", **kwargs)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _state_of(authorize_url: str) -> str:
    return parse_qs(urlsplit(authorize_url).query)["state"][0]


async def _connect_slack(api_client, fake_services, headers=None) -> dict:
    fake_services.on("POST", "https://slack.com/api/oauth.v2.access", _slack_oauth_ok)
    started = await _connect(api_client, "slack", headers=headers or {})
    resp = await api_client.get(
        "/v1/integrations/slack/callback",
        params={"code": "the-code", "state": _state_of(started["authorize_url"])},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "confirm"
    confirmed = await api_client.post(
        "/v1/me/integrations/confirm",
        json={"confirm_token": resp.json()["confirm_token"]},
        headers=headers or {},
    )
    assert confirmed.status_code == 200, confirmed.text
    return {**resp.json(), **confirmed.json()}


def _atlassian_routes(fake_services) -> None:
    def token(request: httpx.Request) -> dict:
        body = json.loads(request.content)
        assert body["client_id"] == "atl-client"
        if body["grant_type"] == "refresh_token":
            assert body["refresh_token"] == "atl-refresh"
            return {
                "access_token": "atl-access-2",
                "refresh_token": "atl-refresh-2",
                "expires_in": 3600,
                "scope": "read:me offline_access",
            }
        assert body["code"] == "atl-code"
        return {
            "access_token": "atl-access",
            "refresh_token": "atl-refresh",
            "expires_in": 3600,
            "scope": "read:me offline_access",
        }

    fake_services.on("POST", "https://auth.atlassian.com/oauth/token", token)
    fake_services.on(
        "GET",
        "https://api.atlassian.com/oauth/token/accessible-resources",
        [
            {
                "id": "jira-only",
                "name": "j",
                "url": "https://j.atlassian.net",
                "scopes": ["read:jira-work"],
            },
            {
                "id": "cloud-1",
                "name": "acme",
                "url": "https://acme.atlassian.net",
                "scopes": ["read:confluence-content.all", "search:confluence"],
            },
        ],
    )
    fake_services.on(
        "GET", "https://api.atlassian.com/me", {"account_id": "atl-acc-1", "name": "Dana"}
    )
    fake_services.on(
        "GET", "https://api.atlassian.com/ex/confluence/cloud-1/wiki/api/v2/spaces", {"results": []}
    )


# --- providers and the connect step -------------------------------------------


async def test_providers_are_listed_with_configured_and_connected_flags(api_client, monkeypatch):
    monkeypatch.delenv("SWARMFORGE_ATLASSIAN_CLIENT_ID")
    resp = await api_client.get("/v1/integrations/providers")
    assert resp.status_code == 200
    by_name = {p["name"]: p for p in resp.json()}
    assert by_name["slack"]["configured"] is True
    assert by_name["slack"]["supports_events"] is True
    assert "slack_post_message" in by_name["slack"]["tools"]
    assert by_name["confluence"]["configured"] is False
    assert by_name["confluence"]["supports_sync"] is True
    assert not any(p["connected"] for p in resp.json())


async def test_connect_returns_the_slack_consent_url(api_client):
    started = await _connect(api_client, "slack")
    url = urlsplit(started["authorize_url"])
    query = parse_qs(url.query)
    assert f"{url.scheme}://{url.netloc}{url.path}" == "https://slack.com/oauth/v2/authorize"
    assert query["client_id"] == ["slack-client"]
    assert "chat:write" in query["user_scope"][0].split(",")
    assert query["redirect_uri"] == ["https://api.example.com/v1/integrations/slack/callback"]
    assert len(query["state"][0]) > 30


async def test_connect_to_an_unconfigured_provider_is_503(api_client, monkeypatch):
    monkeypatch.delenv("SWARMFORGE_ATLASSIAN_CLIENT_SECRET")
    resp = await api_client.post("/v1/me/integrations/confluence/connect")
    assert resp.status_code == 503


async def test_connect_to_an_unknown_provider_is_404(api_client):
    resp = await api_client.post("/v1/me/integrations/myspace/connect")
    assert resp.status_code == 404


async def test_connect_refuses_a_redirect_off_the_allowlist(api_client):
    resp = await api_client.post(
        "/v1/me/integrations/slack/connect",
        json={"redirect_after": "https://evil.example.com/steal"},
    )
    assert resp.status_code == 400


async def test_connect_may_come_back_to_the_web_interface_on_the_api(api_client):
    # The API's own address (SWARMFORGE_PUBLIC_BASE_URL) needs no allowlist entry.
    resp = await api_client.post(
        "/v1/me/integrations/slack/connect",
        json={"redirect_after": "https://api.example.com/app/connections"},
    )
    assert resp.status_code == 200


async def test_connect_needs_a_signed_in_user(api_client):
    resp = await api_client.post("/v1/me/integrations/slack/connect", headers={"Authorization": ""})
    assert resp.status_code == 401


# --- the callback ---------------------------------------------------------------


async def test_slack_callback_stores_the_connection_without_exposing_tokens(
    api_client, fake_services
):
    result = await _connect_slack(api_client, fake_services)
    assert result["account_name"] == "Acme"
    assert "xoxp" not in json.dumps(result)

    listed = (await api_client.get("/v1/me/integrations")).json()
    assert len(listed) == 1
    assert listed[0]["provider"] == "slack"
    assert listed[0]["account_id"] == "U1"
    assert listed[0]["config"]["team_id"] == "T1"
    assert "xoxp" not in json.dumps(listed)

    providers = (await api_client.get("/v1/integrations/providers")).json()
    assert {p["name"]: p["connected"] for p in providers}["slack"] is True


async def test_reconnecting_replaces_rather_than_duplicates(api_client, fake_services):
    await _connect_slack(api_client, fake_services)
    await _connect_slack(api_client, fake_services)
    assert len((await api_client.get("/v1/me/integrations")).json()) == 1


async def test_callback_state_is_single_use(api_client, fake_services):
    fake_services.on("POST", "https://slack.com/api/oauth.v2.access", _slack_oauth_ok)
    state = _state_of((await _connect(api_client, "slack"))["authorize_url"])
    params = {"code": "the-code", "state": state}
    assert (
        await api_client.get("/v1/integrations/slack/callback", params=params)
    ).status_code == 200
    assert (
        await api_client.get("/v1/integrations/slack/callback", params=params)
    ).status_code == 400


async def test_callback_rejects_unknown_expired_or_cross_provider_state(
    api_client, fake_services, monkeypatch
):
    resp = await api_client.get(
        "/v1/integrations/slack/callback", params={"code": "c", "state": "made-up"}
    )
    assert resp.status_code == 400

    state = _state_of((await _connect(api_client, "slack"))["authorize_url"])
    resp = await api_client.get(
        "/v1/integrations/confluence/callback", params={"code": "c", "state": state}
    )
    assert resp.status_code == 400

    monkeypatch.setenv("SWARMFORGE_OAUTH_STATE_TTL_SECONDS", "-1")
    state = _state_of((await _connect(api_client, "slack"))["authorize_url"])
    resp = await api_client.get(
        "/v1/integrations/slack/callback", params={"code": "c", "state": state}
    )
    assert resp.status_code == 400
    assert fake_services.requests == []


async def test_callback_redirects_back_to_the_app_when_asked(api_client, fake_services):
    fake_services.on("POST", "https://slack.com/api/oauth.v2.access", _slack_oauth_ok)
    started = await _connect(
        api_client, "slack", json={"redirect_after": "https://app.example.com/settings"}
    )
    resp = await api_client.get(
        "/v1/integrations/slack/callback",
        params={"code": "the-code", "state": _state_of(started["authorize_url"])},
    )
    assert resp.status_code == 303
    location = urlsplit(resp.headers["location"])
    assert location.netloc == "app.example.com"
    query = parse_qs(location.query)
    assert query["status"] == ["confirm"]
    confirmed = await api_client.post(
        "/v1/me/integrations/confirm", json={"confirm_token": query["confirm_token"][0]}
    )
    assert confirmed.status_code == 200


async def test_callback_reports_a_declined_consent(api_client, fake_services):
    started = await _connect(
        api_client, "slack", json={"redirect_after": "https://app.example.com/settings"}
    )
    resp = await api_client.get(
        "/v1/integrations/slack/callback",
        params={"error": "access_denied", "state": _state_of(started["authorize_url"])},
    )
    assert resp.status_code == 303
    query = parse_qs(urlsplit(resp.headers["location"]).query)
    assert query["status"] == ["error"]
    assert query["error"] == ["access_denied"]
    assert (await api_client.get("/v1/me/integrations")).json() == []


async def test_callback_reports_a_refused_code_exchange(api_client, fake_services):
    fake_services.on(
        "POST", "https://slack.com/api/oauth.v2.access", {"ok": False, "error": "invalid_code"}
    )
    started = await _connect(api_client, "slack")
    resp = await api_client.get(
        "/v1/integrations/slack/callback",
        params={"code": "bad", "state": _state_of(started["authorize_url"])},
    )
    assert resp.status_code == 502
    assert "invalid_code" in resp.json()["error"]


async def test_confluence_callback_picks_the_confluence_site(api_client, fake_services):
    _atlassian_routes(fake_services)
    started = await _connect(api_client, "confluence")
    query = parse_qs(urlsplit(started["authorize_url"]).query)
    assert query["audience"] == ["api.atlassian.com"]
    assert "offline_access" in query["scope"][0].split()

    resp = await api_client.get(
        "/v1/integrations/confluence/callback",
        params={"code": "atl-code", "state": query["state"][0]},
    )
    assert resp.status_code == 200, resp.text
    await api_client.post(
        "/v1/me/integrations/confirm", json={"confirm_token": resp.json()["confirm_token"]}
    )
    listed = (await api_client.get("/v1/me/integrations")).json()
    assert listed[0]["config"]["cloud_id"] == "cloud-1"
    assert listed[0]["account_name"] == "Dana @ acme"
    assert listed[0]["expires_at"] is not None


# --- who can see what -------------------------------------------------------------


async def test_connections_are_private_to_their_owner(api_client, fake_services, make_token):
    await _connect_slack(api_client, fake_services)
    mine = (await api_client.get("/v1/me/integrations")).json()[0]

    # Same org, even an admin: still somebody else's connection.
    other = {"Authorization": f"Bearer {make_token(user_id='someone-else')}"}
    assert (await api_client.get("/v1/me/integrations", headers=other)).json() == []
    resp = await api_client.delete(f"/v1/me/integrations/{mine['id']}", headers=other)
    assert resp.status_code == 404
    assert len((await api_client.get("/v1/me/integrations")).json()) == 1


async def test_a_user_with_no_org_and_no_roles_can_still_connect(
    api_client, fake_services, make_token, _rsa_key
):
    # make_token also points app.api.auth at this key; drop the org claim.
    claims = pyjwt.decode(make_token(roles=()), options={"verify_signature": False})
    claims["sub"] = "loner"
    del claims[_RESOURCE_OWNER_CLAIM]
    headers = {"Authorization": f"Bearer {pyjwt.encode(claims, _rsa_key, algorithm='RS256')}"}

    result = await _connect_slack(api_client, fake_services, headers=headers)
    assert result["provider"] == "slack"
    assert len((await api_client.get("/v1/me/integrations", headers=headers)).json()) == 1
    # ...but nothing org-scoped opens up for them (their personal space
    # has swarms of its own, but no org connections).
    assert (await api_client.get("/v1/connections", headers=headers)).status_code == 403


async def test_disconnect_revokes_and_deletes(api_client, fake_services):
    await _connect_slack(api_client, fake_services)
    fake_services.on("POST", "https://slack.com/api/auth.revoke", {"ok": True, "revoked": True})
    connection_id = (await api_client.get("/v1/me/integrations")).json()[0]["id"]

    resp = await api_client.delete(f"/v1/me/integrations/{connection_id}")
    assert resp.status_code == 204
    revoke = fake_services.sent("POST", "https://slack.com/api/auth.revoke")
    assert revoke[0].headers["Authorization"] == "Bearer xoxp-user-token"
    assert (await api_client.get("/v1/me/integrations")).json() == []


async def test_disconnect_still_works_if_revoking_fails(api_client, fake_services):
    await _connect_slack(api_client, fake_services)
    fake_services.on("POST", "https://slack.com/api/auth.revoke", httpx.Response(500))
    connection_id = (await api_client.get("/v1/me/integrations")).json()[0]["id"]
    assert (await api_client.delete(f"/v1/me/integrations/{connection_id}")).status_code == 204
    assert (await api_client.get("/v1/me/integrations")).json() == []


# --- tokens -----------------------------------------------------------------------


async def _store(
    session_factory,
    provider: str,
    tokens: OAuthTokens,
    account: ConnectedAccount,
    user_id: str = "user-test",
) -> UserConnection:
    async with session_factory() as session:
        return await service.save_connection(
            session, user_id, "org-test", provider, tokens, account
        )


async def test_an_expiring_token_is_refreshed_and_the_new_one_stored(
    sqlite_session_factory, fake_services
):
    _atlassian_routes(fake_services)
    soon = datetime.now(timezone.utc) + timedelta(minutes=1)
    connection = await _store(
        sqlite_session_factory,
        "confluence",
        OAuthTokens("atl-access", "atl-refresh", soon),
        ConnectedAccount("acc", "Dana @ acme", {"cloud_id": "cloud-1"}),
    )
    async with sqlite_session_factory() as session:
        row = await session.get(UserConnection, connection.id)
        assert await service.fresh_access_token(session, row) == "atl-access-2"
    async with sqlite_session_factory() as session:
        row = await session.get(UserConnection, connection.id)
        # The rotated refresh token was kept, and no refresh is needed now.
        assert await service.fresh_access_token(session, row) == "atl-access-2"
    assert len(fake_services.sent("POST", "https://auth.atlassian.com/oauth/token")) == 1


async def test_an_expired_token_without_refresh_needs_a_reconnect(sqlite_session_factory):
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    connection = await _store(
        sqlite_session_factory,
        "slack",
        OAuthTokens("xoxp", None, past),
        ConnectedAccount("U1", "Acme", {"team_id": "T1"}),
    )
    async with sqlite_session_factory() as session:
        row = await session.get(UserConnection, connection.id)
        with pytest.raises(service.ConnectionExpiredError):
            await service.fresh_access_token(session, row)


# --- updates ------------------------------------------------------------------------


def _signed_slack_headers(body: bytes, secret: str = SLACK_SIGNING_SECRET) -> dict:
    timestamp = str(int(time.time()))
    signature = (
        "v0="
        + hmac.new(secret.encode(), f"v0:{timestamp}:".encode() + body, hashlib.sha256).hexdigest()
    )
    return {
        "X-Slack-Request-Timestamp": timestamp,
        "X-Slack-Signature": signature,
        "Content-Type": "application/json",
    }


async def test_slack_events_answers_the_url_challenge(api_client):
    body = json.dumps({"type": "url_verification", "challenge": "abc123"}).encode()
    resp = await api_client.post(
        "/v1/integrations/slack/events", content=body, headers=_signed_slack_headers(body)
    )
    assert resp.status_code == 200
    assert resp.json() == {"challenge": "abc123"}


async def test_slack_events_rejects_a_bad_signature(api_client):
    body = json.dumps({"type": "url_verification", "challenge": "x"}).encode()
    resp = await api_client.post(
        "/v1/integrations/slack/events",
        content=body,
        headers=_signed_slack_headers(body, secret="wrong"),
    )
    assert resp.status_code == 401


async def test_slack_event_lands_in_the_connected_users_inbox_once(
    api_client, fake_services, make_token
):
    await _connect_slack(api_client, fake_services)
    event = {
        "type": "event_callback",
        "team_id": "T1",
        "event_id": "Ev1",
        "event_time": 1765650000,
        "authorizations": [{"team_id": "T1", "user_id": "U1"}],
        "event": {"type": "message", "channel": "D1", "user": "U9", "text": "ping?", "ts": "1.2"},
    }
    body = json.dumps(event).encode()
    for _ in range(2):  # Slack retries; the second delivery must not duplicate
        resp = await api_client.post(
            "/v1/integrations/slack/events", content=body, headers=_signed_slack_headers(body)
        )
        assert resp.status_code == 200

    updates = (await api_client.get("/v1/me/updates")).json()
    assert len(updates) == 1
    assert updates[0]["provider"] == "slack"
    assert updates[0]["event_type"] == "message"
    assert "ping?" in updates[0]["summary"]

    other = {"Authorization": f"Bearer {make_token(user_id='someone-else')}"}
    assert (await api_client.get("/v1/me/updates", headers=other)).json() == []


async def test_slack_event_for_someone_who_never_connected_is_dropped(api_client, fake_services):
    await _connect_slack(api_client, fake_services)
    body = json.dumps(
        {
            "type": "event_callback",
            "team_id": "T1",
            "event_id": "Ev2",
            "authorizations": [{"team_id": "T1", "user_id": "U-other"}],
            "event": {"type": "message", "text": "hi"},
        }
    ).encode()
    resp = await api_client.post(
        "/v1/integrations/slack/events", content=body, headers=_signed_slack_headers(body)
    )
    assert resp.status_code == 200
    assert (await api_client.get("/v1/me/updates")).json() == []


async def test_confluence_sync_pulls_new_activity_once(api_client, fake_services):
    _atlassian_routes(fake_services)
    started = await _connect(api_client, "confluence")
    callback = await api_client.get(
        "/v1/integrations/confluence/callback",
        params={"code": "atl-code", "state": _state_of(started["authorize_url"])},
    )
    await api_client.post(
        "/v1/me/integrations/confirm", json={"confirm_token": callback.json()["confirm_token"]}
    )
    connection_id = (await api_client.get("/v1/me/integrations")).json()[0]["id"]
    search_url = "https://api.atlassian.com/ex/confluence/cloud-1/wiki/rest/api/search"
    fake_services.on(
        "GET",
        search_url,
        {
            "results": [
                {
                    "title": "Roadmap",
                    "url": "/spaces/X/pages/42",
                    "lastModified": "2026-12-13T10:00:00Z",
                    "content": {"id": "42", "type": "page", "version": {"number": 7}},
                },
            ]
        },
    )

    first = await api_client.post(f"/v1/me/integrations/{connection_id}/sync")
    assert first.json() == {"new_updates": 1}
    second = await api_client.post(f"/v1/me/integrations/{connection_id}/sync")
    assert second.json() == {"new_updates": 0}

    cql = fake_services.sent("GET", search_url)[0].url.params["cql"]
    assert "watcher = currentUser()" in cql
    assert "lastmodified >=" in cql
    updates = (await api_client.get("/v1/me/updates?provider=confluence")).json()
    assert updates[0]["summary"] == "Roadmap was updated"
    assert updates[0]["payload"]["version"] == 7


async def test_sync_on_a_push_only_service_is_400(api_client, fake_services):
    await _connect_slack(api_client, fake_services)
    connection_id = (await api_client.get("/v1/me/integrations")).json()[0]["id"]
    resp = await api_client.post(f"/v1/me/integrations/{connection_id}/sync")
    assert resp.status_code == 400


# --- tools for runs -------------------------------------------------------------------


@pytest.fixture
def clean_tool_registry(monkeypatch):
    monkeypatch.setattr(tool_registry, "_registry", {})


async def test_static_tools_resolve_without_touching_the_database(clean_tool_registry):
    echo = ToolSpec(name="echo", description="", parameters={}, handler=lambda a: "x")
    register_tool(echo)
    assert db._session_factory is None
    assert await resolve_agent_tools(["echo"], owner_user_id=None) == (echo,)
    with pytest.raises(KeyError):
        await resolve_agent_tools(["nope"], owner_user_id=None)


async def test_connected_tools_resolve_for_the_runs_owner(
    sqlite_session_factory, fake_services, clean_tool_registry
):
    await _store(
        sqlite_session_factory,
        "slack",
        OAuthTokens("xoxp-user-token"),
        ConnectedAccount("U1", "Acme", {"team_id": "T1"}),
    )

    tools = await resolve_agent_tools(["connected:slack"], owner_user_id="user-test")
    assert {t.name for t in tools} == {
        "slack_post_message",
        "slack_list_channels",
        "slack_read_channel",
        "slack_read_thread",
        "slack_search_messages",
    }
    single = await resolve_agent_tools(["slack_post_message"], owner_user_id="user-test")
    assert [t.name for t in single] == ["slack_post_message"]

    fake_services.on(
        "POST", "https://slack.com/api/chat.postMessage", {"ok": True, "channel": "C1", "ts": "9.9"}
    )
    result = json.loads(single[0].handler({"channel": "C1", "text": "hello"}))
    assert result == {"channel": "C1", "ts": "9.9"}
    sent = fake_services.sent("POST", "https://slack.com/api/chat.postMessage")[0]
    assert sent.headers["Authorization"] == "Bearer xoxp-user-token"
    assert json.loads(sent.content) == {"channel": "C1", "text": "hello"}


async def test_connected_wildcard_gives_whatever_the_owner_has(
    sqlite_session_factory, clean_tool_registry
):
    assert await resolve_agent_tools(["connected:*"], owner_user_id="user-test") == ()
    await _store(
        sqlite_session_factory,
        "confluence",
        OAuthTokens("atl"),
        ConnectedAccount("acc", "Dana @ acme", {"cloud_id": "cloud-1"}),
    )
    tools = await resolve_agent_tools(["connected:*"], owner_user_id="user-test")
    assert {t.name for t in tools} == {
        "confluence_search",
        "confluence_get_page",
        "confluence_create_page",
        "confluence_update_page",
        "confluence_list_spaces",
    }


async def test_missing_connection_or_owner_fails_the_run_without_retrying(
    sqlite_session_factory, clean_tool_registry
):
    with pytest.raises(ApplicationError) as exc_info:
        await resolve_agent_tools(["connected:slack"], owner_user_id="user-test")
    assert exc_info.value.non_retryable
    assert "slack" in str(exc_info.value)

    with pytest.raises(ApplicationError) as exc_info:
        await resolve_agent_tools(["connected:slack"], owner_user_id=None)
    assert exc_info.value.non_retryable

    with pytest.raises(ApplicationError):
        await resolve_agent_tools(["connected:myspace"], owner_user_id="user-test")


async def test_another_users_connection_is_never_used(sqlite_session_factory, clean_tool_registry):
    await _store(
        sqlite_session_factory,
        "slack",
        OAuthTokens("xoxp-theirs"),
        ConnectedAccount("U2", "Acme", {"team_id": "T1"}),
        user_id="someone-else",
    )
    with pytest.raises(ApplicationError):
        await resolve_agent_tools(["connected:slack"], owner_user_id="user-test")


def test_confluence_tools_send_the_expected_requests(fake_services):
    from app.integrations.config import get_integration_settings
    from app.integrations.confluence import ConfluenceProvider

    tools = {
        t.name: t
        for t in ConfluenceProvider(get_integration_settings()).build_tools(
            "atl", ConnectedAccount("acc", "Dana @ acme", {"cloud_id": "cloud-1"})
        )
    }
    wiki = "https://api.atlassian.com/ex/confluence/cloud-1/wiki"
    base = f"{wiki}/rest/api"
    v2 = f"{wiki}/api/v2"
    fake_services.on("GET", f"{base}/search", {"results": []})
    tools["confluence_search"].handler({"query": 'launch "plan"'})
    cql = fake_services.sent("GET", f"{base}/search")[0].url.params["cql"]
    assert cql == 'text ~ "launch \\"plan\\""'

    fake_services.on("GET", f"{v2}/spaces", {"results": [{"id": "65", "key": "ENG"}]})
    fake_services.on("POST", f"{v2}/pages", {"id": "7", "title": "Notes"})
    tools["confluence_create_page"].handler(
        {"space_key": "ENG", "title": "Notes", "body": "line one\n<b>two</b>"}
    )
    created = json.loads(fake_services.sent("POST", f"{v2}/pages")[0].content)
    assert created["spaceId"] == "65"
    assert created["body"] == {
        "representation": "storage",
        "value": "<p>line one</p><p>&lt;b&gt;two&lt;/b&gt;</p>",
    }

    fake_services.on(
        "GET", f"{v2}/pages/7", {"id": "7", "title": "Notes", "version": {"number": 3}}
    )
    fake_services.on("PUT", f"{v2}/pages/7", {"id": "7", "version": {"number": 4}})
    out = json.loads(tools["confluence_update_page"].handler({"page_id": "7", "body": "<p>x</p>"}))
    assert out == {"id": "7", "version": 4}
    put = json.loads(fake_services.sent("PUT", f"{v2}/pages/7")[0].content)
    assert put["version"] == {"number": 4}
    assert put["title"] == "Notes" and put["status"] == "current"

    fake_services.on(
        "GET", f"{v2}/spaces", {"results": [{"id": "65", "key": "ENG", "name": "Engineering"}]}
    )
    spaces = json.loads(tools["confluence_list_spaces"].handler({}))
    assert spaces == [{"key": "ENG", "name": "Engineering"}]


# --- the run carries its owner ------------------------------------------------------


@patch("app.api.service.Client")
async def test_starting_a_run_records_who_started_it(mock_client_cls, api_client):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)
    swarm = await api_client.post(
        "/v1/swarms",
        json={
            "name": "s",
            "agents": [
                {"name": "a", "model": "m", "system_prompt": "p", "tool_names": ["connected:slack"]}
            ],
        },
    )
    resp = await api_client.post(
        f"/v1/swarms/{swarm.json()['id']}/runs",
        json={"task": "t", "credential": {"kind": "api_key", "api_key": "sk"}},
    )
    assert resp.status_code == 201
    workflow_input = mock_client.start_workflow.call_args.args[1]
    assert workflow_input.owner_user_id == "user-test"


async def test_someone_else_cannot_link_their_consent_to_your_user(
    api_client, fake_services, make_token
):
    # The attack the confirm step exists for: the attacker starts a
    # connect, a victim approves on Slack's page, and the attacker tries
    # to end up holding the victim's Slack token. The confirm token goes
    # to the victim's browser; the attacker never sees it, and the victim
    # (a different user) can't confirm a connect the attacker started.
    fake_services.on("POST", "https://slack.com/api/oauth.v2.access", _slack_oauth_ok)
    attacker = {"Authorization": f"Bearer {make_token(user_id='attacker')}"}
    victim = {"Authorization": f"Bearer {make_token(user_id='victim')}"}
    started = await _connect(api_client, "slack", headers=attacker)
    callback = await api_client.get(
        "/v1/integrations/slack/callback",
        params={"code": "the-code", "state": _state_of(started["authorize_url"])},
    )
    token = callback.json()["confirm_token"]

    resp = await api_client.post(
        "/v1/me/integrations/confirm", json={"confirm_token": token}, headers=victim
    )
    assert resp.status_code == 404
    # ...and the token is burned, so it can't be replayed by the starter.
    resp = await api_client.post(
        "/v1/me/integrations/confirm", json={"confirm_token": token}, headers=attacker
    )
    assert resp.status_code == 404
    for who in (attacker, victim):
        assert (await api_client.get("/v1/me/integrations", headers=who)).json() == []


# --- rate limits and paging, same as the other /v1 routes ---------------------------


@pytest.fixture
def small_limits(monkeypatch):
    from app.api import ratelimit
    from app.api.config import Settings

    monkeypatch.setattr(
        ratelimit,
        "get_settings",
        lambda: Settings(api_rate_limit_per_minute=2, webhook_rate_limit_per_minute=2),
    )


async def test_signed_in_integration_routes_are_rate_limited(api_client, small_limits):
    for _ in range(2):
        assert (await api_client.get("/v1/me/integrations")).status_code == 200
    assert (await api_client.get("/v1/integrations/providers")).status_code == 429


async def test_service_called_routes_use_the_webhook_limit(api_client, small_limits):
    for _ in range(2):
        resp = await api_client.get(
            "/v1/integrations/slack/callback", params={"code": "c", "state": "nope"}
        )
        assert resp.status_code == 400
    resp = await api_client.get(
        "/v1/integrations/slack/callback", params={"code": "c", "state": "nope"}
    )
    assert resp.status_code == 429


async def test_updates_page_with_limit_offset_and_a_total(
    api_client, fake_services, sqlite_session_factory
):
    await _connect_slack(api_client, fake_services)
    async with sqlite_session_factory() as session:
        connection = (await service.list_connections(session, "user-test"))[0]
        await service.record_updates(
            session,
            connection,
            [IncomingUpdate(f"ev{i}", "message", f"update {i}") for i in range(5)],
        )
    page = await api_client.get("/v1/me/updates", params={"limit": 2, "offset": 2})
    assert page.status_code == 200
    assert page.headers["X-Total-Count"] == "5"
    assert len(page.json()) == 2
