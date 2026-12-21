"""Tests for Jira, Jira Service Management and Bitbucket in the
"Collaboration tools" area, and for an org's collaboration settings.

Atlassian and Bitbucket are stood in for by the same `httpx.MockTransport`
fake as tests/test_integrations.py: these prove the requests we send and
how we read the answers we expect, not the real services.
"""

import base64
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.integrations import service
from app.integrations.base import ConnectedAccount, OAuthTokens
from app.integrations.confluence import for_site, scopes_for
from app.integrations.jira import adf
from app.integrations.runtime import resolve_agent_tools
from tests.test_integrations import FakeServices, _integration_env  # noqa: F401 - fixture

API = "https://api.atlassian.com"
JIRA = "https://api.atlassian.com/ex/jira/cloud-1"
BB = "https://api.bitbucket.org/2.0"
JIRA_SCOPES = ("read:jira-work", "write:jira-work", "read:jira-user", "read:me", "offline_access")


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


@pytest.fixture
def jira_on(monkeypatch):
    monkeypatch.setenv("SWARMFORGE_ATLASSIAN_PRODUCTS", '["confluence", "jira", "jsm"]')


@pytest.fixture
def bitbucket_on(monkeypatch):
    monkeypatch.setenv("SWARMFORGE_BITBUCKET_CLIENT_ID", "bb-key")
    monkeypatch.setenv("SWARMFORGE_BITBUCKET_CLIENT_SECRET", "bb-secret")


def _far() -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=1)


async def _atlassian(session_factory, products=("confluence", "jira"), scopes=JIRA_SCOPES, **extra):
    config = {
        "cloud_id": "cloud-1",
        "site_url": "https://acme.atlassian.net",
        "site_name": "acme",
        "products": list(products),
        **extra,
    }
    async with session_factory() as session:
        return await service.save_connection(
            session,
            "user-test",
            "org-test",
            "confluence",
            OAuthTokens("atl-token", "refresh", _far(), tuple(scopes)),
            ConnectedAccount("acc-1", "Dana @ acme", config),
        )


# --- the one Atlassian sign-in ------------------------------------------------------


def test_the_sign_in_asks_for_every_chosen_product():
    scopes = scopes_for(["confluence", "jira", "jsm"])
    assert "search:confluence" in scopes and "read:jira-work" in scopes
    assert "read:servicedesk-request" in scopes
    assert scopes[-2:] == ("read:me", "offline_access")
    assert "read:jira-work" not in scopes_for(["confluence"])


async def test_connect_url_carries_jira_scopes_when_turned_on(api_client, jira_on):
    resp = await api_client.post("/v1/me/integrations/confluence/connect")
    scope = parse_qs(urlsplit(resp.json()["authorize_url"]).query)["scope"][0].split()
    assert "read:jira-work" in scope and "write:page:confluence" in scope


async def test_the_site_with_most_products_is_used(api_client, fake_services, jira_on):
    from tests.test_integrations import _connect, _state_of

    fake_services.on(
        "POST",
        "https://auth.atlassian.com/oauth/token",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600, "scope": "read:me"},
    )
    fake_services.on(
        "GET",
        "https://api.atlassian.com/oauth/token/accessible-resources",
        [
            {
                "id": "s1",
                "name": "wiki",
                "url": "https://w.atlassian.net",
                "scopes": ["search:confluence"],
            },
            {
                "id": "s2",
                "name": "acme",
                "url": "https://acme.atlassian.net",
                "scopes": ["search:confluence", "read:jira-work"],
            },
        ],
    )
    fake_services.on("GET", "https://api.atlassian.com/me", {"account_id": "a1", "name": "Dana"})
    for site in ("s1", "s2"):
        fake_services.on("GET", f"{API}/ex/confluence/{site}/wiki/api/v2/spaces", {"results": []})
    fake_services.on("GET", f"{API}/ex/jira/s2/rest/api/3/myself", {"accountId": "a1"})
    started = await _connect(api_client, "confluence")
    back = await api_client.get(
        "/v1/integrations/confluence/callback",
        params={"code": "c", "state": _state_of(started["authorize_url"])},
    )
    confirmed = await api_client.post(
        "/v1/me/integrations/confirm", json={"confirm_token": back.json()["confirm_token"]}
    )
    config = confirmed.json()["config"]
    assert config["cloud_id"] == "s2"
    assert config["products"] == ["confluence", "jira"]
    assert [s["cloud_id"] for s in config["sites"]] == ["s1", "s2"]


