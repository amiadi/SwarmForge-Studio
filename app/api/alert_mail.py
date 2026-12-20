"""Alert email that SwarmForge sends itself.

Grafana can't take a new mail server without a restart, so a system
admin sets alert email in the admin area instead: Grafana hands every
alert to this API (a webhook integration in the "SwarmForge alert
recipients" contact point, app/admin/grafana.py), and the API emails it
through the system mail server to the recipients kept here.

What's kept (table `alert_mail`, one row): the system mail server with
its password, copied when a system admin saves system mail or gives the
password once on the monitoring page, since Zitadel never gives a
password back; the token Grafana sends to prove an alert is from it;
the recipients. Secrets are encrypted like every stored secret.

**When the API is down** this path can't send, so the alert that says so
also goes out by Grafana's own mail when the installer gave Grafana one
(app/admin/grafana.py routes it). The values are held in memory too, so a
database that stops answering doesn't stop the alert about it.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets as pysecrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.models import AlertMail
from app.api.ratelimit import limit_webhook_requests
from app.api.secrets import decrypt_secret, encrypt_secret
from app.tools import mail as mail_tools

logger = logging.getLogger(__name__)

RELAY_PATH = "/v1/alerts/grafana"
# How often a process reads the row again (another replica may change it).
REFRESH_SECONDS = 60
MAX_PAYLOAD_BYTES = 256 * 1024
MAX_SUBJECT_CHARS = 200
MAX_BODY_CHARS = 20_000


@dataclass(frozen=True)
class Relay:
    smtp: mail_tools.MailSettings | None
    token: str | None
    recipients: tuple[str, ...]
    integration_uid: str | None


_cached: Relay | None = None
_cached_at: float | None = None


def forget() -> None:
    """For tests: drop what this process read."""
    global _cached, _cached_at
    _cached, _cached_at = None, None


def smtp_to_json(settings: mail_tools.MailSettings) -> str:
    return json.dumps(
        {
            "from_address": settings.from_address,
            "username": settings.username,
            "password": settings.password,
            "smtp_host": settings.smtp_host,
            "smtp_port": settings.smtp_port,
            "smtp_security": settings.smtp_security,
            "display_name": settings.display_name,
        }
    )


def smtp_from_json(text: str) -> mail_tools.MailSettings:
    data = json.loads(text)
    return mail_tools.MailSettings(
        org_id="system",
        account_id="alert-mail",
        from_address=data["from_address"],
        username=data.get("username") or "",
        password=data.get("password"),
        smtp_host=data["smtp_host"],
        smtp_port=int(data["smtp_port"]),
        smtp_security=data.get("smtp_security") or "starttls",
        send_enabled=True,
        display_name=data.get("display_name"),
    )


def _relay_of(row: AlertMail | None) -> Relay:
    if row is None:
        return Relay(None, None, (), None)
    smtp = token = None
    try:
        smtp = smtp_from_json(decrypt_secret(row.encrypted_smtp)) if row.encrypted_smtp else None
    except (ValueError, KeyError, TypeError):
        logger.error("alert mail: the stored mail server can't be read")
    try:
        token = decrypt_secret(row.encrypted_token) if row.encrypted_token else None
    except ValueError:
        logger.error("alert mail: the stored relay token can't be decrypted")
    return Relay(smtp, token, tuple(row.recipients or ()), row.integration_uid)


async def row(session: AsyncSession) -> AlertMail:
    found = await session.get(AlertMail, 1)
    if found is None:
        found = AlertMail(id=1, recipients=[], updated_at=datetime.now(timezone.utc))
        session.add(found)
    return found


async def read(session: AsyncSession) -> Relay:
    found = await session.get(AlertMail, 1)
    relay = _relay_of(found)
    _remember(relay)
    return relay


def _remember(relay: Relay) -> None:
    global _cached, _cached_at
    _cached, _cached_at = relay, time.monotonic()


async def cached() -> Relay:
    """What this process last read, read again when stale. If the database
    doesn't answer, the last values read are kept."""
    now = time.monotonic()
    if _cached is not None and _cached_at is not None and now - _cached_at < REFRESH_SECONDS:
        return _cached
    from app.api.db import get_session_factory

    try:
        async with get_session_factory()() as session:
            return await read(session)
    except Exception:  # noqa: BLE001 - keep serving with what we had
        logger.warning("alert mail: couldn't read the settings; using the last ones read")
        if _cached is not None:
            return _cached
        raise


async def save_smtp(
    session: AsyncSession, settings: mail_tools.MailSettings, user_id: str | None
) -> None:
    found = await row(session)
    found.encrypted_smtp = encrypt_secret(smtp_to_json(settings))
    found.updated_by = user_id
    found.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await read(session)


async def forget_smtp(session: AsyncSession, user_id: str | None) -> None:
    found = await row(session)
    found.encrypted_smtp = None
    found.updated_by = user_id
    found.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await read(session)


