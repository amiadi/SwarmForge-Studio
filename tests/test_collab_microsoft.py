"""Tests for Microsoft 365 (Outlook, OneDrive, Teams): personal and work
accounts, an org's own tenant and app, and the collaboration screens.

Microsoft is stood in for by the same `httpx.MockTransport` fake as the
other integration tests: these prove the requests we send and how we
read the answers we expect, not the real Microsoft Graph.
"""

import base64
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.integrations import service
from app.integrations.base import ConnectedAccount, OAuthTokens
from app.integrations.microsoft import PERSONAL_TENANT, setup_script
from tests.test_integrations import FakeServices, _integration_env  # noqa: F401 - fixture

GRAPH = "https://graph.microsoft.com/v1.0"
LOGIN = "https://login.microsoftonline.com"
ALL = (
    "User.Read",
    "offline_access",
    "Mail.ReadWrite",
    "Mail.Send",
    "Calendars.ReadWrite",
    "Files.ReadWrite",
    "Chat.Read",
    "ChatMessage.Send",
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


@pytest.fixture(autouse=True)
def microsoft_app(monkeypatch):
    monkeypatch.setenv("SWARMFORGE_MICROSOFT_CLIENT_ID", "sys-app")
    monkeypatch.setenv("SWARMFORGE_MICROSOFT_CLIENT_SECRET", "sys-secret")


def _id_token(tid: str) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"tid": tid}).encode()).decode().rstrip("=")
    return f"e30.{payload}.sig"


def _far() -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=1)


async def _store(session_factory, kind="work", scopes=ALL, tenant="organizations", org_app=False):
    async with session_factory() as session:
        return await service.save_connection(
            session,
            "user-test",
            "org-test",
            "microsoft365",
            OAuthTokens("ms-token", "ms-refresh", _far(), tuple(scopes)),
            ConnectedAccount(
                "me-1", "Dana Levi", {"kind": kind, "tenant": tenant, "org_app": org_app}
            ),
        )


def _query(url: str) -> dict:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


# --- who signs in where --------------------------------------------------------------


async def test_personal_space_signs_in_at_common_without_teams(api_client, make_token):
    personal = {"Authorization": f"Bearer {make_token(org_id='personal:user-test', roles=())}"}
    resp = await api_client.post("/v1/me/integrations/microsoft365/connect", headers=personal)
    assert resp.status_code == 200, resp.text
    url = resp.json()["authorize_url"]
    assert url.startswith(f"{LOGIN}/common/oauth2/v2.0/authorize?")
    scope = _query(url)["scope"].split()
    assert "https://graph.microsoft.com/Mail.Send" in scope
    assert "offline_access" in scope
    assert not any("Chat" in s for s in scope)
    assert _query(url)["client_id"] == "sys-app"


