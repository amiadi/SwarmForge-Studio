"""The mailbox a scope's agents send and read mail with (the email tools,
app/tools/mail.py).

One account per scope (`org_id`, which for a user without an org is
`personal:<user id>`). Every function takes the caller's scope; another
scope's account answers exactly like a missing one.

The password is encrypted with the same key ring as every other stored
credential (app/api/secrets.py) and leaves this module in the clear only
through `to_settings`, which the worker calls when it builds a run's tools
(app/integrations/runtime.py). The API only ever shows a short hint.
"""

import asyncio
import json
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.models import MailAccount
from app.api.schemas import MailAccountCheck, MailAccountRead, MailAccountWrite, MailCheckSide
from app.api.secrets import decrypt_secret, encrypt_secret
from app.tools.mail import MailSettings, check_imap, check_smtp


class MailAccountNotFoundError(LookupError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hint(password: str) -> str:
    # Short passwords would give most of themselves away; show nothing then.
    return f"…{password[-2:]}" if len(password) >= 12 else "…"


def _encrypt_password(password: str) -> str:
    return encrypt_secret(json.dumps({"password": password}))


def decrypt_password(account: MailAccount) -> str | None:
    if not account.encrypted_secret:
        return None
    return json.loads(decrypt_secret(account.encrypted_secret)).get("password")


def to_read(account: MailAccount) -> MailAccountRead:
    return MailAccountRead(
        id=account.id,
        org_id=account.org_id,
        from_address=account.from_address,
        display_name=account.display_name,
        username=account.username,
        has_password=account.encrypted_secret is not None,
        secret_hint=account.secret_hint,
        smtp_host=account.smtp_host,
        smtp_port=account.smtp_port,
        smtp_security=account.smtp_security,  # type: ignore[arg-type]
        send_enabled=account.send_enabled,
        allowed_recipients=list(account.allowed_recipients or []),
        imap_host=account.imap_host,
        imap_port=account.imap_port,
        imap_security=account.imap_security,  # type: ignore[arg-type]
        imap_folder=account.imap_folder,
        read_enabled=account.read_enabled,
        created_by=account.created_by,
        created_at=account.created_at,
        updated_at=account.updated_at,
    )


def to_settings(account: MailAccount) -> MailSettings:
    """The account with its password decrypted. Raises
    SecretsNotConfiguredError when the server has no key ring."""
    return MailSettings(
        org_id=account.org_id,
        account_id=account.id,
        from_address=account.from_address,
        display_name=account.display_name,
        username=account.username,
        password=decrypt_password(account),
        smtp_host=account.smtp_host,
        smtp_port=account.smtp_port,
        smtp_security=account.smtp_security,
        send_enabled=account.send_enabled,
        allowed_recipients=tuple(account.allowed_recipients or ()),
        imap_host=account.imap_host,
        imap_port=account.imap_port,
        imap_security=account.imap_security,
        imap_folder=account.imap_folder,
        read_enabled=account.read_enabled,
    )


async def find_for_scope(session: AsyncSession, org_id: str) -> MailAccount | None:
    return await session.scalar(select(MailAccount).where(MailAccount.org_id == org_id))


async def get_for_scope(session: AsyncSession, org_id: str) -> MailAccount:
    account = await find_for_scope(session, org_id)
    if account is None:
        raise MailAccountNotFoundError("no mail account is saved for this scope")
    return account


async def upsert(
    session: AsyncSession, org_id: str, data: MailAccountWrite, user_id: str | None
) -> tuple[MailAccount, bool]:
    """Saves the scope's account. Returns it and whether it was new.

    A write without a password keeps the one already saved, so a form can
    change the host without asking for the password again."""
    account = await find_for_scope(session, org_id)
    created = account is None
    now = _now()
    if account is None:
        account = MailAccount(org_id=org_id, created_by=user_id, created_at=now)
        session.add(account)
    if data.password:
        account.encrypted_secret = _encrypt_password(data.password)
        account.secret_hint = _hint(data.password)
    account.from_address = data.from_address
    account.display_name = data.display_name
    account.username = data.username or data.from_address
    account.smtp_host = data.smtp_host
    account.smtp_port = data.smtp_port
    account.smtp_security = data.smtp_security
    account.send_enabled = data.send_enabled
    account.allowed_recipients = list(data.allowed_recipients)
    account.imap_host = data.imap_host
    account.imap_port = data.imap_port
    account.imap_security = data.imap_security
    account.imap_folder = data.imap_folder
    account.read_enabled = data.read_enabled
    account.updated_at = now
    await session.commit()
    await session.refresh(account)
    return account, created


async def delete(session: AsyncSession, org_id: str) -> MailAccount:
    account = await get_for_scope(session, org_id)
    await session.delete(account)
    await session.commit()
    return account


def _side(error: str | None) -> MailCheckSide:
    return MailCheckSide(ok=error is None, error=error)


async def check(account: MailAccount) -> MailAccountCheck:
    """Signs in to SMTP (sending nothing) and, when a read host is saved,
    to IMAP (opening the folder read-only)."""
    settings = to_settings(account)
    smtp_error = await asyncio.to_thread(check_smtp, settings)
    imap = None
    if settings.imap_host:
        imap = _side(await asyncio.to_thread(check_imap, settings))
    return MailAccountCheck(smtp=_side(smtp_error), imap=imap)
