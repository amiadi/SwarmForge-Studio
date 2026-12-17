"""Email tools for agents: `email_send`, `email_list` and `email_read`.

Each org (or personal user) saves one mailbox (`MailAccount`, app/api/
mail_accounts.py). When an agent names one of these tools, the worker
reads that mailbox inside the activity (app/integrations/runtime.py) and
builds the tools here, bound to it; the password never enters the
workflow's input or Temporal's history.

- `email_send` sends plain text to addresses on the mailbox's
  `allowed_recipients` list only (exact addresses or `@domain` entries).
  If any recipient isn't on it, nothing is sent. Every attempt is written
  to the org's audit log (`email.send`, outcome success, failure or
  denied) with the recipients and subject, never the body.
- `email_list` and `email_read` are read-only: the folder is opened with
  IMAP `EXAMINE` (read-only) and messages are fetched with `BODY.PEEK`, so
  nothing is marked as read, moved or deleted. There are no tools that
  change a mailbox.

Standard library only (smtplib, imaplib, email). The connection helpers
are also what `POST /v1/mail-account/check` uses.
"""

from __future__ import annotations

import email
import email.header
import email.policy
import email.utils
import html
import imaplib
import logging
import re
import smtplib
import ssl
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

from app.tools.base import ToolSpec

logger = logging.getLogger(__name__)

EMAIL_SEND = "email_send"
EMAIL_LIST = "email_list"
EMAIL_READ = "email_read"
EMAIL_TOOL_NAMES = (EMAIL_SEND, EMAIL_LIST, EMAIL_READ)

SEND_PERMISSIONS = frozenset({"network", "credentials", "external_write"})
READ_PERMISSIONS = frozenset({"network", "credentials"})

CONNECT_TIMEOUT_SECONDS = 15.0
MAX_RECIPIENTS = 20
MAX_BODY_CHARS = 100_000
MAX_SUBJECT_CHARS = 500
MAX_LIST = 20
MAX_READ_CHARS = 20_000

# Called once per send attempt: (outcome, details). The worker writes it
# to the audit log (app/integrations/runtime.py).
AuditSink = Callable[[str, dict], None]


@dataclass(frozen=True)
class MailSettings:
    """A saved mailbox with its password decrypted, for one run's tools."""

    org_id: str
    account_id: str
    from_address: str
    username: str
    password: str | None
    smtp_host: str
    smtp_port: int
    smtp_security: str  # starttls | tls | none
    send_enabled: bool
    allowed_recipients: tuple[str, ...] = ()
    display_name: str | None = None
    imap_host: str | None = None
    imap_port: int = 993
    imap_security: str = "tls"
    imap_folder: str = "INBOX"
    read_enabled: bool = False


# Kept here so it stays the library's own class whatever imaplib.IMAP4 is.
_IMAP_ERROR = imaplib.IMAP4.error


class MailError(Exception):
    """A refusal or failure to tell the model about, as `Error: ...`."""


# -- connections ---------------------------------------------------------------
def _tls_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def smtp_connect(settings: MailSettings) -> smtplib.SMTP:
    """An SMTP session, signed in when a password is saved."""
    timeout = CONNECT_TIMEOUT_SECONDS
    client: smtplib.SMTP
    if settings.smtp_security == "tls":
        client = smtplib.SMTP_SSL(
            settings.smtp_host, settings.smtp_port, timeout=timeout, context=_tls_context()
        )
    else:
        client = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=timeout)
    try:
        client.ehlo()
        if settings.smtp_security == "starttls":
            client.starttls(context=_tls_context())
            client.ehlo()
        if settings.password:
            client.login(settings.username, settings.password)
    except BaseException:
        _quietly(client.close)
        raise
    return client


def imap_connect(settings: MailSettings) -> imaplib.IMAP4:
    """A signed-in IMAP session (nothing selected yet)."""
    if not settings.imap_host:
        raise MailError("this mailbox has no IMAP server set up for reading mail")
    timeout = CONNECT_TIMEOUT_SECONDS
    client: imaplib.IMAP4
    if settings.imap_security == "tls":
        client = imaplib.IMAP4_SSL(
            settings.imap_host, settings.imap_port, ssl_context=_tls_context(), timeout=timeout
        )
    else:
        client = imaplib.IMAP4(settings.imap_host, settings.imap_port, timeout=timeout)
    try:
        if settings.imap_security == "starttls":
            client.starttls(ssl_context=_tls_context())
        client.login(settings.username, settings.password or "")
    except BaseException:
        _quietly(client.shutdown)
        raise
    return client


def _quietly(action: Callable[[], object]) -> None:
    try:
        action()
    except Exception:  # noqa: BLE001 - closing after a failure
        pass


