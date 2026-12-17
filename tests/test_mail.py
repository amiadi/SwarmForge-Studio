"""The email tools and the mailbox they use: `/v1/mail-account`
(app/api/routers/mail.py, app/api/mail_accounts.py), the tools themselves
(app/tools/mail.py) against fake SMTP and IMAP servers, and how a run
gets them (app/integrations/runtime.py).
"""

import asyncio
import imaplib

import pytest
from sqlalchemy import select
from temporalio.exceptions import ApplicationError

from app.api import mail_accounts
from app.api.models import MailAccount
from app.integrations.runtime import resolve_agent_tools
from app.security.models import AuditEvent
from app.tools import mail
from app.tools import registry as tool_registry
from app.tools.mail import MailError, MailSettings, build_email_tools

IMAP_ERROR = imaplib.IMAP4.error  # before the fixture swaps IMAP4 out
PASSWORD = "app-password-0123456789"
ACCOUNT = {
    "from_address": "bot@example.com",
    "display_name": "Swarm bot",
    "password": PASSWORD,
    "smtp_host": "smtp.example.com",
    "allowed_recipients": ["Dana@Example.com", "@corp.example", "dana@example.com"],
    "imap_host": "imap.example.com",
    "read_enabled": True,
}


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _audit(factory, action: str) -> list[AuditEvent]:
    async with factory() as session:
        rows = await session.scalars(select(AuditEvent).where(AuditEvent.action == action))
        return list(rows.all())


# --- fake servers -----------------------------------------------------------------


class FakeSMTP:
    instances: list["FakeSMTP"] = []
    fail_login = False

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.calls: list[str] = []
        self.sent: list[tuple] = []
        FakeSMTP.instances.append(self)

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(f"login {user}")
        if FakeSMTP.fail_login:
            raise mail.smtplib.SMTPAuthenticationError(535, b"bad credentials")

    def send_message(self, message, from_addr=None, to_addrs=None):
        self.sent.append((message, from_addr, list(to_addrs)))
        return {}

    def quit(self):
        self.calls.append("quit")

    def close(self):
        self.calls.append("close")


MESSAGE = (
    b"From: Noa <noa@corp.example>\r\nTo: bot@example.com\r\nSubject: =?utf-8?b?16nXnNeV150=?=\r\n"
    b"Date: Thu, 17 Dec 2026 08:00:00 +0000\r\nMIME-Version: 1.0\r\n"
    b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
    b"--b\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
    b"<p>Hello <b>there</b></p><script>x()</script>\r\n"
    b"--b\r\nContent-Type: application/pdf\r\n"
    b"Content-Disposition: attachment; filename=report.pdf\r\n\r\nJVBER\r\n"
    b"--b--\r\n"
)


class FakeIMAP:
    instances: list["FakeIMAP"] = []

    def __init__(self, host, port, timeout=None, ssl_context=None):
        self.host, self.port = host, port
        self.selected: list[tuple] = []
        self.commands: list[tuple] = []
        FakeIMAP.instances.append(self)

    def login(self, user, password):
        self.commands.append(("LOGIN", user))
        return "OK", [b""]

    def starttls(self, ssl_context=None):
        self.commands.append(("STARTTLS",))

    def select(self, mailbox, readonly=False):
        self.selected.append((mailbox, readonly))
        return ("OK", [b"3"]) if mailbox == '"INBOX"' else ("NO", [b"no such folder"])

    def uid(self, command, *args):
        self.commands.append((command, *args))
        if command == "SEARCH":
            return "OK", [b"1 2 3"]
        if command == "FETCH" and args[1] == "(BODY.PEEK[])":
            return (
                ("OK", [(b"3 (UID 3 BODY[] {1}", MESSAGE), b")"])
                if args[0] == "3"
                else ("OK", [None])
            )
        if command == "FETCH":
            header = f"From: someone{args[0]}@corp.example\r\nSubject: note {args[0]}\r\n\r\n"
            return "OK", [(b"x", header.encode()), b")"]
        raise AssertionError(f"unexpected IMAP command {command}")

    def logout(self):
        self.commands.append(("LOGOUT",))

    def shutdown(self):
        pass