async def test_org_space_signs_in_at_work_accounts_or_the_orgs_tenant(api_client):
    url = (await api_client.post("/v1/me/integrations/microsoft365/connect")).json()[
        "authorize_url"
    ]
    assert url.startswith(f"{LOGIN}/organizations/")
    assert "https://graph.microsoft.com/Chat.Read" in _query(url)["scope"].split()

    saved = await api_client.put(
        "/v1/org/collab-settings",
        json={
            "microsoft_tenant": "acme.onmicrosoft.com",
            "microsoft_client_id": "org-app",
            "microsoft_client_secret": "org-secret",
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["has_microsoft_secret"] is True
    assert "org-secret" not in json.dumps(body)
    assert body["microsoft_admin_consent_url"].startswith(
        f"{LOGIN}/acme.onmicrosoft.com/v2.0/adminconsent?"
    )
    assert _query(body["microsoft_admin_consent_url"])["client_id"] == "org-app"
    assert "az ad app permission admin-consent" in body["microsoft_setup_script"]

    url = (await api_client.post("/v1/me/integrations/microsoft365/connect")).json()[
        "authorize_url"
    ]
    assert url.startswith(f"{LOGIN}/acme.onmicrosoft.com/oauth2/v2.0/authorize?")
    assert _query(url)["client_id"] == "org-app"

    kept = await api_client.put(
        "/v1/org/collab-settings",
        json={"microsoft_tenant": "acme.onmicrosoft.com", "microsoft_client_id": "org-app"},
    )
    assert kept.json()["has_microsoft_secret"] is True  # left out: the saved one stays
    bad = await api_client.put("/v1/org/collab-settings", json={"microsoft_tenant": "common"})
    assert bad.status_code == 422


async def test_a_personal_account_gets_outlook_and_onedrive_but_not_teams(
    api_client, fake_services
):
    from tests.test_integrations import _state_of

    def token(request: httpx.Request) -> dict:
        form = parse_qs(request.content.decode())
        assert form["client_id"] == ["sys-app"] and form["client_secret"] == ["sys-secret"]
        return {
            "access_token": "a",
            "refresh_token": "r",
            "expires_in": 3600,
            "scope": "https://graph.microsoft.com/Mail.ReadWrite User.Read offline_access",
            "id_token": _id_token(PERSONAL_TENANT),
        }

    fake_services.on("POST", f"{LOGIN}/organizations/oauth2/v2.0/token", token)
    fake_services.on("GET", f"{GRAPH}/me", {"id": "me-1", "displayName": "Dana"})
    started = (await api_client.post("/v1/me/integrations/microsoft365/connect")).json()
    back = await api_client.get(
        "/v1/integrations/microsoft365/callback",
        params={"code": "c", "state": _state_of(started["authorize_url"])},
    )
    assert back.status_code == 200, back.text
    confirmed = await api_client.post(
        "/v1/me/integrations/confirm", json={"confirm_token": back.json()["confirm_token"]}
    )
    connection = confirmed.json()
    assert connection["config"]["kind"] == "personal"
    assert "Mail.ReadWrite" in connection["scopes"]
    tools = {t["id"]: t for t in (await api_client.get("/v1/me/collab")).json()["tools"]}
    assert tools["outlook"]["connected"] and tools["onedrive"]["connected"]
    assert tools["teams"]["connected"] is False


async def test_a_refresh_goes_back_to_the_tenant_and_app_it_was_made_with(
    api_client, sqlite_session_factory, fake_services
):
    await api_client.put(
        "/v1/org/collab-settings",
        json={"microsoft_client_id": "org-app", "microsoft_client_secret": "org-secret"},
    )
    connection = await _store(sqlite_session_factory, tenant="t-1", org_app=True)

    def token(request: httpx.Request) -> dict:
        form = parse_qs(request.content.decode())
        assert form["client_id"] == ["org-app"] and form["grant_type"] == ["refresh_token"]
        return {"access_token": "new", "refresh_token": "r2", "expires_in": 3600}

    fake_services.on("POST", f"{LOGIN}/t-1/oauth2/v2.0/token", token)
    async with sqlite_session_factory() as session:
        stored = await session.get(type(connection), connection.id)
        stored.expires_at = datetime.now(timezone.utc)
        assert await service.fresh_access_token(session, stored) == "new"


# --- Outlook ------------------------------------------------------------------------------


async def test_outlook_inbox_message_and_send(api_client, sqlite_session_factory, fake_services):
    await _store(sqlite_session_factory)
    fake_services.on(
        "GET",
        f"{GRAPH}/me/mailFolders/inbox/messages",
        {
            "value": [
                {
                    "id": "m1",
                    "subject": "Contract",
                    "from": {"emailAddress": {"name": "Lee", "address": "lee@x.example"}},
                    "receivedDateTime": "2026-12-21T07:00:00Z",
                    "isRead": False,
                    "bodyPreview": "Please sign",
                }
            ],
            "@odata.nextLink": f"{GRAPH}/me/mailFolders/inbox/messages?$skip=25",
        },
    )
    fake_services.on(
        "GET",
        f"{GRAPH}/me/messages/m1",
        {
            "subject": "Contract",
            "from": {"emailAddress": {"name": "Lee"}},
            "toRecipients": [{"emailAddress": {"address": "dana@acme.example"}}],
            "body": {"contentType": "html", "content": "<p>Please <b>sign</b></p>"},
            "webLink": "https://outlook.office.com/x",
        },
    )
    fake_services.on("POST", f"{GRAPH}/me/sendMail", httpx.Response(202))
    fake_services.on("POST", f"{GRAPH}/me/messages/m1/reply", httpx.Response(202))

    listing = (
        await api_client.get("/v1/me/collab/outlook/items", params={"collection": "inbox"})
    ).json()
    item = listing["items"][0]
    assert (item["title"], item["author"], item["unread"]) == ("Contract", "Lee", True)
    assert listing["next_cursor"].startswith(GRAPH)

    message = (
        await api_client.get("/v1/me/collab/outlook/item", params={"kind": "message", "id": "m1"})
    ).json()
    assert message["body"] == "Please **sign**"
    assert {"key": "to", "value": "dana@acme.example"} in message["facts"]

    sent = await api_client.post(
        "/v1/me/collab/outlook/actions/send_mail",
        json={"values": {"to": "lee@x.example, a@b.example", "subject": "Hi", "body": "Hello"}},
    )
    assert sent.status_code == 200, sent.text
    payload = json.loads(fake_services.sent("POST", f"{GRAPH}/me/sendMail")[0].content)
    assert payload["message"]["toRecipients"] == [
        {"emailAddress": {"address": "lee@x.example"}},
        {"emailAddress": {"address": "a@b.example"}},
    ]
    assert payload["message"]["body"] == {"contentType": "Text", "content": "Hello"}

    bad = await api_client.post(
        "/v1/me/collab/outlook/actions/send_mail",
        json={"values": {"to": "not an address", "subject": "x", "body": "y"}},
    )
    assert bad.status_code == 400

    reply = await api_client.post(
        "/v1/me/collab/outlook/actions/reply", json={"target": "m1", "values": {"text": "Signed"}}
    )
    assert reply.status_code == 200
    assert json.loads(fake_services.sent("POST", f"{GRAPH}/me/messages/m1/reply")[0].content) == {
        "comment": "Signed"
    }


async def test_outlook_new_event_is_sent_in_utc(api_client, sqlite_session_factory, fake_services):
    await _store(sqlite_session_factory)
    fake_services.on("POST", f"{GRAPH}/me/events", {"id": "e1"})
    resp = await api_client.post(
        "/v1/me/collab/outlook/actions/new_event",
        json={
            "values": {
                "subject": "Review",
                "start": "2026-12-22T08:00:00.000Z",
                "end": "2026-12-22T09:00:00+02:00",
            }
        },
    )
    assert resp.status_code == 200, resp.text
    event = json.loads(fake_services.sent("POST", f"{GRAPH}/me/events")[0].content)
    assert event["start"] == {"dateTime": "2026-12-22T08:00:00", "timeZone": "UTC"}
    assert event["end"] == {"dateTime": "2026-12-22T07:00:00", "timeZone": "UTC"}


# --- OneDrive and Teams ----------------------------------------------------------------


async def test_onedrive_new_text_file(api_client, sqlite_session_factory, fake_services):
    await _store(sqlite_session_factory)
    fake_services.on(
        "PUT",
        f"{GRAPH}/me/drive/root:/notes.txt:/content",
        {"id": "f1", "webUrl": "https://onedrive.example/f1"},
    )
    resp = await api_client.post(
        "/v1/me/collab/onedrive/actions/new_text_file",
        json={"values": {"name": "notes", "text": "hello"}},
    )
    assert resp.status_code == 200, resp.text
    put = fake_services.sent("PUT", f"{GRAPH}/me/drive/root:/notes.txt:/content")[0]
    assert put.content == b"hello"
    assert put.url.params["@microsoft.graph.conflictBehavior"] == "rename"
    bad = await api_client.post(
        "/v1/me/collab/onedrive/actions/new_text_file",
        json={"values": {"name": "../x", "text": "h"}},
    )
    assert bad.status_code == 400


async def test_teams_for_a_work_account(api_client, sqlite_session_factory, fake_services):
    await _store(sqlite_session_factory)
    fake_services.on(
        "GET",
        f"{GRAPH}/me/chats/c1",
        {"topic": "Release", "webUrl": "https://teams.example/c1"},
    )
    fake_services.on(
        "GET",
        f"{GRAPH}/me/chats/c1/messages",
        {
            "value": [
                {
                    "id": "2",
                    "messageType": "message",
                    "from": {"user": {"displayName": "Lee"}},
                    "body": {"contentType": "html", "content": "<p>second</p>"},
                },
                {
                    "id": "1",
                    "messageType": "message",
                    "from": {"user": {"displayName": "Dana"}},
                    "body": {"contentType": "text", "content": "first"},
                },
            ]
        },
    )
    fake_services.on("POST", f"{GRAPH}/me/chats/c1/messages", {"id": "3"})
    chat = (
        await api_client.get("/v1/me/collab/teams/item", params={"kind": "chat", "id": "c1"})
    ).json()
    assert [c["body"] for c in chat["comments"]] == ["first", "second"]
    posted = await api_client.post(
        "/v1/me/collab/teams/actions/post", json={"target": "c1", "values": {"text": "hi"}}
    )
    assert posted.status_code == 200, posted.text


async def test_teams_is_not_there_for_a_personal_account(api_client, sqlite_session_factory):
    await _store(sqlite_session_factory, kind="personal")
    resp = await api_client.get("/v1/me/collab/teams/items", params={"collection": "chats"})
    assert resp.status_code == 404


# --- setting the app up ------------------------------------------------------------------


def test_the_setup_script_looks_permissions_up_by_name():
    script = setup_script(
        ["https://sf.example/v1/integrations/microsoft365/callback"], org_only=False
    )
    assert "--sign-in-audience AzureADandPersonalMicrosoftAccount" in script
    assert "oauth2PermissionScopes[?value=='$P'].id" in script
    assert "Mail.Send" in script and "ChatMessage.Send" in script
    assert "admin-consent" not in script
    assert "admin-consent" in setup_script(["https://x"], org_only=True)


async def test_admin_sees_the_microsoft_setup(api_client, make_token):
    api_client.headers["Authorization"] = (
        f"Bearer {make_token(roles=('admin', 'system_admin'), user_id='u-root')}"
    )
    apps = {a["provider"]: a for a in (await api_client.get("/v1/admin/integrations")).json()}
    microsoft = apps["microsoft365"]
    assert microsoft["redirect_uri"].endswith("/v1/integrations/microsoft365/callback")
    assert microsoft["extra_redirect_uris"][0].endswith("/app/collab")
    assert "az ad app create" in microsoft["setup_script"]
    assert "Mail.Send" in microsoft["scopes"]