def describe_error(exc: BaseException) -> str:
    """A short, password-free description of a connection failure."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "the server refused the user name or password"
    if isinstance(exc, _IMAP_ERROR) and "auth" in str(exc).lower():
        return "the server refused the user name or password"
    if isinstance(exc, ssl.SSLError):
        return f"TLS failed ({exc.reason or type(exc).__name__}); check the security setting"
    if isinstance(exc, TimeoutError):
        return "the server didn't answer in time"
    if isinstance(exc, ConnectionRefusedError):
        return "the connection was refused; check the host and port"
    if isinstance(exc, OSError) and getattr(exc, "errno", None) is not None:
        return f"could not connect ({type(exc).__name__}: {exc.strerror or exc})"
    if isinstance(exc, MailError):
        return str(exc)
    return f"{type(exc).__name__}: {str(exc)[:200]}"


def check_smtp(settings: MailSettings) -> str | None:
    """Signs in and quits without sending. None when it worked."""
    try:
        client = smtp_connect(settings)
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return describe_error(exc)
    _quietly(client.quit)
    return None


def check_imap(settings: MailSettings) -> str | None:
    """Signs in and opens the folder read-only. None when it worked."""
    try:
        client = imap_connect(settings)
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return describe_error(exc)
    try:
        status, _ = client.select(_quote_folder(settings.imap_folder), readonly=True)
        if status != "OK":
            return f"the folder {settings.imap_folder!r} couldn't be opened"
        return None
    except Exception as exc:  # noqa: BLE001
        return describe_error(exc)
    finally:
        _quietly(client.logout)


# -- recipients ----------------------------------------------------------------
_ADDRESS = re.compile(r"[^@\s<>,;\"']+@[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?")


def clean_address(raw: object) -> str:
    """One bare address from what the model gave, lower-cased; raises
    MailError when it isn't one."""
    if not isinstance(raw, str):
        raise MailError(f"{raw!r} isn't an email address")
    if any(ch in raw for ch in "\r\n,;"):
        raise MailError(f"{raw!r} must be one address")
    _, address = parseaddr(raw.strip())
    address = address.strip().lower()
    if not _ADDRESS.fullmatch(address):
        raise MailError(f"{raw!r} isn't an email address")
    return address


def recipient_allowed(address: str, allowed: tuple[str, ...] | list[str]) -> bool:
    address = address.lower()
    domain = "@" + address.rsplit("@", 1)[-1]
    return any(entry == address or entry == domain for entry in allowed)


def _address_list(value: object, name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise MailError(f"{name} must be a list of email addresses")
    return [clean_address(item) for item in value]


# -- tools ---------------------------------------------------------------------
SEND_PARAMETERS = {
    "type": "object",
    "properties": {
        "to": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Recipient email addresses (each must be on the allowed list).",
        },
        "cc": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional copy recipients (also checked against the allowed list).",
        },
        "subject": {"type": "string", "description": "The subject line."},
        "body": {"type": "string", "description": "The message, as plain text."},
    },
    "required": ["to", "subject", "body"],
}
LIST_PARAMETERS = {
    "type": "object",
    "properties": {
        "folder": {
            "type": "string",
            "description": "Folder to list; the mailbox's saved folder when left out.",
        },
        "limit": {
            "type": "integer",
            "description": f"How many of the newest messages (1-{MAX_LIST}, default 10).",
        },
        "unseen_only": {"type": "boolean", "description": "Only messages not read yet."},
        "since_days": {
            "type": "integer",
            "description": "Only messages from the last this many days.",
        },
    },
}
READ_PARAMETERS = {
    "type": "object",
    "properties": {
        "uid": {"type": "string", "description": "The message's id from email_list."},
        "folder": {
            "type": "string",
            "description": "The folder it was listed in; the saved folder when left out.",
        },
    },
    "required": ["uid"],
}

SEND_DESCRIPTION = (
    "Send a plain-text email from the organization's mailbox. Only addresses on the "
    "mailbox's allowed list can receive it; if any recipient isn't allowed, nothing is sent. "
    "Every send is recorded in the audit log."
)
LIST_DESCRIPTION = (
    "List the newest messages in the organization's mailbox (sender, subject, date and id). "
    "Read-only: nothing is marked as read."
)
READ_DESCRIPTION = (
    "Read one message from the organization's mailbox by its id from email_list: headers and "
    "text, attachment names only. Read-only: it isn't marked as read."
)