@pytest.fixture(autouse=True)
def fake_mail_servers(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.fail_login = False
    FakeIMAP.instances = []
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(mail.imaplib, "IMAP4", FakeIMAP)
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", FakeIMAP)


def _settings(**overrides) -> MailSettings:
    values = {
        "org_id": "org-test",
        "account_id": "acc-1",
        "from_address": "bot@example.com",
        "username": "bot@example.com",
        "password": PASSWORD,
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "smtp_security": "starttls",
        "send_enabled": True,
        "allowed_recipients": ("dana@example.com", "@corp.example"),
        "imap_host": "imap.example.com",
        "read_enabled": True,
    }
    values.update(overrides)
    return MailSettings(**values)


def _tools(settings: MailSettings | None = None):
    events: list[tuple[str, dict]] = []
    tools = build_email_tools(settings or _settings(), lambda o, d: events.append((o, d)))
    return {t.name: t for t in tools}, events


# --- the account API ------------------------------------------------------------------


async def test_save_returns_no_password_and_stores_it_encrypted(api_client, sqlite_session_factory):
    assert (await api_client.get("/v1/mail-account")).status_code == 404
    resp = await api_client.put("/v1/mail-account", json=ACCOUNT)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert PASSWORD not in resp.text
    assert body["has_password"] is True
    assert body["secret_hint"] == "…89"
    assert body["from_address"] == "bot@example.com"
    assert body["username"] == "bot@example.com"
    assert body["allowed_recipients"] == ["dana@example.com", "@corp.example"]
    assert body["org_id"] == "org-test"

    got = await api_client.get("/v1/mail-account")
    assert got.status_code == 200 and PASSWORD not in got.text

    async with sqlite_session_factory() as session:
        saved = await session.get(MailAccount, body["id"])
        assert saved.encrypted_secret and PASSWORD not in saved.encrypted_secret
        assert mail_accounts.decrypt_password(saved) == PASSWORD
    audit = await _audit(sqlite_session_factory, "mail_account.update")
    assert len(audit) == 1
    assert audit[0].details["allowed_recipients"] == 2
    assert PASSWORD not in str(audit[0].details)


async def test_saving_again_without_a_password_keeps_it(api_client, sqlite_session_factory):
    first = (await api_client.put("/v1/mail-account", json=ACCOUNT)).json()
    changed = {k: v for k, v in ACCOUNT.items() if k != "password"} | {"smtp_port": 465}
    resp = await api_client.put("/v1/mail-account", json=changed)
    assert resp.status_code == 200
    assert resp.json()["id"] == first["id"]
    assert resp.json()["smtp_port"] == 465
    async with sqlite_session_factory() as session:
        saved = await session.get(MailAccount, first["id"])
        assert mail_accounts.decrypt_password(saved) == PASSWORD


async def test_a_new_account_needs_a_password_and_valid_values(api_client):
    no_password = {k: v for k, v in ACCOUNT.items() if k != "password"}
    assert (await api_client.put("/v1/mail-account", json=no_password)).status_code == 422
    for bad in (
        {"allowed_recipients": ["not an address"]},
        {"from_address": "nobody"},
        {"smtp_host": "smtp.example.com/evil"},
        {"read_enabled": True, "imap_host": None},
        {"smtp_security": "ssl3"},
    ):
        resp = await api_client.put("/v1/mail-account", json=ACCOUNT | bad)
        assert resp.status_code == 422, bad


async def test_only_admins_change_it_and_every_member_can_read_it(api_client, make_token):
    await api_client.put("/v1/mail-account", json=ACCOUNT)
    for role in ("viewer", "editor"):
        headers = _auth(make_token(roles=(role,)))
        got = await api_client.get("/v1/mail-account", headers=headers)
        assert got.status_code == 200 and PASSWORD not in got.text
        for method, path in [
            ("PUT", "/v1/mail-account"),
            ("DELETE", "/v1/mail-account"),
            ("POST", "/v1/mail-account/check"),
        ]:
            resp = await api_client.request(method, path, headers=headers, json=ACCOUNT)
            assert resp.status_code == 403, (role, method)


async def test_scopes_are_kept_apart(api_client, make_token):
    await api_client.put("/v1/mail-account", json=ACCOUNT)
    other = _auth(make_token(org_id="org-other"))
    assert (await api_client.get("/v1/mail-account", headers=other)).status_code == 404
    assert (await api_client.delete("/v1/mail-account", headers=other)).status_code == 404
    assert (await api_client.post("/v1/mail-account/check", headers=other)).status_code == 404

    personal = _auth(make_token(org_id=None, roles=(), user_id="solo-user"))
    mine = await api_client.put("/v1/mail-account", json=ACCOUNT, headers=personal)
    assert mine.json()["org_id"] == "personal:solo-user"
    assert (await api_client.get("/v1/mail-account")).json()["org_id"] == "org-test"


async def test_delete_is_audited(api_client, sqlite_session_factory):
    await api_client.put("/v1/mail-account", json=ACCOUNT)
    assert (await api_client.delete("/v1/mail-account")).status_code == 204
    assert (await api_client.get("/v1/mail-account")).status_code == 404
    deleted = await _audit(sqlite_session_factory, "mail_account.delete")
    assert len(deleted) == 1 and deleted[0].details["from_address"] == "bot@example.com"


async def test_saving_without_a_secrets_key_is_a_clear_503(api_client, monkeypatch):
    from app.api import secrets
    from app.api.config import Settings

    monkeypatch.setattr(secrets, "get_settings", lambda: Settings())
    secrets.reload_keys()
    resp = await api_client.put("/v1/mail-account", json=ACCOUNT)
    assert resp.status_code == 503
    assert "SWARMFORGE_SECRETS_KEYS" in resp.json()["detail"]


async def test_check_signs_in_without_sending_and_reports_each_side(api_client):
    await api_client.put("/v1/mail-account", json=ACCOUNT)
    resp = await api_client.post("/v1/mail-account/check")
    assert resp.json() == {"smtp": {"ok": True, "error": None}, "imap": {"ok": True, "error": None}}
    smtp = FakeSMTP.instances[-1]
    assert smtp.calls == ["ehlo", "starttls", "ehlo", "login bot@example.com", "quit"]
    assert smtp.sent == []
    assert FakeIMAP.instances[-1].selected == [('"INBOX"', True)]

    FakeSMTP.fail_login = True
    failed = (await api_client.post("/v1/mail-account/check")).json()
    assert failed["smtp"] == {"ok": False, "error": "the server refused the user name or password"}


async def test_check_reports_an_unreachable_server(api_client, monkeypatch):
    def refuse(*args, **kwargs):
        raise ConnectionRefusedError(111, "Connection refused")

    monkeypatch.setattr(mail.smtplib, "SMTP", refuse)
    await api_client.put(
        "/v1/mail-account", json={**ACCOUNT, "read_enabled": False, "imap_host": None}
    )
    resp = (await api_client.post("/v1/mail-account/check")).json()
    assert resp["smtp"]["ok"] is False and "refused" in resp["smtp"]["error"]
    assert resp["imap"] is None


async def test_secrets_cli_covers_the_mail_password(api_client, sqlite_session_factory):
    from app.api import db
    from app.security import secrets_cli

    await api_client.put("/v1/mail-account", json=ACCOUNT)
    reports = await secrets_cli.scan(db.get_session_factory())
    report = next(r for r in reports if r.table == "mail_accounts")
    assert (report.current, report.old_key, report.unreadable) == (1, 0, 0)


# --- sending --------------------------------------------------------------------------


def test_send_to_allowed_recipients():
    tools, events = _tools()
    result = tools["email_send"].handler(
        {
            "to": ["Dana@example.com"],
            "cc": ["Noa <noa@corp.example>"],
            "subject": "Weekly\r\nBcc: evil@x.com",
            "body": "Hi Dana",
        }
    )
    assert result.startswith("Sent to dana@example.com, noa@corp.example")
    message, from_addr, to_addrs = FakeSMTP.instances[-1].sent[0]
    assert from_addr == "bot@example.com"
    assert to_addrs == ["dana@example.com", "noa@corp.example"]
    assert message["Subject"] == "Weekly Bcc: evil@x.com"  # one line, no extra header
    assert message["Bcc"] is None
    assert message.get_content().strip() == "Hi Dana"
    [(outcome, details)] = events
    assert outcome == "success"
    assert details["to"] == ["dana@example.com"] and details["body_chars"] == 7
    assert "Hi Dana" not in str(details)


def test_one_recipient_off_the_list_sends_nothing():
    tools, events = _tools()
    with pytest.raises(MailError) as exc_info:
        tools["email_send"].handler(
            {"to": ["dana@example.com", "eve@evil.example"], "subject": "s", "body": "b"}
        )
    assert "nothing was sent" in str(exc_info.value)
    assert "eve@evil.example" in str(exc_info.value)
    assert FakeSMTP.instances == []  # never even connected
    [(outcome, details)] = events
    assert outcome == "denied" and details["refused"] == ["eve@evil.example"]


@pytest.mark.parametrize(
    ("settings", "arguments", "reason"),
    [
        ({"send_enabled": False}, {}, "turned off"),
        ({"allowed_recipients": ()}, {}, "no allowed recipients"),
        ({}, {"to": []}, "at least one recipient"),
        ({}, {"to": [f"a{i}@corp.example" for i in range(21)]}, "at most 20"),
        ({}, {"body": "x" * 100_001}, "longer than"),
        ({}, {"to": ["a@corp.example, b@corp.example"]}, "one address"),
        ({}, {"to": ["a@corp.example\r\nBcc: e@evil.example"]}, "one address"),
    ],
)
def test_send_refusals_are_audited_as_denied(settings, arguments, reason):
    tools, events = _tools(_settings(**settings))
    with pytest.raises(MailError, match=reason):
        tools["email_send"].handler(
            {"to": ["dana@example.com"], "subject": "s", "body": "b"} | arguments
        )
    assert FakeSMTP.instances == []
    assert [outcome for outcome, _ in events] == ["denied"]


def test_a_server_failure_is_audited_and_reported_without_the_password():
    FakeSMTP.fail_login = True
    tools, events = _tools()
    with pytest.raises(MailError) as exc_info:
        tools["email_send"].handler({"to": ["dana@example.com"], "subject": "s", "body": "b"})
    assert "refused the user name or password" in str(exc_info.value)
    assert PASSWORD not in str(exc_info.value)
    assert [outcome for outcome, _ in events] == ["failure"]


def test_tools_carry_their_permissions():
    tools, _ = _tools()
    assert tools["email_send"].permissions == {"network", "credentials", "external_write"}
    assert tools["email_list"].permissions == {"network", "credentials"}
    assert tools["email_read"].permissions == {"network", "credentials"}


# --- reading --------------------------------------------------------------------------


def test_list_opens_the_folder_read_only_and_peeks():
    tools, _ = _tools()
    result = tools["email_list"].handler({"limit": 2, "unseen_only": True, "since_days": 3})
    imap = FakeIMAP.instances[-1]
    assert imap.selected == [('"INBOX"', True)]
    search = next(c for c in imap.commands if c[0] == "SEARCH")
    assert search[1] == "UNSEEN" and search[2] == "SINCE"
    fetches = [c for c in imap.commands if c[0] == "FETCH"]
    assert [c[1] for c in fetches] == ["3", "2"]  # newest first, limited
    assert all("BODY.PEEK[" in c[2] for c in fetches)
    assert "id 3" in result and "note 3" in result and "id 1 " not in result
    assert not any(c[0] in ("STORE", "COPY", "MOVE", "EXPUNGE") for c in imap.commands)


def test_read_returns_text_and_names_attachments_without_marking_it_read():
    tools, _ = _tools()
    result = tools["email_read"].handler({"uid": "3"})
    imap = FakeIMAP.instances[-1]
    assert imap.selected == [('"INBOX"', True)]
    assert ("FETCH", "3", "(BODY.PEEK[])") in imap.commands
    assert "Subject: שלום" in result
    assert "Hello there" in result and "x()" not in result
    assert "Attachments (not opened): report.pdf" in result
    assert "JVBER" not in result


def test_read_refusals():
    tools, _ = _tools()
    with pytest.raises(MailError, match="a number"):
        tools["email_read"].handler({"uid": "1:*"})
    with pytest.raises(MailError, match="no message"):
        tools["email_read"].handler({"uid": "9"})
    with pytest.raises(MailError, match="no folder"):
        tools["email_list"].handler({"folder": "Archive"})
    off, _ = _tools(_settings(read_enabled=False))
    with pytest.raises(MailError, match="turned off"):
        off["email_list"].handler({})
    assert len(FakeIMAP.instances) == 2  # the bad id and the turned-off one never connected


def test_imap_errors_are_reported_plainly(monkeypatch):
    def broken(*args, **kwargs):
        raise IMAP_ERROR("AUTHENTICATIONFAILED Invalid credentials")

    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", broken)
    tools, _ = _tools()
    with pytest.raises(MailError, match="refused the user name or password"):
        tools["email_list"].handler({})


# --- runs -----------------------------------------------------------------------------


@pytest.fixture
def clean_tool_registry(monkeypatch):
    monkeypatch.setattr(tool_registry, "_registry", {})


async def test_a_run_gets_the_scopes_mailbox_and_audits_each_send(
    api_client, sqlite_session_factory, clean_tool_registry
):
    await api_client.put("/v1/mail-account", json=ACCOUNT)
    tools = await resolve_agent_tools(
        ["email_send", "email_read"],
        owner_user_id="user-test",
        org_id="org-test",
        run_id="run-1",
        agent="writer",
    )
    assert [t.name for t in tools] == ["email_send", "email_read"]
    send = tools[0]
    # The activity runs the tool in a worker thread, as here.
    result = await asyncio.to_thread(
        send.handler, {"to": ["dana@example.com"], "subject": "Hi", "body": "Body text"}
    )
    assert result.startswith("Sent to dana@example.com")
    with pytest.raises(MailError):
        await asyncio.to_thread(
            send.handler, {"to": ["eve@evil.example"], "subject": "Hi", "body": "Body text"}
        )
    events = await _audit(sqlite_session_factory, "email.send")
    assert [e.outcome for e in events] == ["success", "denied"]
    assert all(e.actor_type == "system" and e.actor_id == "run:run-1" for e in events)
    assert events[0].resource_type == "mail_account"
    assert events[0].details["agent"] == "writer" and events[0].details["run_id"] == "run-1"
    assert "Body text" not in str(events[0].details)


async def test_a_run_without_a_mailbox_fails_without_retrying(
    sqlite_session_factory, clean_tool_registry
):
    with pytest.raises(ApplicationError) as exc_info:
        await resolve_agent_tools(["email_send"], owner_user_id="u", org_id="org-test", run_id="r")
    assert exc_info.value.non_retryable
    assert "no mail account" in str(exc_info.value)
    with pytest.raises(ApplicationError):
        await resolve_agent_tools(["email_list"], owner_user_id=None, org_id=None)


async def test_another_scopes_mailbox_is_never_used(
    api_client, sqlite_session_factory, clean_tool_registry
):
    await api_client.put("/v1/mail-account", json=ACCOUNT)
    with pytest.raises(ApplicationError):
        await resolve_agent_tools(["email_send"], owner_user_id="u", org_id="org-other")


async def test_a_registered_tool_of_the_same_name_wins(sqlite_session_factory, clean_tool_registry):
    from app.tools import ToolSpec, register_tool

    own = ToolSpec(name="email_send", description="", parameters={}, handler=lambda a: "own")
    register_tool(own)
    assert await resolve_agent_tools(["email_send"], owner_user_id=None) == (own,)


async def test_the_tools_list_offers_the_email_tools(api_client):
    listed = {t["name"]: t for t in (await api_client.get("/v1/tools")).json()}
    assert listed["email_send"]["kind"] == "email"
    assert set(listed["email_send"]["permissions"]) == {"network", "credentials", "external_write"}
    assert listed["email_read"]["parameters"]["required"] == ["uid"]
    assert listed["email_list"]["allowed"] is True
