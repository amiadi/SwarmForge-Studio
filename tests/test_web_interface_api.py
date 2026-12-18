"""What the web interface (stage 3, PR 1) added to the API: the org-wide
runs list, stopping a run, deleting a swarm, the tool catalog, the
X-SwarmForge-Org space switch with GET /v1/me/orgs, the account
security endpoints, and serving the built interface at /app.

SQLite and a mocked Temporal, like tests/test_api_routes.py; Zitadel is
an httpx.MockTransport.
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import jwt
import pytest
from temporalio.client import WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from app.api import config as api_config
from app.api.config import Settings, get_settings
from app.api.models import ToolCatalogEntry
from app.api.routers import account as account_router
from app.api.routers import web as web_router
from app.api.zitadel_account import ZitadelAccount
from app.tools import ToolSpec
from app.tools.catalog import publish_tools

_RESOURCE_OWNER_CLAIM = "urn:zitadel:iam:user:resourceowner:id"
_RESOURCE_OWNER_NAME_CLAIM = "urn:zitadel:iam:user:resourceowner:name"
_PROJECT_ROLES_CLAIM = "urn:zitadel:iam:org:project:roles"


def _swarm(name="web-swarm"):
    return {"name": name, "agents": [{"name": "a", "model": "m", "system_prompt": "s"}]}


def _temporal(mock_client_cls, status=WorkflowExecutionStatus.RUNNING):
    client = AsyncMock()
    client.start_workflow = AsyncMock(return_value=MagicMock())
    handle = AsyncMock()
    handle.describe = AsyncMock(return_value=MagicMock(status=status))
    handle.cancel = AsyncMock()
    client.get_workflow_handle = MagicMock(return_value=handle)
    mock_client_cls.connect = AsyncMock(return_value=client)
    return client, handle


async def _start(api_client, swarm_id, task="do it", headers=None):
    resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs",
        json={"task": task, "credential": {"kind": "api_key", "api_key": "sk"}},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# --- the org-wide runs list ----------------------------------------------


@patch("app.api.service.Client")
async def test_runs_list_is_newest_first_with_swarm_names_and_filters(cls, api_client):
    _temporal(cls)
    one = (await api_client.post("/v1/swarms", json=_swarm("one"))).json()
    two = (await api_client.post("/v1/swarms", json=_swarm("two"))).json()
    first = await _start(api_client, one["id"], "write the report")
    second = await _start(api_client, two["id"], "check the logs")

    resp = await api_client.get("/v1/runs")
    assert resp.status_code == 200
    assert resp.headers["X-Total-Count"] == "2"
    body = resp.json()
    assert [r["id"] for r in body] == [second["id"], first["id"]]
    assert body[0]["swarm_name"] == "two"
    assert body[0]["started_by"] == "user-test"
    assert body[0]["trigger"] == "api"

    by_swarm = (await api_client.get("/v1/runs", params={"swarm_id": one["id"]})).json()
    assert [r["id"] for r in by_swarm] == [first["id"]]
    by_text = await api_client.get("/v1/runs", params={"q": "REPORT"})
    assert [r["id"] for r in by_text.json()] == [first["id"]]
    assert by_text.headers["X-Total-Count"] == "1"
    # `%` is matched as text, not as a wildcard.
    assert (await api_client.get("/v1/runs", params={"q": "%"})).json() == []
    running = await api_client.get("/v1/runs", params={"status": "running"})
    assert len(running.json()) == 2
    assert (await api_client.get("/v1/runs", params={"status": "nope"})).status_code == 422


@patch("app.api.service.Client")
async def test_one_run_and_a_stopped_run_carry_the_swarm_name(cls, api_client):
    # The run page's title is "Run of <swarm>": it reads a single run.
    _temporal(cls)
    swarm = (await api_client.post("/v1/swarms", json=_swarm("named"))).json()
    run = await _start(api_client, swarm["id"])
    resp = await api_client.get(f"/v1/runs/{run['id']}")
    assert resp.status_code == 200
    assert resp.json()["swarm_name"] == "named"
    stopped = await api_client.post(f"/v1/runs/{run['id']}/cancel")
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["swarm_name"] == "named"


@patch("app.api.service.Client")
async def test_runs_list_mine_and_org_isolation(cls, api_client, make_token):
    _temporal(cls)
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    mine = await _start(api_client, swarm["id"])
    other_user = {"Authorization": f"Bearer {make_token(user_id='someone-else')}"}
    theirs = await _start(api_client, swarm["id"], headers=other_user)

    all_runs = (await api_client.get("/v1/runs")).json()
    assert {r["id"] for r in all_runs} == {mine["id"], theirs["id"]}
    only_mine = (await api_client.get("/v1/runs", params={"mine": "true"})).json()
    assert [r["id"] for r in only_mine] == [mine["id"]]

    outsider = {"Authorization": f"Bearer {make_token(org_id='org-other')}"}
    assert (await api_client.get("/v1/runs", headers=outsider)).json() == []


@patch("app.api.service.Client")
async def test_runs_list_brings_finished_runs_up_to_date(cls, api_client):
    _, handle = _temporal(cls, status=WorkflowExecutionStatus.CANCELED)
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    await _start(api_client, swarm["id"])

    body = (await api_client.get("/v1/runs")).json()
    assert body[0]["status"] == "cancelled"


@patch("app.api.service.Client")
async def test_runs_list_still_answers_when_temporal_is_down(cls, api_client):
    client, handle = _temporal(cls)
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    await _start(api_client, swarm["id"])
    handle.describe = AsyncMock(side_effect=RuntimeError("temporal is down"))

    resp = await api_client.get("/v1/runs")
    assert resp.status_code == 200
    assert resp.json()[0]["status"] == "running"


# --- stopping a run ------------------------------------------------------------


@patch("app.api.service.Client")
async def test_cancel_run_stops_the_workflow_and_marks_it(cls, api_client):
    _, handle = _temporal(cls)
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    run = await _start(api_client, swarm["id"])

    resp = await api_client.post(f"/v1/runs/{run['id']}/cancel")
    assert resp.status_code == 200
    assert resp.json()["status"] == "cancelled"
    handle.cancel.assert_awaited_once()

    again = await api_client.post(f"/v1/runs/{run['id']}/cancel")
    assert again.status_code == 409

    events = (await api_client.get("/v1/audit/events", params={"action": "run.cancel"})).json()
    assert any(e["resource_id"] == run["id"] for e in events)


@patch("app.api.service.Client")
async def test_cancel_run_gone_from_temporal_still_marks_it(cls, api_client):
    _, handle = _temporal(cls)
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    run = await _start(api_client, swarm["id"])
    handle.cancel = AsyncMock(side_effect=RPCError("not found", RPCStatusCode.NOT_FOUND, b""))

    resp = await api_client.post(f"/v1/runs/{run['id']}/cancel")
    assert resp.status_code == 200
    assert resp.json()["status"] == "cancelled"


@patch("app.api.service.Client")
async def test_cancel_run_needs_editor(cls, api_client, make_token):
    _temporal(cls)
    body = _swarm() | {"visibility": "org", "org_level": "by_role"}
    swarm = (await api_client.post("/v1/swarms", json=body)).json()
    run = await _start(api_client, swarm["id"])
    viewer = {"Authorization": f"Bearer {make_token(roles=('viewer',), user_id='v')}"}
    resp = await api_client.post(f"/v1/runs/{run['id']}/cancel", headers=viewer)
    assert resp.status_code == 403
    assert (await api_client.post("/v1/runs/nope/cancel")).status_code == 404


# --- deleting a swarm ------------------------------------------------------------


@patch("app.api.service.Client")
async def test_delete_swarm_with_run_still_going_is_refused(cls, api_client):
    _temporal(cls)
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    run = await _start(api_client, swarm["id"])

    assert (await api_client.delete(f"/v1/swarms/{swarm['id']}")).status_code == 409
    await api_client.post(f"/v1/runs/{run['id']}/cancel")
    assert (await api_client.delete(f"/v1/swarms/{swarm['id']}")).status_code == 204
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}")).status_code == 404
    assert (await api_client.get(f"/v1/runs/{run['id']}")).status_code == 404
    assert (await api_client.delete(f"/v1/swarms/{swarm['id']}")).status_code == 404


async def test_delete_swarm_needs_editor_and_is_audited(api_client, make_token):
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    viewer = {"Authorization": f"Bearer {make_token(roles=('viewer',))}"}
    assert (await api_client.delete(f"/v1/swarms/{swarm['id']}", headers=viewer)).status_code == 403
    assert (await api_client.delete(f"/v1/swarms/{swarm['id']}")).status_code == 204
    events = (await api_client.get("/v1/audit/events", params={"action": "swarm.delete"})).json()
    assert events and events[0]["details"]["name"] == "web-swarm"


# --- spaces: X-SwarmForge-Org and GET /v1/me/orgs --------------------------


def _token(rsa_key, **claims):
    base = {"sub": "multi", "iss": get_settings().zitadel_issuer}
    base.update(claims)
    return {"Authorization": f"Bearer {jwt.encode(base, rsa_key, algorithm='RS256')}"}


@pytest.fixture
def multi_org(make_token, _rsa_key):
    # make_token points app.api.auth at this key.
    make_token()
    return _token(
        _rsa_key,
        **{
            _RESOURCE_OWNER_CLAIM: "org-home",
            _RESOURCE_OWNER_NAME_CLAIM: "Home Org",
            _PROJECT_ROLES_CLAIM: {
                "admin": {"org-home": "home.example"},
                "viewer": {"org-guest": "guest.example"},
            },
        },
    )


async def test_me_orgs_lists_home_other_orgs_and_personal(api_client, multi_org):
    resp = await api_client.get("/v1/me/orgs", headers=multi_org)
    assert resp.status_code == 200
    assert resp.json() == [
        {"id": "org-home", "name": "Home Org", "roles": ["admin"], "personal": False, "home": True},
        {
            "id": "org-guest",
            "name": "guest.example",
            "roles": ["viewer"],
            "personal": False,
            "home": False,
        },
        {"id": "personal", "name": "", "roles": [], "personal": True, "home": False},
    ]
    assert (
        await api_client.get("/v1/me/orgs", headers={"Authorization": "Bearer x"})
    ).status_code == 401


async def test_org_header_acts_in_that_org_with_only_its_roles(api_client, multi_org):
    guest = {**multi_org, "X-SwarmForge-Org": "org-guest"}
    me = (await api_client.get("/v1/me", headers=guest)).json()
    assert me["org_id"] == "org-guest"
    assert me["roles"] == ["viewer"]
    # Admin at home doesn't make them more than a viewer here.
    assert (await api_client.post("/v1/swarms", json=_swarm(), headers=guest)).status_code == 403

    home = {**multi_org, "X-SwarmForge-Org": "org-home"}
    assert (await api_client.post("/v1/swarms", json=_swarm(), headers=home)).status_code == 201
    assert len((await api_client.get("/v1/swarms", headers=multi_org)).json()) == 1
    assert (await api_client.get("/v1/swarms", headers=guest)).json() == []


async def test_org_header_for_an_org_without_a_role_is_refused(api_client, multi_org):
    stranger = {**multi_org, "X-SwarmForge-Org": "org-stranger"}
    resp = await api_client.get("/v1/swarms", headers=stranger)
    assert resp.status_code == 403
    assert "GET /v1/me/orgs" in resp.json()["detail"]


async def test_personal_space_has_its_own_swarms(api_client, multi_org):
    personal = {**multi_org, "X-SwarmForge-Org": "personal"}
    me = (await api_client.get("/v1/me", headers=personal)).json()
    assert me["org_id"] == "personal:multi"
    created = await api_client.post("/v1/swarms", json=_swarm("mine"), headers=personal)
    assert created.status_code == 201
    assert [s["name"] for s in (await api_client.get("/v1/swarms", headers=personal)).json()] == [
        "mine"
    ]
    assert (await api_client.get("/v1/swarms", headers=multi_org)).json() == []
    # Org-only parts stay closed in a personal space.
    assert (await api_client.get("/v1/connections", headers=personal)).status_code == 403


# --- the tool catalog ------------------------------------------------------------


def _noop(_: dict) -> str:
    return ""


async def test_tools_lists_the_catalog_and_connected_services(api_client, sqlite_session_factory):
    async with sqlite_session_factory() as session:
        await publish_tools(
            session,
            [
                ToolSpec(
                    "web_search",
                    "Search the web",
                    {"type": "object"},
                    _noop,
                    frozenset({"network"}),
                ),
                ToolSpec("calc", "Arithmetic", {"type": "object"}, _noop),
            ],
        )
        old = ToolCatalogEntry(
            name="gone",
            description="",
            permissions=[],
            parameters={},
            seen_at=datetime.now(timezone.utc) - timedelta(days=30),
        )
        session.add(old)
        await session.commit()

    tools = {t["name"]: t for t in (await api_client.get("/v1/tools")).json()}
    assert tools["web_search"]["kind"] == "tool"
    assert tools["web_search"]["permissions"] == ["network"]
    assert tools["web_search"]["allowed"] is True
    assert tools["gone"]["stale"] is True
    assert tools["calc"]["stale"] is False
    assert tools["connected:slack"]["kind"] == "connected"
    assert "connected:*" in tools

    await api_client.put(
        "/v1/security/tool-policy",
        json={"denied_tools": ["calc"], "denied_permissions": ["network"]},
    )
    tools = {t["name"]: t for t in (await api_client.get("/v1/tools")).json()}
    assert tools["calc"]["allowed"] is False
    assert "denied" in tools["calc"]["refusal"]
    assert tools["web_search"]["allowed"] is False
    assert "network" in tools["web_search"]["refusal"]
    assert tools["connected:*"]["allowed"] is True


async def test_publish_tools_updates_what_a_tool_says(sqlite_session_factory):
    async with sqlite_session_factory() as session:
        await publish_tools(session, [ToolSpec("t", "old", {}, _noop)])
        await publish_tools(session, [ToolSpec("t", "new", {"type": "object"}, _noop)])
    async with sqlite_session_factory() as session:
        entry = await session.get(ToolCatalogEntry, "t")
        assert entry.description == "new"
        assert entry.parameters == {"type": "object"}


# --- account security --------------------------------------------------------------


class FakeZitadel:
    """Zitadel's user and session APIs, as far as the account page uses
    them."""

    def __init__(self, password="right-password"):
        self.password = password
        self.calls: list[tuple[str, str, dict]] = []
        self.totp = False
        self.sessions = {
            "s-mine": "user-test",
            "s-theirs": "someone-else",
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        path = request.url.path
        self.calls.append((request.method, path, body))
        assert request.headers["authorization"] == "Bearer admin-token"
        if path == "/v2/users/user-test" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "user": {
                        "preferredLoginName": "pat@example.org",
                        "human": {
                            "profile": {"displayName": "Pat"},
                            "email": {"email": "pat@example.org", "isVerified": True},
                        },
                    }
                },
            )
        if path == "/v2/users/user-test/authentication_methods":
            methods = ["AUTHENTICATION_METHOD_TYPE_PASSWORD"]
            if self.totp:
                methods.append("AUTHENTICATION_METHOD_TYPE_TOTP")
            return httpx.Response(200, json={"authMethodTypes": methods})
        if path == "/v2/sessions" and request.method == "POST":
            if body["checks"]["password"]["password"] != self.password:
                return httpx.Response(400, json={"message": "Password is invalid"})
            return httpx.Response(200, json={"sessionId": "s-check"})
        if path == "/v2/sessions/search":
            return httpx.Response(
                200,
                json={
                    "sessions": [
                        {
                            "id": sid,
                            "creationDate": "2026-12-16T10:00:00Z",
                            "factors": {"user": {"id": uid}},
                            "userAgent": {"description": "Firefox", "ip": "10.0.0.5"},
                        }
                        for sid, uid in self.sessions.items()
                    ]
                },
            )
        if path.startswith("/v2/sessions/") and request.method == "DELETE":
            self.sessions.pop(path.rsplit("/", 1)[1], None)
            return httpx.Response(200, json={})
        if path == "/v2/users/user-test/password":
            if body.get("currentPassword") != self.password:
                return httpx.Response(400, json={"message": "Password is invalid"})
            self.password = body["newPassword"]["password"]
            return httpx.Response(200, json={})
        if path == "/v2/users/user-test/totp" and request.method == "POST":
            return httpx.Response(200, json={"uri": "otpauth://totp/x?secret=ABC", "secret": "ABC"})
        if path == "/v2/users/user-test/totp/verify":
            if body["code"] != "123456":
                return httpx.Response(400, json={"message": "Code is invalid"})
            self.totp = True
            return httpx.Response(200, json={})
        if path == "/v2/users/user-test/totp" and request.method == "DELETE":
            self.totp = False
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"message": f"unexpected {request.method} {path}"})


@pytest.fixture
def fake_zitadel(monkeypatch, tmp_path):
    token = tmp_path / "admin.pat"
    token.write_text("admin-token\n")
    settings = Settings(zitadel_admin_token_path=str(token), zitadel_api_url="http://zitadel:8080")
    fake = FakeZitadel()
    transport = httpx.MockTransport(fake.handler)
    monkeypatch.setattr(
        account_router,
        "_account",
        lambda user: ZitadelAccount(settings, user.user_id, transport=transport),
    )
    return fake


async def test_account_summary(api_client, fake_zitadel):
    resp = await api_client.get("/v1/me/account")
    assert resp.status_code == 200
    assert resp.json() == {
        "user_id": "user-test",
        "login_name": "pat@example.org",
        "display_name": "Pat",
        "email": "pat@example.org",
        "email_verified": True,
        "methods": ["password"],
        "has_password": True,
    }


async def test_account_needs_no_org_role(api_client, fake_zitadel, make_token):
    no_role = {"Authorization": f"Bearer {make_token(roles=())}"}
    assert (await api_client.get("/v1/me/account", headers=no_role)).status_code == 200


async def test_password_change_checks_the_current_password(api_client, fake_zitadel):
    wrong = await api_client.post(
        "/v1/me/account/password",
        json={"current_password": "nope", "new_password": "a-new-password"},
    )
    assert wrong.status_code == 400
    ok = await api_client.post(
        "/v1/me/account/password",
        json={"current_password": "right-password", "new_password": "a-new-password"},
    )
    assert ok.status_code == 204
    assert fake_zitadel.password == "a-new-password"
    events = (await api_client.get("/v1/me/audit/events")).json()
    actions = [(e["action"], e["outcome"]) for e in events]
    assert ("account.password.change", "success") in actions
    assert ("account.password.change", "denied") in actions
    assert "a-new-password" not in json.dumps(events)


async def test_totp_add_verify_and_remove_with_password(api_client, fake_zitadel):
    start = await api_client.post("/v1/me/account/totp")
    assert start.json() == {"uri": "otpauth://totp/x?secret=ABC", "secret": "ABC"}
    bad = await api_client.post("/v1/me/account/totp/verify", json={"code": "000000"})
    assert bad.status_code == 400
    assert (
        await api_client.post("/v1/me/account/totp/verify", json={"code": "12"})
    ).status_code == 422
    assert (
        await api_client.post("/v1/me/account/totp/verify", json={"code": "123456"})
    ).status_code == 204
    assert "totp" in (await api_client.get("/v1/me/account")).json()["methods"]

    refused = await api_client.post("/v1/me/account/totp/remove", json={"password": "nope"})
    assert refused.status_code == 400
    assert fake_zitadel.totp is True
    assert not any(m == "DELETE" and p.endswith("/totp") for m, p, _ in fake_zitadel.calls)

    removed = await api_client.post(
        "/v1/me/account/totp/remove", json={"password": "right-password"}
    )
    assert removed.status_code == 204
    assert fake_zitadel.totp is False
    # The throwaway session made for the password check is gone again.
    assert ("DELETE", "/v2/sessions/s-check", {}) in fake_zitadel.calls


async def test_signed_in_places_are_only_the_callers(api_client, fake_zitadel):
    places = (await api_client.get("/v1/me/account/sessions")).json()
    assert [p["id"] for p in places] == ["s-mine"]
    assert places[0]["user_agent"] == "Firefox"
    assert (await api_client.delete("/v1/me/account/sessions/s-theirs")).status_code == 404
    assert "s-theirs" in fake_zitadel.sessions
    assert (await api_client.delete("/v1/me/account/sessions/s-mine")).status_code == 204
    assert "s-mine" not in fake_zitadel.sessions


async def test_account_without_a_zitadel_credential_is_501(api_client, monkeypatch):
    monkeypatch.setattr(
        account_router, "_account", lambda user: ZitadelAccount(Settings(), user.user_id)
    )
    assert (await api_client.get("/v1/me/account")).status_code == 501


# --- serving the interface -------------------------------------------------------


@pytest.fixture
def built_web(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>")
    (dist / "assets" / "index-abc123.js").write_text("console.log(1)")
    (dist / "favicon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("not for you")
    settings = Settings(
        web_dir=str(dist), web_client_id="web-client", zitadel_issuer="https://auth.example.org"
    )
    monkeypatch.setattr(web_router, "get_settings", lambda: settings)
    return dist


async def test_web_serves_files_and_falls_back_to_index(api_client, built_web):
    page = await api_client.get("/app/runs/some-run")
    assert page.status_code == 200
    assert "id=root" in page.text
    assert page.headers["cache-control"] == "no-cache"
    csp = page.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "connect-src 'self' https://auth.example.org" in csp
    asset = await api_client.get("/app/assets/index-abc123.js")
    assert asset.status_code == 200
    assert "immutable" in asset.headers["cache-control"]
    assert (await api_client.get("/app/favicon.svg")).headers["cache-control"] == "no-cache"
    assert (await api_client.get("/app/assets/missing.js")).status_code == 404


async def test_web_never_serves_files_outside_its_folder(api_client, built_web):
    resp = await api_client.get("/app/..%2Fsecret.txt")
    assert "not for you" not in resp.text


async def test_web_redirects_and_config(api_client, built_web):
    assert (await api_client.get("/")).headers["location"] == "/app/"
    assert (await api_client.get("/app")).headers["location"] == "/app/"
    config = (await api_client.get("/app/config.json")).json()
    assert config["authority"] == "https://auth.example.org"
    assert config["client_id"] == "web-client"
    # A list, one scope each: the interface joins them for Zitadel.
    assert isinstance(config["scopes"], list)
    assert "openid" in config["scopes"]
    assert "urn:zitadel:iam:org:project:role:admin" in config["scopes"]
    assert config["error"] is None


async def test_web_config_on_the_dev_stack_follows_the_browsers_host(api_client, monkeypatch):
    settings = Settings(zitadel_issuer="http://localhost:8081", zitadel_login_client_id="dev")
    monkeypatch.setattr(web_router, "get_settings", lambda: settings)
    config = (await api_client.get("http://192.168.1.50:8000/app/config.json")).json()
    assert config["authority"] == "http://192.168.1.50:8081"
    assert config["client_id"] == "dev"


async def test_web_config_without_a_client_says_why(api_client, monkeypatch):
    monkeypatch.setattr(web_router, "get_settings", lambda: Settings())
    assert "SWARMFORGE_WEB_CLIENT_ID" in (await api_client.get("/app/config.json")).json()["error"]


async def test_web_not_built_is_404(api_client, monkeypatch, tmp_path):
    monkeypatch.setattr(web_router, "get_settings", lambda: Settings(web_dir=str(tmp_path)))
    resp = await api_client.get("/app/")
    assert resp.status_code == 404
    assert "isn't built" in resp.json()["detail"]


def test_settings_reads_web_client_id(monkeypatch):
    monkeypatch.setenv("SWARMFORGE_WEB_CLIENT_ID", "abc")
    assert api_config.Settings().web_client_id == "abc"


def test_browser_description_keeps_each_part_once():
    from app.api.zitadel_account import tidy_agent

    assert (
        tidy_agent("Chrome Headless, 159.0.0.0, , , Blink, 159.0.0.0, , Linux, x86_64,")
        == "Chrome Headless, 159.0.0.0, Blink, Linux, x86_64"
    )
    assert tidy_agent(" , ,") is None
    assert tidy_agent(None) is None
