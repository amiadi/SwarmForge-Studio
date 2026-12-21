"""Tests for the "Collaboration tools" area (app/api/routers/collab.py):
browsing, reading and acting in a connected service as its user, limited
to what the connection was granted.

Slack and Atlassian are stood in for by the same `httpx.MockTransport`
fake as tests/test_integrations.py, so these prove the requests we send
and how we read the answers we expect, not that the real services answer
that way today.
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.api.routers import collab
from app.integrations import service
from app.integrations.base import ConnectedAccount, IncomingUpdate, OAuthTokens
from app.integrations.markup import html_to_markdown, text_to_html_paragraphs
from app.integrations.workspace import ActionSpec, WorkspaceSpec, describe, granted
from tests.test_integrations import FakeServices, _integration_env  # noqa: F401 - fixture

WIKI = "https://api.atlassian.com/ex/confluence/cloud-1/wiki"
CONFLUENCE_SCOPES = (
    "search:confluence",
    "read:page:confluence",
    "read:space:confluence",
    "read:comment:confluence",
    "write:page:confluence",
    "write:comment:confluence",
    "read:user:confluence",
    "read:me",
    "offline_access",
)


@pytest.fixture
def fake_services(monkeypatch):
    from app.integrations import http as integrations_http

    fake = FakeServices()
    transport = httpx.MockTransport(fake._handle)
    monkeypatch.setattr(
        integrations_http, "async_client", lambda: httpx.AsyncClient(transport=transport)
    )
    monkeypatch.setattr(integrations_http, "sync_client", lambda: httpx.Client(transport=transport))
    return fake


def _far() -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=1)


async def _store(session_factory, provider, scopes, config, user_id="user-test", account="acc-1"):
    async with session_factory() as session:
        return await service.save_connection(
            session,
            user_id,
            "org-test",
            provider,
            OAuthTokens(f"{provider}-token", "refresh", _far(), tuple(scopes)),
            ConnectedAccount(account, f"{provider} account", config),
        )


async def _confluence(session_factory, scopes=CONFLUENCE_SCOPES, user_id="user-test"):
    return await _store(
        session_factory,
        "confluence",
        scopes,
        {"cloud_id": "cloud-1", "site_url": "https://acme.atlassian.net", "site_name": "acme"},
        user_id=user_id,
    )


async def _slack(session_factory, scopes=("channels:read", "chat:write", "users:read", "im:read")):
    return await _store(session_factory, "slack", scopes, {"team_id": "T1", "team_name": "Acme"})


# --- pieces ---------------------------------------------------------------------


def test_html_becomes_safe_markdown():
    text = html_to_markdown(
        "<h2>Plan</h2><p>Hello <strong>team</strong>, see "
        '<a href="https://x.example/a">the doc</a> and <a href="javascript:alert(1)">this</a>.</p>'
        "<ul><li>one</li><li>two</li></ul><script>alert(1)</script>"
        "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"
    )
    assert "## Plan" in text
    assert "**team**" in text
    assert "[the doc](https://x.example/a)" in text
    assert "javascript" not in text and "alert" not in text
    assert "- one" in text and "- two" in text
    assert "A | B" in text and "1 | 2" in text


def test_plain_text_becomes_escaped_paragraphs():
    assert text_to_html_paragraphs("a <b>\nc\n\nd") == "<p>a &lt;b&gt;<br/>c</p><p>d</p>"


def test_actions_the_connection_wasnt_granted_are_not_offered():
    spec = WorkspaceSpec(
        layout="docs",
        collections=(),
        actions=(
            ActionSpec("read_it", ("", ""), on="item", fields=(), needs=("read",)),
            ActionSpec("write_it", ("", ""), on="item", fields=(), needs=("read", "write")),
        ),
    )
    described = describe(spec, ["read"])
    assert [a["id"] for a in described["actions"]] == ["read_it"]
    assert described["not_granted"] == ["write_it"]
    # A service that reported no scopes: offered, and the service decides.
    assert granted(("write",), [])


# --- the list of tools ----------------------------------------------------------


async def test_tools_list_shows_connected_and_not_connected(api_client, sqlite_session_factory):
    await _confluence(sqlite_session_factory)
    resp = await api_client.get("/v1/me/collab")
    assert resp.status_code == 200, resp.text
    tools = {t["id"]: t for t in resp.json()["tools"]}
    assert tools["confluence"]["connected"] is True
    assert tools["confluence"]["layout"] == "docs"
    assert tools["confluence"]["live"] == "poll"
    assert {c["id"] for c in tools["confluence"]["collections"]} >= {"recent", "spaces"}
    assert {a["id"] for a in tools["confluence"]["actions"]} == {"create_page", "append", "comment"}
    assert tools["slack"]["connected"] is False
    assert tools["slack"]["connection_id"] is None
    assert tools["slack"]["live"] == "push"


async def test_a_read_only_connection_gets_no_write_actions(api_client, sqlite_session_factory):
    await _confluence(sqlite_session_factory, scopes=("read:page:confluence", "search:confluence"))
    tool = next(
        t
        for t in (await api_client.get("/v1/me/collab")).json()["tools"]
        if t["id"] == "confluence"
    )
    assert tool["actions"] == []
    assert "spaces" not in {c["id"] for c in tool["collections"]}
    resp = await api_client.post(
        "/v1/me/collab/confluence/actions/comment", json={"target": "1", "values": {"text": "x"}}
    )
    assert resp.status_code == 403


async def test_an_unconnected_tool_is_404(api_client):
    resp = await api_client.get("/v1/me/collab/confluence/items", params={"collection": "recent"})
    assert resp.status_code == 404
    assert (await api_client.get("/v1/me/collab/nope/items?collection=x")).status_code == 404


async def test_someone_elses_connection_is_never_used(
    api_client, sqlite_session_factory, fake_services
):
    await _confluence(sqlite_session_factory, user_id="someone-else")
    resp = await api_client.get("/v1/me/collab/confluence/items", params={"collection": "recent"})
    assert resp.status_code == 404
    assert fake_services.requests == []


# --- Confluence -----------------------------------------------------------------


async def test_confluence_recent_and_search(api_client, sqlite_session_factory, fake_services):
    await _confluence(sqlite_session_factory)

    def search(request: httpx.Request) -> dict:
        assert request.headers["Authorization"] == "Bearer confluence-token"
        return {
            "results": [
                {
                    "content": {"id": "11", "type": "page", "title": "Plan"},
                    "title": "Plan",
                    "url": "/spaces/ENG/pages/11/Plan",
                    "excerpt": "the <b>plan</b>",
                    "lastModified": "2026-12-20T10:00:00.000Z",
                    "resultGlobalContainer": {"title": "Engineering"},
                }
            ],
            "totalSize": 30,
            "_links": {"base": "https://acme.atlassian.net/wiki"},
        }

    fake_services.on("GET", f"{WIKI}/rest/api/search", search)
    resp = await api_client.get("/v1/me/collab/confluence/items", params={"collection": "recent"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["items"][0]["id"] == "11"
    assert body["items"][0]["url"] == "https://acme.atlassian.net/wiki/spaces/ENG/pages/11/Plan"
    assert body["items"][0]["subtitle"] == "Engineering · the plan"
    assert body["next_cursor"] == "1"
    cql = parse_qs(urlsplit(str(fake_services.requests[-1].url)).query)["cql"][0]
    assert "currentUser()" in cql

    await api_client.get(
        "/v1/me/collab/confluence/items",
        params={"collection": "pages", "parent": "ENG", "q": 'say "hi"'},
    )
    cql = parse_qs(urlsplit(str(fake_services.requests[-1].url)).query)["cql"][0]
    assert 'space = "ENG"' in cql and 'text ~ "say \\"hi\\""' in cql


async def test_confluence_spaces_open_their_pages(
    api_client, sqlite_session_factory, fake_services
):
    await _confluence(sqlite_session_factory)
    fake_services.on(
        "GET",
        f"{WIKI}/api/v2/spaces",
        {
            "results": [
                {
                    "id": "65",
                    "key": "ENG",
                    "name": "Engineering",
                    "_links": {"webui": "/spaces/ENG"},
                },
            ],
            "_links": {
                "base": "https://acme.atlassian.net/wiki",
                "next": "/wiki/api/v2/spaces?cursor=abc%3D&limit=25",
            },
        },
    )
    listing = (
        await api_client.get("/v1/me/collab/confluence/items", params={"collection": "spaces"})
    ).json()
    assert listing["next_cursor"] == "abc="
    await api_client.get(
        "/v1/me/collab/confluence/items", params={"collection": "spaces", "cursor": "abc="}
    )
    assert fake_services.requests[-1].url.params["cursor"] == "abc="
    items = listing["items"]
    assert items == [
        {
            "id": "ENG",
            "title": "Engineering",
            "kind": "space",
            "subtitle": "ENG",
            "url": "https://acme.atlassian.net/wiki/spaces/ENG",
            "updated_at": None,
            "opens": "pages",
            "status": None,
            "status_tone": None,
            "author": None,
            "unread": False,
        }
    ]


async def test_confluence_page_reads_as_markdown_with_comments(
    api_client, sqlite_session_factory, fake_services
):
    await _confluence(sqlite_session_factory)
    fake_services.on(
        "GET",
        f"{WIKI}/api/v2/pages/11",
        {
            "id": "11",
            "title": "Plan",
            "spaceId": "65",
            "authorId": "u-dana",
            "version": {"number": 3, "authorId": "u-dana", "createdAt": "2026-12-20T10:00:00Z"},
            "body": {"view": {"value": "<p>Step <em>one</em></p>"}},
            "_links": {"base": "https://acme.atlassian.net/wiki", "webui": "/x/11"},
        },
    )
    fake_services.on("GET", f"{WIKI}/api/v2/spaces/65", {"id": "65", "name": "Engineering"})
    fake_services.on(
        "GET",
        f"{WIKI}/api/v2/pages/11/footer-comments",
        {
            "results": [
                {
                    "id": "c1",
                    "body": {"storage": {"value": "<p>Nice</p>"}},
                    "version": {"authorId": "u-lee", "createdAt": "2026-12-20"},
                }
            ]
        },
    )
    fake_services.on(
        "POST",
        f"{WIKI}/api/v2/users-bulk",
        {
            "results": [
                {"accountId": "u-dana", "displayName": "Dana"},
                {"accountId": "u-lee", "displayName": "Lee"},
            ]
        },
    )
    resp = await api_client.get(
        "/v1/me/collab/confluence/item", params={"kind": "page", "id": "11"}
    )
    assert resp.status_code == 200, resp.text
    page = resp.json()
    assert page["body"] == "Step *one*"
    assert page["url"] == "https://acme.atlassian.net/wiki/x/11"
    assert {"key": "space", "value": "Engineering"} in page["facts"]
    assert {"key": "created_by", "value": "Dana"} in page["facts"]
    assert page["comments"][0]["author"] == "Lee" and page["comments"][0]["body"] == "Nice"
    assert fake_services.sent("GET", f"{WIKI}/api/v2/pages/11")[0].url.params["body-format"] == (
        "view"
    )
    asked = json.loads(fake_services.sent("POST", f"{WIKI}/api/v2/users-bulk")[0].content)
    assert sorted(asked["accountIds"]) == ["u-dana", "u-lee"]


async def test_a_confluence_page_still_shows_without_comment_or_name_permissions(
    api_client, sqlite_session_factory, fake_services
):
    # A connection made before comments and names were asked for: the
    # page shows, without comments or names, instead of failing.
    await _confluence(sqlite_session_factory)
    refused = httpx.Response(
        401, json={"code": 401, "message": "Unauthorized; scope does not match"}
    )
    fake_services.on(
        "GET",
        f"{WIKI}/api/v2/pages/11",
        {
            "id": "11",
            "title": "Plan",
            "authorId": "u-dana",
            "body": {"view": {"value": "<p>x</p>"}},
        },
    )
    fake_services.on("GET", f"{WIKI}/api/v2/pages/11/footer-comments", refused)
    fake_services.on("POST", f"{WIKI}/api/v2/users-bulk", refused)
    resp = await api_client.get(
        "/v1/me/collab/confluence/item", params={"kind": "page", "id": "11"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["comments"] == []


async def test_confluence_create_append_and_comment(
    api_client, sqlite_session_factory, fake_services
):
    await _confluence(sqlite_session_factory)
    fake_services.on("GET", f"{WIKI}/api/v2/spaces", {"results": [{"id": "65", "key": "ENG"}]})
    fake_services.on(
        "POST",
        f"{WIKI}/api/v2/pages",
        lambda r: {"id": "22", "_links": {"webui": "/x/22"}},
    )
    fake_services.on(
        "GET",
        f"{WIKI}/api/v2/pages/22",
        {
            "id": "22",
            "status": "current",
            "title": "New",
            "version": {"number": 1},
            "body": {"storage": {"value": "<p>old</p>"}},
        },
    )
    fake_services.on("PUT", f"{WIKI}/api/v2/pages/22", {"id": "22"})
    fake_services.on("POST", f"{WIKI}/api/v2/footer-comments", {"id": "c9"})

    created = await api_client.post(
        "/v1/me/collab/confluence/actions/create_page",
        json={"target": "ENG", "values": {"title": "New", "body": "hello <you>"}},
    )
    assert created.status_code == 200, created.text
    assert created.json()["item_id"] == "22"
    assert fake_services.sent("GET", f"{WIKI}/api/v2/spaces")[0].url.params["keys"] == "ENG"
    sent = json.loads(fake_services.sent("POST", f"{WIKI}/api/v2/pages")[0].content)
    assert sent["spaceId"] == "65" and sent["status"] == "current"
    assert sent["body"] == {"representation": "storage", "value": "<p>hello &lt;you&gt;</p>"}

    appended = await api_client.post(
        "/v1/me/collab/confluence/actions/append", json={"target": "22", "values": {"text": "more"}}
    )
    assert appended.status_code == 200, appended.text
    put = json.loads(fake_services.sent("PUT", f"{WIKI}/api/v2/pages/22")[0].content)
    assert put["version"]["number"] == 2
    assert put["id"] == "22" and put["status"] == "current" and put["title"] == "New"
    assert put["body"] == {"representation": "storage", "value": "<p>old</p><p>more</p>"}

    commented = await api_client.post(
        "/v1/me/collab/confluence/actions/comment", json={"target": "22", "values": {"text": "ok"}}
    )
    assert commented.status_code == 200, commented.text
    comment = json.loads(fake_services.sent("POST", f"{WIKI}/api/v2/footer-comments")[0].content)
    assert comment == {"pageId": "22", "body": {"representation": "storage", "value": "<p>ok</p>"}}

    missing = await api_client.post(
        "/v1/me/collab/confluence/actions/comment", json={"target": "22", "values": {}}
    )
    assert missing.status_code == 400


async def test_writes_are_in_the_audit_log_without_their_text(
    api_client, sqlite_session_factory, fake_services
):
    await _confluence(sqlite_session_factory)
    fake_services.on("POST", f"{WIKI}/api/v2/footer-comments", {"id": "c9"})
    await api_client.post(
        "/v1/me/collab/confluence/actions/comment",
        json={"target": "22", "values": {"text": "secret words"}},
    )
    events = (await api_client.get("/v1/audit/events", params={"action": "collab.action"})).json()
    assert events, "the action should be audited"
    assert "secret words" not in json.dumps(events)
    assert events[0]["details"]["tool"] == "confluence"
    assert events[0]["details"]["target"] == "22"


async def test_service_errors_become_clear_answers(
    api_client, sqlite_session_factory, fake_services
):
    await _confluence(sqlite_session_factory)
    fake_services.on(
        "GET", f"{WIKI}/rest/api/search", httpx.Response(401, json={"message": "expired"})
    )
    resp = await api_client.get("/v1/me/collab/confluence/items", params={"collection": "recent"})
    assert resp.status_code == 409
    assert "reconnect" in resp.json()["detail"]
    fake_services.on(
        "GET", f"{WIKI}/rest/api/search", httpx.Response(403, json={"message": "no access"})
    )
    resp = await api_client.get("/v1/me/collab/confluence/items", params={"collection": "recent"})
    assert resp.status_code == 403 and "no access" in resp.json()["detail"]
    # Atlassian's answer to a call the connection has no scope for.
    fake_services.on(
        "GET",
        f"{WIKI}/rest/api/search",
        httpx.Response(401, json={"code": 401, "message": "Unauthorized; scope does not match"}),
    )
    resp = await api_client.get("/v1/me/collab/confluence/items", params={"collection": "recent"})
    assert resp.status_code == 403
    assert "lacks a permission" in resp.json()["detail"] and "reconnect" in resp.json()["detail"]


async def test_confluence_home_is_the_personal_space_or_home(
    api_client, sqlite_session_factory, fake_services
):
    await _confluence(sqlite_session_factory)
    resp = await api_client.get("/v1/me/collab/confluence/home")
    assert resp.json() == {"url": "https://acme.atlassian.net/wiki/home"}
    fake_services.on(
        "POST",
        f"{WIKI}/api/v2/users-bulk",
        {"results": [{"accountId": "acc-1", "personalSpaceId": "98"}]},
    )
    fake_services.on(
        "GET",
        f"{WIKI}/api/v2/spaces/98",
        {"_links": {"base": "https://acme.atlassian.net/wiki", "webui": "/spaces/~acc-1"}},
    )
    resp = await api_client.get("/v1/me/collab/confluence/home")
    assert resp.json() == {"url": "https://acme.atlassian.net/wiki/spaces/~acc-1"}


# --- Slack ----------------------------------------------------------------------


async def test_slack_channels_messages_and_post(api_client, sqlite_session_factory, fake_services):
    await _slack(sqlite_session_factory)
    fake_services.on(
        "GET",
        "https://slack.com/api/conversations.list",
        {
            "ok": True,
            "channels": [
                {"id": "C2", "name": "random"},
                {"id": "C1", "name": "general", "topic": {"value": "Everyone"}},
            ],
            "response_metadata": {"next_cursor": ""},
        },
    )
    fake_services.on(
        "GET",
        "https://slack.com/api/conversations.info",
        {"ok": True, "channel": {"id": "C1", "name": "general"}},
    )
    fake_services.on(
        "GET",
        "https://slack.com/api/conversations.history",
        {
            "ok": True,
            "messages": [
                {"ts": "1700000100.0", "user": "U1", "text": "second <@U2>"},
                {"ts": "1700000000.0", "user": "U2", "text": "first <https://x.example|link>"},
            ],
        },
    )
    fake_services.on(
        "GET",
        "https://slack.com/api/users.info",
        lambda r: {
            "ok": True,
            "user": {"real_name": {"U1": "Ami", "U2": "Dana"}[r.url.params["user"]]},
        },
    )
    fake_services.on("POST", "https://slack.com/api/chat.postMessage", {"ok": True})

    items = (
        await api_client.get("/v1/me/collab/slack/items", params={"collection": "channels"})
    ).json()["items"]
    assert [i["title"] for i in items] == ["#general", "#random"]
    assert items[0]["url"] == "https://app.slack.com/client/T1/C1"

    channel = (
        await api_client.get("/v1/me/collab/slack/item", params={"kind": "channel", "id": "C1"})
    ).json()
    assert [c["author"] for c in channel["comments"]] == ["Dana", "Ami"]
    assert channel["comments"][0]["body"] == "first [link](https://x.example)"
    assert channel["comments"][1]["body"] == "second @Dana"

    posted = await api_client.post(
        "/v1/me/collab/slack/actions/post", json={"target": "C1", "values": {"text": "hi"}}
    )
    assert posted.status_code == 200, posted.text
    sent = json.loads(
        fake_services.sent("POST", "https://slack.com/api/chat.postMessage")[0].content
    )
    assert sent == {"channel": "C1", "text": "hi"}


async def test_slack_errors_map_to_clear_answers(api_client, sqlite_session_factory, fake_services):
    await _slack(sqlite_session_factory)
    fake_services.on(
        "GET",
        "https://slack.com/api/conversations.list",
        {"ok": False, "error": "token_revoked"},
    )
    resp = await api_client.get("/v1/me/collab/slack/items", params={"collection": "channels"})
    assert resp.status_code == 409


async def test_slack_search_needs_its_scope(api_client, sqlite_session_factory):
    await _slack(sqlite_session_factory)
    resp = await api_client.get(
        "/v1/me/collab/slack/items", params={"collection": "search", "q": "x"}
    )
    assert resp.status_code == 403


async def test_slack_home_is_the_workspace(api_client, sqlite_session_factory):
    await _slack(sqlite_session_factory)
    assert (await api_client.get("/v1/me/collab/slack/home")).json() == {
        "url": "https://app.slack.com/client/T1"
    }


# --- updates --------------------------------------------------------------------


async def test_recent_updates_lead_to_their_item(api_client, sqlite_session_factory):
    connection = await _slack(sqlite_session_factory)
    async with sqlite_session_factory() as session:
        await service.record_updates(
            session,
            connection,
            [IncomingUpdate("e1", "message", "hi", {"channel": "C1", "ts": "1.0"})],
        )
    updates = (await api_client.get("/v1/me/collab/updates", params={"tool": "slack"})).json()
    assert updates[0]["open"] == {"tool": "slack", "kind": "channel", "id": "C1"}


async def test_the_stream_sends_new_updates_and_pulls_services(sqlite_session_factory, monkeypatch):
    monkeypatch.setenv("SWARMFORGE_COLLAB_STREAM_POLL_SECONDS", "0")
    connection = await _slack(sqlite_session_factory)
    await _confluence(sqlite_session_factory)
    pulled = AsyncMock(return_value=0)
    monkeypatch.setattr(collab.service, "sync_connection", pulled)

    class Request:
        checks = 0

        async def is_disconnected(self) -> bool:
            self.checks += 1
            return self.checks > 3

    chunks = []
    async for chunk in collab.update_stream(Request(), sqlite_session_factory, "user-test"):
        chunks.append(chunk)
        if len(chunks) == 1:
            async with sqlite_session_factory() as session:
                await service.record_updates(
                    session,
                    connection,
                    [IncomingUpdate("e2", "message", "new one", {"channel": "C1", "ts": "2.0"})],
                )
    assert chunks[0].startswith("event: ready")
    updates = [c for c in chunks if c.startswith("event: update")]
    assert len(updates) == 1 and "new one" in updates[0]
    # Only Confluence is pulled: Slack pushes.
    assert pulled.await_count == 1


# --- the Slack app, ready-made for the system admin ------------------------------


def test_admin_gets_a_ready_made_slack_app():
    from app.api.routers.admin_integrations import is_public_address
    from app.integrations.slack import USER_SCOPES, app_manifest, new_app_link

    assert is_public_address("https://sf.example.com")
    assert not is_public_address("https://api.sf.internal")
    assert not is_public_address("https://192.168.1.159")
    assert not is_public_address("http://sf.example.com")

    manifest = app_manifest("https://sf.example.com/v1/integrations/slack/callback", None)
    assert manifest["oauth_config"]["scopes"]["user"] == list(USER_SCOPES)
    assert manifest["settings"]["token_rotation_enabled"] is True
    assert "event_subscriptions" not in manifest["settings"]
    link = new_app_link(manifest)
    query = parse_qs(urlsplit(link).query)
    assert link.startswith("https://api.slack.com/apps?")
    assert json.loads(query["manifest_json"][0]) == manifest


@pytest.mark.parametrize(
    "body,status,words",
    [
        (
            {"code": 401, "message": "Unauthorized"},
            409,
            "no longer accepts this connection (Unauthorized)",
        ),
        (
            {"code": 401, "message": "Unauthorized; scope does not match"},
            403,
            "lacks a permission this needs (Unauthorized; scope does not match)",
        ),
        (None, 409, "no longer accepts this connection; reconnect it"),
    ],
)
def test_a_refused_token_says_why(body, status, words):
    from app.integrations.workspace import WorkspaceError

    response = httpx.Response(401, json=body) if body else httpx.Response(401, text="")
    error = WorkspaceError.from_response(response, "Confluence")
    assert error.status == status
    assert words in str(error)


async def test_a_refused_token_gets_one_retry_with_a_new_one(
    api_client, sqlite_session_factory, fake_services
):
    await _confluence(sqlite_session_factory)

    def search(request: httpx.Request) -> httpx.Response:
        if request.headers["Authorization"] == "Bearer confluence-token":
            return httpx.Response(401, json={"code": 401, "message": "Unauthorized"})
        return httpx.Response(200, json={"results": [], "_links": {}})

    fake_services.on("GET", f"{WIKI}/rest/api/search", search)
    fake_services.on(
        "POST",
        "https://auth.atlassian.com/oauth/token",
        {"access_token": "new-token", "refresh_token": "refresh-2", "expires_in": 3600},
    )
    resp = await api_client.get("/v1/me/collab/confluence/items", params={"collection": "recent"})
    assert resp.status_code == 200, resp.text
    assert len(fake_services.sent("POST", "https://auth.atlassian.com/oauth/token")) == 1
    # The next request uses the new token straight away.
    await api_client.get("/v1/me/collab/confluence/items", params={"collection": "recent"})
    assert fake_services.requests[-1].headers["Authorization"] == "Bearer new-token"


async def test_a_token_still_refused_after_a_new_one_asks_to_reconnect(
    api_client, sqlite_session_factory, fake_services
):
    await _confluence(sqlite_session_factory)
    refused = httpx.Response(401, json={"code": 401, "message": "Unauthorized"})
    fake_services.on("GET", f"{WIKI}/rest/api/search", refused)
    fake_services.on(
        "POST",
        "https://auth.atlassian.com/oauth/token",
        {"access_token": "new-token", "refresh_token": "refresh-2", "expires_in": 3600},
    )
    resp = await api_client.get("/v1/me/collab/confluence/items", params={"collection": "recent"})
    assert resp.status_code == 409
    assert "no longer accepts this connection (Unauthorized)" in resp.json()["detail"]