def _two_sites(fake_services):
    fake_services.on(
        "POST",
        "https://auth.atlassian.com/oauth/token",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600, "scope": "read:me"},
    )
    fake_services.on(
        "GET",
        "https://api.atlassian.com/oauth/token/accessible-resources",
        [
            {
                "id": "s1",
                "name": "old",
                "url": "https://old.atlassian.net",
                "scopes": ["search:confluence"],
            },
            {
                "id": "s2",
                "name": "acme",
                "url": "https://acme.atlassian.net",
                "scopes": ["search:confluence"],
            },
        ],
    )
    fake_services.on("GET", "https://api.atlassian.com/me", {"account_id": "a1", "name": "Dana"})


async def _callback(api_client):
    from tests.test_integrations import _connect, _state_of

    started = await _connect(api_client, "confluence")
    return await api_client.get(
        "/v1/integrations/confluence/callback",
        params={"code": "c", "state": _state_of(started["authorize_url"])},
    )


async def test_a_site_that_refuses_confluence_is_never_used(api_client, fake_services):
    _two_sites(fake_services)
    refused = httpx.Response(401, json={"code": 401, "message": "Unauthorized"})
    fake_services.on("GET", f"{API}/ex/confluence/s1/wiki/api/v2/spaces", refused)
    fake_services.on("GET", f"{API}/ex/confluence/s2/wiki/api/v2/spaces", {"results": []})
    back = await _callback(api_client)
    confirmed = await api_client.post(
        "/v1/me/integrations/confirm", json={"confirm_token": back.json()["confirm_token"]}
    )
    config = confirmed.json()["config"]
    assert config["cloud_id"] == "s2"
    assert [s["cloud_id"] for s in config["sites"]] == ["s2"]


async def test_connecting_says_why_atlassian_refused(api_client, fake_services):
    _two_sites(fake_services)
    scope = httpx.Response(401, json={"code": 401, "message": "Unauthorized; scope does not match"})
    fake_services.on("GET", f"{API}/ex/confluence/s1/wiki/api/v2/spaces", scope)
    fake_services.on("GET", f"{API}/ex/confluence/s2/wiki/api/v2/spaces", scope)
    back = await _callback(api_client)
    assert back.status_code == 502
    error = back.json()["error"]
    assert error.startswith("Atlassian refused Confluence on https://old.atlassian.net: HTTP 401")
    assert "scope does not match" in error


def test_an_org_that_allows_only_its_site_gets_that_site():
    account = ConnectedAccount(
        "a",
        "n",
        {
            "cloud_id": "s1",
            "site_url": "https://other.atlassian.net",
            "sites": [
                {"cloud_id": "s1", "site_url": "https://other.atlassian.net", "products": ["jira"]},
                {"cloud_id": "s2", "site_url": "https://acme.atlassian.net", "products": ["jira"]},
            ],
        },
    )
    assert for_site(account, None) is account
    assert for_site(account, ["https://acme.atlassian.net/"]).config["cloud_id"] == "s2"
    assert for_site(account, ["https://nope.atlassian.net"]) is None


# --- Jira ---------------------------------------------------------------------------