# What GET /v1/tools offers for the agent editor, without a mailbox.
TOOL_INFO: dict[str, tuple[str, dict, frozenset[str]]] = {
    EMAIL_SEND: (SEND_DESCRIPTION, SEND_PARAMETERS, SEND_PERMISSIONS),
    EMAIL_LIST: (LIST_DESCRIPTION, LIST_PARAMETERS, READ_PERMISSIONS),
    EMAIL_READ: (READ_DESCRIPTION, READ_PARAMETERS, READ_PERMISSIONS),
}


def build_email_tools(
    settings: MailSettings, audit: AuditSink, wanted: Collection[str] | None = None
) -> list[ToolSpec]:
    """The email tools bound to one mailbox. `audit(outcome, details)` is
    called once for every send attempt."""

    def send(arguments: dict) -> str:
        return send_email(settings, arguments, audit)

    def list_messages(arguments: dict) -> str:
        return list_email(settings, arguments)

    def read_message(arguments: dict) -> str:
        return read_email(settings, arguments)

    tools = [
        ToolSpec(EMAIL_SEND, SEND_DESCRIPTION, SEND_PARAMETERS, send, SEND_PERMISSIONS),
        ToolSpec(EMAIL_LIST, LIST_DESCRIPTION, LIST_PARAMETERS, list_messages, READ_PERMISSIONS),
        ToolSpec(EMAIL_READ, READ_DESCRIPTION, READ_PARAMETERS, read_message, READ_PERMISSIONS),
    ]
    return [t for t in tools if wanted is None or t.name in wanted]


def send_email(settings: MailSettings, arguments: dict, audit: AuditSink) -> str:
    """Checks every recipient against the allowed list, then sends. Raises
    MailError (shown to the model as `Error: ...`) when it refuses or fails."""
    details: dict = {"from": settings.from_address}
    try:
        to = _address_list(arguments.get("to"), "to")
        cc = _address_list(arguments.get("cc"), "cc")
        subject = arguments.get("subject")
        body = arguments.get("body")
        if not isinstance(subject, str) or not isinstance(body, str):
            raise MailError("subject and body must be text")
        subject = " ".join(subject.split())[:MAX_SUBJECT_CHARS]
    except MailError as exc:
        audit("denied", {**details, "reason": str(exc)})
        raise
    details.update({"to": to, "cc": cc, "subject": subject, "body_chars": len(body)})

    reason = None
    refused: list[str] = []
    if not settings.send_enabled:
        reason = "sending is turned off for this mailbox"
    elif not settings.allowed_recipients:
        reason = "this mailbox has no allowed recipients, so it can't send"
    elif not to:
        reason = "give at least one recipient in 'to'"
    elif len(to) + len(cc) > MAX_RECIPIENTS:
        reason = f"at most {MAX_RECIPIENTS} recipients in one email"
    elif len(body) > MAX_BODY_CHARS:
        reason = f"the body is longer than {MAX_BODY_CHARS} characters"
    else:
        refused = [a for a in to + cc if not recipient_allowed(a, settings.allowed_recipients)]
        if refused:
            reason = "not on the mailbox's allowed list: " + ", ".join(refused)
    if reason:
        audit("denied", {**details, "reason": reason, **({"refused": refused} if refused else {})})
        raise MailError(f"nothing was sent: {reason}")

    message = EmailMessage(policy=email.policy.SMTP)
    message["From"] = (
        formataddr((settings.display_name, settings.from_address))
        if settings.display_name
        else settings.from_address
    )
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = subject
    message["Message-ID"] = make_msgid(domain=settings.from_address.rsplit("@", 1)[-1])
    message["Date"] = email.utils.format_datetime(datetime.now(timezone.utc))
    message.set_content(body)

    try:
        client = smtp_connect(settings)
        try:
            refused_by_server = client.send_message(
                message, from_addr=settings.from_address, to_addrs=to + cc
            )
        finally:
            _quietly(client.quit)
    except Exception as exc:  # noqa: BLE001 - reported to the model and the audit log
        error = describe_error(exc)
        audit("failure", {**details, "error": error})
        raise MailError(f"the email wasn't sent: {error}") from exc
    if refused_by_server:
        details["server_refused"] = sorted(refused_by_server)
    audit("success", {**details, "message_id": message["Message-ID"]})
    sent_to = [a for a in to + cc if a not in (refused_by_server or {})]
    note = (
        f" The server refused: {', '.join(sorted(refused_by_server))}." if refused_by_server else ""
    )
    return f"Sent to {', '.join(sent_to)} with subject {subject!r}.{note}"