async def token(session: AsyncSession) -> str:
    """The token Grafana sends with each alert; made the first time."""
    found = await row(session)
    current = _relay_of(found).token
    if current:
        return current
    value = pysecrets.token_urlsafe(32)
    found.encrypted_token = encrypt_secret(value)
    found.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await read(session)
    return value


async def set_recipients(
    session: AsyncSession,
    recipients: list[str],
    integration_uid: str | None,
    user_id: str | None,
) -> None:
    found = await row(session)
    found.recipients = list(recipients)
    found.integration_uid = integration_uid
    found.updated_by = user_id
    found.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await read(session)


# -- the email -------------------------------------------------------------------------


def _line(alert: dict[str, Any]) -> str:
    labels = alert.get("labels") or {}
    notes = alert.get("annotations") or {}
    name = labels.get("alertname") or "alert"
    state = "resolved" if alert.get("status") == "resolved" else "firing"
    text = notes.get("summary") or notes.get("description") or ""
    since = alert.get("startsAt") or ""
    line = f"- [{state}] {name}"
    if text:
        line += f": {text}"
    if since and not since.startswith("0001"):
        line += f" (since {since})"
    return line


def compose(payload: dict[str, Any], relay: Relay) -> EmailMessage:
    """One email for one Grafana notification. Only the text comes from
    the alert; who gets it is always the saved list."""
    assert relay.smtp is not None
    alerts = [a for a in payload.get("alerts") or [] if isinstance(a, dict)]
    status = str(payload.get("status") or "firing")
    title = str(payload.get("title") or "").strip()
    if not title:
        names = sorted({str((a.get("labels") or {}).get("alertname") or "") for a in alerts} - {""})
        title = f"[{status.upper()}] " + (", ".join(names) or "SwarmForge alert")
    subject = " ".join(f"SwarmForge: {title}".split())[:MAX_SUBJECT_CHARS]
    message_text = str(payload.get("message") or "").strip()
    lines = [message_text] if message_text else [_line(a) for a in alerts]
    link = str(payload.get("externalURL") or "").strip()
    if link.startswith(("https://", "http://")):
        lines += ["", f"Grafana: {link}"]
    lines += ["", "Sent by SwarmForge Studio, as set on the admin area's monitoring page."]
    body = "\n".join(lines)[:MAX_BODY_CHARS]

    message = EmailMessage()
    smtp = relay.smtp
    message["From"] = (
        formataddr((smtp.display_name, smtp.from_address))
        if smtp.display_name
        else smtp.from_address
    )
    message["To"] = ", ".join(relay.recipients)
    message["Subject"] = subject
    message["Message-ID"] = make_msgid(domain=smtp.from_address.rsplit("@", 1)[-1])
    message.set_content(body)
    return message


def deliver(relay: Relay, message: EmailMessage) -> None:
    assert relay.smtp is not None
    client = mail_tools.smtp_connect(relay.smtp)
    try:
        client.send_message(
            message, from_addr=relay.smtp.from_address, to_addrs=list(relay.recipients)
        )
    finally:
        try:
            client.quit()
        except Exception:  # noqa: BLE001, S110 - closing after the answer
            pass


async def _note(sent: bool, error: str | None) -> None:
    """When the last alert email went out, or why it didn't. Best effort."""
    from app.api.db import get_session_factory

    try:
        async with get_session_factory()() as session:
            found = await session.get(AlertMail, 1)
            if found is None:
                return
            if sent:
                found.last_sent_at = datetime.now(timezone.utc)
                found.last_error = None
            else:
                found.last_error = (error or "")[:300]
            await session.commit()
    except Exception:  # noqa: BLE001
        logger.warning("alert mail: couldn't record the last delivery")


# -- the endpoint Grafana calls ----------------------------------------------------------

router = APIRouter(tags=["alerts"], dependencies=[Depends(limit_webhook_requests)])


@router.post(RELAY_PATH, status_code=202, include_in_schema=False)
async def grafana_alert(request: Request) -> dict[str, Any]:
    try:
        relay = await cached()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="alert email isn't available") from exc
    given = request.headers.get("authorization", "")
    scheme, _, value = given.partition(" ")
    if (
        not relay.token
        or scheme.lower() != "bearer"
        or not hmac.compare_digest(value.strip().encode(), relay.token.encode())
    ):
        raise HTTPException(status_code=401, detail="not from this installation's Grafana")
    raw = await request.body()
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise HTTPException(status_code=413, detail="alert too large")
    try:
        payload = json.loads(raw or b"{}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="not JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="not a Grafana alert")
    if relay.smtp is None or not relay.recipients:
        raise HTTPException(status_code=503, detail="alert email has no mail server or recipients")
    message = compose(payload, relay)
    try:
        await asyncio.to_thread(deliver, relay, message)
    except Exception as exc:  # noqa: BLE001 - Grafana retries and shows the error
        error = mail_tools.describe_error(exc)
        await _note(False, error)
        logger.warning("alert mail: not sent: %s", error)
        raise HTTPException(status_code=502, detail=f"the email wasn't sent: {error}") from exc
    await _note(True, None)
    return {"sent_to": len(relay.recipients)}