async def test_jira_shows_only_when_turned_on_and_connected(
    api_client, sqlite_session_factory, jira_on
):
    await _atlassian(sqlite_session_factory, products=("confluence",))
    tools = {t["id"]: t for t in (await api_client.get("/v1/me/collab")).json()["tools"]}
    assert tools["jira"]["connected"] is False  # this connection's site has no Jira
    assert tools["confluence"]["connected"] is True


async def test_jira_lists_my_issues_with_status(
    api_client, sqlite_session_factory, fake_services, jira_on
):
    await _atlassian(sqlite_session_factory)

    def search(request: httpx.Request) -> dict:
        sent = json.loads(request.content)
        assert "assignee = currentUser()" in sent["jql"] and 'text ~ "login"' in sent["jql"]
        return {
            "issues": [
                {
                    "key": "SF-7",
                    "fields": {
                        "summary": "Fix login",
                        "status": {
                            "name": "In Progress",
                            "statusCategory": {"key": "indeterminate"},
                        },
                        "project": {"name": "SwarmForge"},
                        "assignee": {"displayName": "Dana"},
                        "updated": "2026-12-20T10:00:00.000+0200",
                    },
                }
            ],
            "nextPageToken": "next-1",
        }

    fake_services.on("POST", f"{JIRA}/rest/api/3/search/jql", search)
    resp = await api_client.get(
        "/v1/me/collab/jira/items", params={"collection": "mine", "q": "login"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    item = body["items"][0]
    assert (item["id"], item["title"], item["status"], item["status_tone"]) == (
        "SF-7",
        "Fix login",
        "In Progress",
        "warn",
    )
    assert item["url"] == "https://acme.atlassian.net/browse/SF-7"
    assert body["next_cursor"] == "next-1"


async def test_jira_issue_reads_and_acts(
    api_client, sqlite_session_factory, fake_services, jira_on
):
    await _atlassian(sqlite_session_factory)
    fake_services.on(
        "GET",
        f"{JIRA}/rest/api/3/issue/SF-7",
        {
            "key": "SF-7",
            "fields": {
                "summary": "Fix login",
                "status": {"name": "To Do", "statusCategory": {"key": "new"}},
                "priority": {"name": "High"},
                "comment": {"comments": [{"id": "1", "author": {"displayName": "Lee"}}]},
            },
            "renderedFields": {
                "description": "<p>Steps</p>",
                "comment": {"comments": [{"body": "<p>On it</p>"}]},
            },
        },
    )
    fake_services.on("POST", f"{JIRA}/rest/api/3/issue/SF-7/comment", {"id": "2"})
    fake_services.on(
        "GET",
        f"{JIRA}/rest/api/3/issue/SF-7/transitions",
        {"transitions": [{"id": "31", "name": "Done"}]},
    )
    fake_services.on("POST", f"{JIRA}/rest/api/3/issue/SF-7/transitions", httpx.Response(204))
    fake_services.on("PUT", f"{JIRA}/rest/api/3/issue/SF-7/assignee", httpx.Response(204))
    fake_services.on("POST", f"{JIRA}/rest/api/3/issue", {"key": "SF-8"})

    issue = (
        await api_client.get("/v1/me/collab/jira/item", params={"kind": "issue", "id": "SF-7"})
    ).json()
    assert issue["title"] == "SF-7 · Fix login"
    assert issue["body"] == "Steps"
    assert issue["comments"][0] == {"author": "Lee", "body": "On it", "at": None, "id": "1"}
    assert {"key": "priority", "value": "High"} in issue["facts"]

    transitions = await api_client.get(
        "/v1/me/collab/jira/items", params={"collection": "transitions", "parent": "SF-7"}
    )
    assert transitions.json()["items"][0]["id"] == "31"

    for action, values in (
        ("comment", {"text": "a\nb"}),
        ("transition", {"transition": "31"}),
        ("assign_to_me", {}),
    ):
        resp = await api_client.post(
            f"/v1/me/collab/jira/actions/{action}", json={"target": "SF-7", "values": values}
        )
        assert resp.status_code == 200, (action, resp.text)
    comment = json.loads(
        fake_services.sent("POST", f"{JIRA}/rest/api/3/issue/SF-7/comment")[0].content
    )
    assert comment["body"] == adf("a\nb")
    assert comment["body"]["content"][0]["content"][1] == {"type": "hardBreak"}
    assigned = json.loads(
        fake_services.sent("PUT", f"{JIRA}/rest/api/3/issue/SF-7/assignee")[0].content
    )
    assert assigned == {"accountId": "acc-1"}

    created = await api_client.post(
        "/v1/me/collab/jira/actions/create_issue",
        json={"target": "SF", "values": {"type": "Bug", "summary": "Broken", "description": "x"}},
    )
    assert created.json()["item_id"] == "SF-8"
    sent = json.loads(fake_services.sent("POST", f"{JIRA}/rest/api/3/issue")[0].content)
    assert sent["fields"]["project"] == {"key": "SF"}
    assert sent["fields"]["issuetype"] == {"name": "Bug"}


async def test_jira_requests_need_their_scope(api_client, sqlite_session_factory, jira_on):
    await _atlassian(sqlite_session_factory)
    resp = await api_client.get("/v1/me/collab/jira/items", params={"collection": "requests"})
    assert resp.status_code == 403


async def test_connected_jira_gives_an_agent_the_jira_tools(sqlite_session_factory, jira_on):
    await _atlassian(sqlite_session_factory)
    tools = await resolve_agent_tools(["connected:jira"], "user-test")
    names = {t.name for t in tools}
    assert {"jira_search", "jira_create_issue"} <= names


async def test_jira_updates_are_pulled_and_lead_to_the_issue(
    api_client, sqlite_session_factory, fake_services, jira_on
):
    connection = await _atlassian(sqlite_session_factory, products=("jira",))
    fake_services.on(
        "POST",
        f"{JIRA}/rest/api/3/search/jql",
        {
            "issues": [
                {
                    "key": "SF-9",
                    "fields": {"summary": "New", "status": {"name": "To Do"}, "updated": "u1"},
                }
            ]
        },
    )
    synced = await api_client.post(f"/v1/me/integrations/{connection.id}/sync")
    assert synced.json() == {"new_updates": 1}
    updates = (await api_client.get("/v1/me/collab/updates", params={"tool": "jira"})).json()
    assert updates[0]["open"] == {"tool": "jira", "kind": "issue", "id": "SF-9"}


# --- Bitbucket ------------------------------------------------------------------------


async def test_bitbucket_connects_and_works_with_pull_requests(
    api_client, fake_services, bitbucket_on
):
    from tests.test_integrations import _connect, _state_of

    def token(request: httpx.Request) -> dict:
        expected = base64.b64encode(b"bb-key:bb-secret").decode()
        assert request.headers["Authorization"] == f"Basic {expected}"
        assert parse_qs(request.content.decode())["grant_type"] == ["authorization_code"]
        return {
            "access_token": "bb-a",
            "refresh_token": "bb-r",
            "expires_in": 7200,
            "scope": "account repository pullrequest:write",
        }

    fake_services.on("POST", "https://bitbucket.org/site/oauth2/access_token", token)
    fake_services.on(
        "GET", f"{BB}/user", {"account_id": "bb-1", "uuid": "{u-1}", "display_name": "Dana"}
    )
    started = await _connect(api_client, "bitbucket")
    assert started["authorize_url"].startswith("https://bitbucket.org/site/oauth2/authorize?")
    back = await api_client.get(
        "/v1/integrations/bitbucket/callback",
        params={"code": "c", "state": _state_of(started["authorize_url"])},
    )
    confirmed = await api_client.post(
        "/v1/me/integrations/confirm", json={"confirm_token": back.json()["confirm_token"]}
    )
    assert "pullrequest" in confirmed.json()["scopes"]  # implied by pullrequest:write

    pr = {
        "id": 4,
        "title": "Add Jira",
        "state": "OPEN",
        "destination": {"repository": {"full_name": "acme/sf"}, "branch": {"name": "main"}},
        "source": {"branch": {"name": "feat"}},
        "author": {"display_name": "Dana"},
        "links": {"html": {"href": "https://bitbucket.org/acme/sf/pull-requests/4"}},
        "summary": {"html": "<p>Adds Jira</p>"},
    }
    fake_services.on("GET", f"{BB}/pullrequests/%7Bu-1%7D", {"values": [pr]})
    fake_services.on("GET", f"{BB}/repositories/acme/sf/pullrequests/4", pr)
    fake_services.on("GET", f"{BB}/repositories/acme/sf/pullrequests/4/comments", {"values": []})
    fake_services.on("POST", f"{BB}/repositories/acme/sf/pullrequests/4/comments", {"id": 1})

    items = (
        await api_client.get("/v1/me/collab/bitbucket/items", params={"collection": "my_prs"})
    ).json()["items"]
    assert items[0]["id"] == "acme/sf#4" and items[0]["status"] == "OPEN"
    detail = (
        await api_client.get(
            "/v1/me/collab/bitbucket/item", params={"kind": "pr", "id": "acme/sf#4"}
        )
    ).json()
    assert detail["body"] == "Adds Jira"
    assert {"key": "branch", "value": "feat → main"} in detail["facts"]
    resp = await api_client.post(
        "/v1/me/collab/bitbucket/actions/comment",
        json={"target": "acme/sf#4", "values": {"text": "LGTM"}},
    )
    assert resp.status_code == 200, resp.text
    sent = fake_services.sent("POST", f"{BB}/repositories/acme/sf/pullrequests/4/comments")
    assert json.loads(sent[0].content) == {"content": {"raw": "LGTM"}}


async def test_bitbucket_refuses_a_bad_pull_request_id(
    api_client, sqlite_session_factory, bitbucket_on
):
    async with sqlite_session_factory() as session:
        await service.save_connection(
            session,
            "user-test",
            "org-test",
            "bitbucket",
            OAuthTokens("t", None, _far(), ("pullrequest",)),
            ConnectedAccount("bb-1", "Dana", {}),
        )
    resp = await api_client.get(
        "/v1/me/collab/bitbucket/item", params={"kind": "pr", "id": "../../x"}
    )
    assert resp.status_code == 404


# --- the org's settings -----------------------------------------------------------------


async def test_org_admin_turns_a_tool_off_for_members(
    api_client, sqlite_session_factory, make_token
):
    async with sqlite_session_factory() as session:
        await service.save_connection(
            session,
            "user-test",
            "org-test",
            "slack",
            OAuthTokens("t", None, _far(), ()),
            ConnectedAccount("U1", "Acme", {"team_id": "T1"}),
        )
    viewer = {"Authorization": f"Bearer {make_token(roles=('viewer',))}"}
    refused = await api_client.put(
        "/v1/org/collab-settings", json={"disabled_tools": ["slack"]}, headers=viewer
    )
    assert refused.status_code == 403
    saved = await api_client.put(
        "/v1/org/collab-settings",
        json={"disabled_tools": ["slack"], "atlassian_sites": ["acme.atlassian.net"]},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["atlassian_sites"] == ["https://acme.atlassian.net"]
    assert (await api_client.get("/v1/org/collab-settings", headers=viewer)).status_code == 200

    tools = {t["id"]: t for t in (await api_client.get("/v1/me/collab")).json()["tools"]}
    assert tools["slack"]["org_blocked"] == "your organization turned Slack off"
    resp = await api_client.get("/v1/me/collab/slack/items", params={"collection": "channels"})
    assert resp.status_code == 403
    connect = await api_client.post("/v1/me/integrations/slack/connect")
    assert connect.status_code == 403

    bad = await api_client.put("/v1/org/collab-settings", json={"disabled_tools": ["nope"]})
    assert bad.status_code == 422


async def test_org_sites_keep_atlassian_to_the_orgs_own_site(
    api_client, sqlite_session_factory, jira_on
):
    await _atlassian(sqlite_session_factory)
    await api_client.put(
        "/v1/org/collab-settings", json={"atlassian_sites": ["https://other.atlassian.net"]}
    )
    tools = {t["id"]: t for t in (await api_client.get("/v1/me/collab")).json()["tools"]}
    assert tools["jira"]["site_blocked"] is True
    resp = await api_client.get("/v1/me/collab/jira/items", params={"collection": "mine"})
    assert resp.status_code == 403
    assert resp.json()["detail"].startswith(
        "your organization uses Jira only on https://other.atlassian.net;"
    )


# --- the system admin ---------------------------------------------------------------------


async def test_system_admin_picks_atlassian_products(api_client, make_token, monkeypatch):
    monkeypatch.delenv("SWARMFORGE_ATLASSIAN_CLIENT_ID", raising=False)
    monkeypatch.delenv("SWARMFORGE_ATLASSIAN_CLIENT_SECRET", raising=False)
    api_client.headers["Authorization"] = (
        f"Bearer {make_token(roles=('admin', 'system_admin'), user_id='u-root')}"
    )
    listed = await api_client.get("/v1/admin/integrations")
    assert listed.status_code == 200, listed.text
    atlassian = next(a for a in listed.json() if a["provider"] == "confluence")
    assert atlassian["products"] == ["confluence"]
    assert [c["id"] for c in atlassian["product_choices"]] == ["confluence", "jira", "jsm"]
    bitbucket = next(a for a in listed.json() if a["provider"] == "bitbucket")
    assert bitbucket["redirect_uri"].endswith("/v1/integrations/bitbucket/callback")
    saved = await api_client.put(
        "/v1/admin/integrations/confluence",
        json={
            "enabled": True,
            "client_id": "atl",
            "client_secret": "s",
            "products": ["jira", "confluence"],
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["products"] == ["confluence", "jira"]
    assert "read:jira-work" in saved.json()["scopes"]
    none = await api_client.put(
        "/v1/admin/integrations/confluence", json={"enabled": True, "products": []}
    )
    assert none.status_code == 422


async def test_jira_left_out_by_atlassian_says_what_the_app_lacks(
    api_client, fake_services, jira_on
):
    from app.integrations.confluence import CONFLUENCE_ONLY

    granted = " ".join((*CONFLUENCE_ONLY, "read:me", "offline_access"))
    fake_services.on(
        "POST",
        "https://auth.atlassian.com/oauth/token",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600, "scope": granted},
    )
    fake_services.on(
        "GET",
        "https://api.atlassian.com/oauth/token/accessible-resources",
        [
            {
                "id": "s2",
                "name": "acme",
                "url": "https://acme.atlassian.net",
                "scopes": list(CONFLUENCE_ONLY),
            }
        ],
    )
    fake_services.on("GET", "https://api.atlassian.com/me", {"account_id": "a1", "name": "Dana"})
    fake_services.on("GET", f"{API}/ex/confluence/s2/wiki/api/v2/spaces", {"results": []})
    back = await _callback(api_client)
    confirmed = await api_client.post(
        "/v1/me/integrations/confirm", json={"confirm_token": back.json()["confirm_token"]}
    )
    config = confirmed.json()["config"]
    assert config["products"] == ["confluence"]
    assert config["missing"]["jira"]["scopes"] == [
        "read:jira-work",
        "write:jira-work",
        "read:jira-user",
    ]
    tools = {t["id"]: t for t in (await api_client.get("/v1/me/collab")).json()["tools"]}
    assert (
        tools["confluence"]["connected"] is True
        and tools["confluence"]["unavailable_reason"] is None
    )
    assert tools["jira"]["connected"] is False
    reason = tools["jira"]["unavailable_reason"]
    assert "Jira's permissions" in reason and "read:jira-work" in reason


async def test_an_app_without_confluence_scopes_fails_with_the_list(api_client, fake_services):
    fake_services.on(
        "POST",
        "https://auth.atlassian.com/oauth/token",
        {
            "access_token": "a",
            "refresh_token": "r",
            "expires_in": 3600,
            "scope": "search:confluence read:me",
        },
    )
    fake_services.on(
        "GET",
        "https://api.atlassian.com/oauth/token/accessible-resources",
        [
            {
                "id": "s2",
                "name": "acme",
                "url": "https://acme.atlassian.net",
                "scopes": ["search:confluence"],
            }
        ],
    )
    fake_services.on("GET", "https://api.atlassian.com/me", {"account_id": "a1", "name": "Dana"})
    scope = httpx.Response(401, json={"code": 401, "message": "Unauthorized; scope does not match"})
    fake_services.on("GET", f"{API}/ex/confluence/s2/wiki/api/v2/spaces", scope)
    back = await _callback(api_client)
    error = back.json()["error"]
    assert "scope does not match" in error
    assert "didn't give these permissions: read:page:confluence, read:space:confluence" in error


# --- a personal API token -------------------------------------------------------------


def test_only_an_atlassian_cloud_site_takes_a_token():
    from app.integrations.confluence import site_host

    assert site_host("acme") == "acme.atlassian.net"
    assert site_host(" https://Acme.atlassian.net/wiki/spaces/X ") == "acme.atlassian.net"
    for bad in (
        "evil.example.com",
        "acme.atlassian.net.evil.com",
        "http://acme.atlassian.net",
        "https://user@acme.atlassian.net",
        "https://acme.atlassian.net:8443",
        "a.b.atlassian.net",
    ):
        with pytest.raises(ValueError):
            site_host(bad)


def _token_site(fake_services, confluence=200, jira=401):
    fake_services.on("GET", "https://acme.atlassian.net/_edge/tenant_info", {"cloudId": "c-9"})
    fake_services.on(
        "GET",
        f"{API}/ex/confluence/c-9/wiki/api/v2/spaces",
        httpx.Response(
            confluence, json={"results": []} if confluence == 200 else {"message": "Unauthorized"}
        ),
    )
    fake_services.on(
        "GET",
        f"{API}/ex/jira/c-9/rest/api/3/myself",
        httpx.Response(
            jira, json={"accountId": "x"} if jira == 200 else {"message": "Unauthorized"}
        ),
    )


async def test_a_scoped_token_connects_the_products_it_reaches(
    api_client, fake_services, sqlite_session_factory, jira_on
):
    _token_site(fake_services)
    resp = await api_client.post(
        "/v1/me/integrations/confluence/token",
        json={"site": "acme", "email": "dana@acme.com", "api_token": "tok-123"},
    )
    assert resp.status_code == 200, resp.text
    config = resp.json()["config"]
    assert config["products"] == ["confluence"] and config["via"] == "gateway"
    assert config["method"] == "token" and config["cloud_id"] == "c-9"
    probe = fake_services.sent("GET", f"{API}/ex/confluence/c-9/wiki/api/v2/spaces")[0]
    expected = "Basic " + base64.b64encode(b"dana@acme.com:tok-123").decode()
    assert probe.headers["Authorization"] == expected
    assert "tok-123" not in resp.text
    # The workspace then calls Confluence with the same token.
    fake_services.on("GET", f"{API}/ex/confluence/c-9/wiki/rest/api/search", {"results": []})
    listed = await api_client.get("/v1/me/collab/confluence/items", params={"collection": "recent"})
    assert listed.status_code == 200, listed.text
    assert fake_services.requests[-1].headers["Authorization"] == expected
    tools = {t["id"]: t for t in (await api_client.get("/v1/me/collab")).json()["tools"]}
    assert tools["confluence"]["token_connect"] is True
    assert "doesn't reach Jira" in tools["jira"]["unavailable_reason"]
    events = (
        await api_client.get("/v1/audit/events", params={"action": "integration.connect"})
    ).json()
    assert events and "tok-123" not in json.dumps(events)
    assert events[0]["details"]["method"] == "api_token"


async def test_a_token_without_scopes_uses_the_site_address(api_client, fake_services, jira_on):
    _token_site(fake_services, confluence=401, jira=401)
    fake_services.on("GET", "https://acme.atlassian.net/wiki/api/v2/spaces", {"results": []})
    fake_services.on("GET", "https://acme.atlassian.net/rest/api/3/myself", {"accountId": "x"})
    resp = await api_client.post(
        "/v1/me/integrations/confluence/token",
        json={"site": "acme.atlassian.net", "email": "dana@acme.com", "api_token": "tok"},
    )
    assert resp.status_code == 200, resp.text
    config = resp.json()["config"]
    assert config["via"] == "site" and config["products"] == ["confluence", "jira"]


async def test_a_refused_token_says_why(api_client, fake_services):
    _token_site(fake_services, confluence=401)
    resp = await api_client.post(
        "/v1/me/integrations/confluence/token",
        json={"site": "acme", "email": "dana@acme.com", "api_token": "tok"},
    )
    assert resp.status_code == 400
    assert resp.json()["detail"].startswith("Atlassian refused the token (Confluence: HTTP 401")
    bad = await api_client.post(
        "/v1/me/integrations/confluence/token",
        json={"site": "evil.example.com", "email": "dana@acme.com", "api_token": "tok"},
    )
    assert bad.status_code == 400
    assert bad.json()["detail"] == (
        "the site must be an Atlassian Cloud address such as acme.atlassian.net"
    )
    assert fake_services.sent("GET", "https://evil.example.com/_edge/tenant_info") == []
    slack = await api_client.post(
        "/v1/me/integrations/slack/token",
        json={"site": "acme", "email": "dana@acme.com", "api_token": "tok"},
    )
    assert slack.status_code == 404


async def test_a_site_listed_once_per_product_is_one_site_with_both(
    api_client, fake_services, jira_on
):
    from app.integrations.confluence import CONFLUENCE_ONLY

    fake_services.on(
        "POST",
        "https://auth.atlassian.com/oauth/token",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600, "scope": "read:me"},
    )
    fake_services.on(
        "GET",
        "https://api.atlassian.com/oauth/token/accessible-resources",
        [
            {
                "id": "s2",
                "name": "acme",
                "url": "https://acme.atlassian.net",
                "scopes": list(CONFLUENCE_ONLY),
            },
            {
                "id": "s2",
                "name": "acme",
                "url": "https://acme.atlassian.net",
                "scopes": ["read:jira-work", "write:jira-work", "read:jira-user"],
            },
        ],
    )
    fake_services.on("GET", "https://api.atlassian.com/me", {"account_id": "a1", "name": "Dana"})
    fake_services.on("GET", f"{API}/ex/confluence/s2/wiki/api/v2/spaces", {"results": []})
    fake_services.on("GET", f"{API}/ex/jira/s2/rest/api/3/myself", {"accountId": "a1"})
    back = await _callback(api_client)
    confirmed = await api_client.post(
        "/v1/me/integrations/confirm", json={"confirm_token": back.json()["confirm_token"]}
    )
    config = confirmed.json()["config"]
    assert config["products"] == ["confluence", "jira"]
    assert [s["cloud_id"] for s in config["sites"]] == ["s2"]
    tools = {t["id"]: t for t in (await api_client.get("/v1/me/collab")).json()["tools"]}
    assert tools["jira"]["connected"] is True