def _quote_folder(folder: str) -> str:
    folder = folder.strip() or "INBOX"
    if any(ch in folder for ch in "\r\n"):
        raise MailError("a folder name can't contain line breaks")
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _open_folder(settings: MailSettings, folder: object) -> tuple[imaplib.IMAP4, str]:
    if not settings.read_enabled:
        raise MailError("reading mail is turned off for this mailbox")
    if not settings.imap_host:
        raise MailError("this mailbox has no IMAP server set up for reading mail")
    name = folder if isinstance(folder, str) and folder.strip() else settings.imap_folder
    try:
        client = imap_connect(settings)
    except MailError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MailError(f"couldn't open the mailbox: {describe_error(exc)}") from exc
    try:
        # readonly=True sends EXAMINE: nothing in the folder can change.
        status, _ = client.select(_quote_folder(name), readonly=True)
    except Exception as exc:  # noqa: BLE001
        _quietly(client.logout)
        raise MailError(f"couldn't open the folder {name!r}: {describe_error(exc)}") from exc
    if status != "OK":
        _quietly(client.logout)
        raise MailError(f"there's no folder named {name!r}")
    return client, name


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(email.header.make_header(email.header.decode_header(value)))
    except (ValueError, LookupError):
        return value


def _int(value: object, default: int, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    try:
        number = int(value)
    except ValueError:
        return default
    return max(low, min(high, number))


def list_email(settings: MailSettings, arguments: dict) -> str:
    client, folder = _open_folder(settings, arguments.get("folder"))
    try:
        criteria: list[str] = []
        if arguments.get("unseen_only"):
            criteria.append("UNSEEN")
        if arguments.get("since_days") is not None:
            days = _int(arguments.get("since_days"), 7, 1, 3650)
            since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
            criteria += ["SINCE", since]
        status, data = client.uid("SEARCH", *(criteria or ["ALL"]))
        if status != "OK":
            raise MailError("the server couldn't search the folder")
        uids = (data[0] or b"").split() if data else []
        limit = _int(arguments.get("limit"), 10, 1, MAX_LIST)
        newest = list(reversed(uids[-limit:]))
        if not newest:
            return f"No messages in {folder!r} match."
        lines = [f"{len(newest)} newest of {len(uids)} in {folder!r}:"]
        for uid in newest:
            status, fetched = client.uid(
                "FETCH", uid.decode(), "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"
            )
            header = _first_bytes(fetched) if status == "OK" else b""
            parsed = email.message_from_bytes(header, policy=email.policy.default)
            lines.append(
                f"- id {uid.decode()} | {_decode(parsed.get('Date'))} | "
                f"from {_decode(parsed.get('From'))} | {_decode(parsed.get('Subject'))}"
            )
        return "\n".join(lines)
    finally:
        _quietly(client.logout)


def _first_bytes(fetched: list) -> bytes:
    for item in fetched or []:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
            return item[1]
    return b""


_TAGS = re.compile(r"<[^>]+>")
_BLOCKS = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.S | re.I)


def _html_to_text(markup: str) -> str:
    text = _BLOCKS.sub(" ", markup)
    text = re.sub(r"<(br|/p|/div|/li|/tr)[^>]*>", "\n", text, flags=re.I)
    text = html.unescape(_TAGS.sub(" ", text))
    return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())


def read_email(settings: MailSettings, arguments: dict) -> str:
    uid = str(arguments.get("uid") or "").strip()
    if not uid.isdigit():
        raise MailError("give the message's id from email_list (a number)")
    client, folder = _open_folder(settings, arguments.get("folder"))
    try:
        status, fetched = client.uid("FETCH", uid, "(BODY.PEEK[])")
        raw = _first_bytes(fetched) if status == "OK" else b""
    finally:
        _quietly(client.logout)
    if not raw:
        raise MailError(f"there's no message with id {uid} in {folder!r}")
    message = email.message_from_bytes(raw, policy=email.policy.default)
    text = ""
    attachments: list[str] = []
    html_part = ""
    for part in message.walk():
        if part.is_multipart():
            continue
        filename = part.get_filename()
        if filename or part.get_content_disposition() == "attachment":
            attachments.append(_decode(filename) or "(unnamed)")
            continue
        try:
            content = part.get_content()
        except (LookupError, ValueError):
            continue
        if not isinstance(content, str):
            continue
        if part.get_content_type() == "text/plain" and not text:
            text = content
        elif part.get_content_type() == "text/html" and not html_part:
            html_part = content
    if not text and html_part:
        text = _html_to_text(html_part)
    lines = [f"{name}: {_decode(message.get(name))}" for name in ("From", "To", "Cc", "Date")]
    lines.append(f"Subject: {_decode(message.get('Subject'))}")
    if attachments:
        lines.append("Attachments (not opened): " + ", ".join(attachments))
    return _truncate("\n".join(lines) + "\n\n" + text.strip(), MAX_READ_CHARS)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated, {len(text) - limit} more characters]"
