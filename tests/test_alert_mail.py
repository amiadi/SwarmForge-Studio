"""Alert email that SwarmForge sends itself (app/api/alert_mail.py, and
the monitoring page's endpoints in app/api/routers/admin_system.py)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.api import alert_mail
from app.api.models import AlertMail
from app.api.routers import admin as admin_router
from app.api.routers import admin_system
from app.security.models import AuditEvent
from app.tools import mail as mail_tools

SMTP = mail_tools.MailSettings(
    org_id="system",
    account_id="alert-mail",
    from_address="alerts@example.com",
    username="alerts@example.com",
    password="app password",
    smtp_host="smtp.example.com",
    smtp_port=465,
    smtp_security="tls",
    send_enabled=True,
    display_name="SwarmForge Studio",
)

ALERT = {
    "status": "firing",
    "title": "[FIRING:1] Runs: more than 25% fail",
    "message": "Runs are failing: 40% in the last 15 minutes.",
    "externalURL": "https://grafana.sf.internal/",
    "alerts": [{"status": "firing", "labels": {"alertname": "Runs: more than 25% fail"}}],
}


@pytest.fixture
def sent(monkeypatch):
    out: list = []
    monkeypatch.setattr(alert_mail, "deliver", lambda relay, message: out.append((relay, message)))
    return out


async def _ready(factory, recipients=("ops@example.com", "me@example.com")) -> str:
    async with factory() as session:
        await alert_mail.save_smtp(session, SMTP, "u-root")
        token = await alert_mail.token(session)
        await alert_mail.set_recipients(session, list(recipients), "cp9", "u-root")
    alert_mail.forget()
    return token


@pytest.mark.asyncio
async def test_secrets_are_kept_encrypted(sqlite_session_factory):
    token = await _ready(sqlite_session_factory)
    async with sqlite_session_factory() as session:
        found = await session.get(AlertMail, 1)
        assert found is not None
        assert "app password" not in (found.encrypted_smtp or "")
        assert token not in (found.encrypted_token or "")
        relay = await alert_mail.read(session)
    assert relay.smtp == SMTP and relay.token == token
    assert relay.recipients == ("ops@example.com", "me@example.com")


@pytest.mark.asyncio
async def test_grafana_alert_is_emailed_to_the_saved_recipients(
    api_client, sqlite_session_factory, sent
):
    token = await _ready(sqlite_session_factory)
    resp = await api_client.post(
        "/v1/alerts/grafana",
        json={**ALERT, "receivers": ["evil@example.com"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 202
    ((relay, message),) = sent
    assert message["To"] == "ops@example.com, me@example.com"  # never from the alert
    assert message["Subject"] == "SwarmForge: [FIRING:1] Runs: more than 25% fail"
    body = message.get_content()
    assert "40% in the last 15 minutes" in body
    assert "Grafana: https://grafana.sf.internal/" in body.splitlines()
    async with sqlite_session_factory() as session:
        found = await session.get(AlertMail, 1)
        assert found is not None and found.last_sent_at is not None


@pytest.mark.asyncio
async def test_only_this_installations_grafana_may_send(api_client, sqlite_session_factory, sent):
    await _ready(sqlite_session_factory)
    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic x"}):
        resp = await api_client.post("/v1/alerts/grafana", json=ALERT, headers=headers)
        assert resp.status_code == 401
    assert sent == []


@pytest.mark.asyncio
async def test_without_recipients_nothing_is_sent(api_client, sqlite_session_factory, sent):
    token = await _ready(sqlite_session_factory, recipients=())
    resp = await api_client.post(
        "/v1/alerts/grafana", json=ALERT, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 503 and sent == []


@pytest.mark.asyncio
async def test_a_failed_send_is_reported_to_grafana_and_kept(
    api_client, sqlite_session_factory, monkeypatch
):
    token = await _ready(sqlite_session_factory)

    def refuse(relay, message):
        raise OSError("connection refused")

    monkeypatch.setattr(alert_mail, "deliver", refuse)
    resp = await api_client.post(
        "/v1/alerts/grafana", json=ALERT, headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 502
    async with sqlite_session_factory() as session:
        found = await session.get(AlertMail, 1)
        assert found is not None and found.last_error


def test_a_message_without_text_lists_the_alerts():
    relay = alert_mail.Relay(SMTP, "t", ("ops@example.com",), None)
    message = alert_mail.compose(
        {
            "status": "resolved",
            "alerts": [
                {
                    "status": "resolved",
                    "labels": {"alertname": "Temporal server is down"},
                    "annotations": {"summary": "back up"},
                }
            ],
        },
        relay,
    )
    assert message["Subject"] == "SwarmForge: [RESOLVED] Temporal server is down"
    assert "- [resolved] Temporal server is down: back up" in message.get_content()


# -- the monitoring page -----------------------------------------------------------


class FakeZitadelMail:
    async def set_mail(self, mail):
        return await self.mail()

    async def mail(self):
        return {
            "id": "1",
            "active": True,
            "host": "smtp.example.com:465",
            "user": "alerts@example.com",
            "sender_address": "alerts@example.com",
            "sender_name": "SwarmForge Studio",
            "reply_to": "",
            "tls": True,
        }


@pytest.fixture
def as_root(api_client, make_token, monkeypatch):
    api_client.headers["Authorization"] = (
        f"Bearer {make_token(roles=('admin', 'system_admin'), user_id='u-root')}"
    )
    monkeypatch.setattr(admin_router, "zitadel_admin", lambda: FakeZitadelMail())
    return api_client


@pytest.mark.asyncio
async def test_the_password_once_lets_swarmforge_email_alerts(
    as_root, sqlite_session_factory, monkeypatch
):
    tried: list = []

    def try_mail(settings, send_to):
        tried.append((settings, send_to))
        return bool(send_to), None

    monkeypatch.setattr(admin_system, "_try_mail", try_mail)
    resp = await as_root.put(
        "/v1/admin/monitoring/mail",
        json={"password": "abcd efgh", "send_to": "me@example.com"},
    )
    assert resp.status_code == 200
    assert resp.json()["ready"] is True
    assert resp.json()["host"] == "smtp.example.com:465"
    ((settings, to),) = tried
    assert (settings.smtp_security, to) == ("tls", "me@example.com")
    async with sqlite_session_factory() as session:
        relay = await alert_mail.read(session)
        events = (
            await session.scalars(
                select(AuditEvent).where(AuditEvent.action == "admin.monitoring.mail_update")
            )
        ).all()
    assert relay.smtp is not None and relay.smtp.password == "abcd efgh"
    assert "abcd" not in str(events[0].details)


@pytest.mark.asyncio
async def test_a_wrong_password_is_not_kept(as_root, sqlite_session_factory, monkeypatch):
    monkeypatch.setattr(admin_system, "_try_mail", lambda s, t: (False, "the server said: 535"))
    resp = await as_root.put("/v1/admin/monitoring/mail", json={"password": "nope"})
    assert resp.status_code == 422
    assert "535" in resp.json()["detail"]
    async with sqlite_session_factory() as session:
        assert (await alert_mail.read(session)).smtp is None


@pytest.mark.asyncio
async def test_only_system_admins_set_alert_mail(api_client, sqlite_session_factory):
    resp = await api_client.put("/v1/admin/monitoring/mail", json={"password": "x"})
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_recipients_go_through_swarmforge_once_it_has_the_mail_server(
    as_root, sqlite_session_factory, monkeypatch
):
    calls: list = []

    class Grafana:
        async def set_recipients(self, emails, slack, webhook, **kw):
            calls.append(kw["relay"])
            via = kw["relay"] is not None and bool(emails)
            return {
                "emails": [],
                "slack_webhook_set": False,
                "webhook_set": False,
                "in_use": True,
                "default_receiver": "SwarmForge alert recipients",
                "email_enabled": True,
                "last_delivery": None,
                "via_swarmforge": via,
                "backup": via,
                "relay_uid": "cp4" if via else None,
            }

    monkeypatch.setattr(admin_router, "grafana_admin", lambda: Grafana())
    async with sqlite_session_factory() as session:
        await alert_mail.save_smtp(session, SMTP, "u-root")
    resp = await as_root.put(
        "/v1/admin/monitoring/recipients", json={"emails": ["ops@example.com"]}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["emails"] == ["ops@example.com"] and body["via_swarmforge"] is True
    assert body["alert_mail"]["ready"] is True
    relay = calls[0]
    assert relay.url == "http://api:8000/v1/alerts/grafana" and relay.token
    async with sqlite_session_factory() as session:
        kept = await alert_mail.read(session)
    assert kept.recipients == ("ops@example.com",) and kept.integration_uid == "cp4"
    assert kept.token == relay.token


@pytest.mark.asyncio
async def test_saving_system_mail_keeps_a_copy_for_alert_email(as_root, sqlite_session_factory):
    resp = await as_root.put(
        "/v1/admin/mail", json={"gmail": "alerts@gmail.com", "password": "abcd efgh ijkl mnop"}
    )
    assert resp.status_code == 200
    async with sqlite_session_factory() as session:
        relay = await alert_mail.read(session)
    assert relay.smtp is not None
    assert (relay.smtp.smtp_host, relay.smtp.smtp_port) == ("smtp.gmail.com", 465)
    assert relay.smtp.password == "abcdefghijklmnop"  # Google's spaces aren't part of it
