"""The scope's mailbox for the email tools: `/v1/mail-account`.

One account per org (or per personal user). Every member can read it (it
never contains the password, only a hint); saving, deleting and checking
it needs `admin`. GET answers 404 while none is saved. See
app/api/mail_accounts.py and app/tools/mail.py.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import mail_accounts
from app.api.auth import AuthContext, require_role_or_personal
from app.api.db import get_session
from app.api.mail_accounts import MailAccountNotFoundError
from app.api.models import MailAccount
from app.api.ratelimit import limit_api_requests
from app.api.schemas import MailAccountCheck, MailAccountRead, MailAccountWrite
from app.api.secrets import SecretsNotConfiguredError
from app.security.audit import audit_user_action

router = APIRouter(
    prefix="/v1/mail-account",
    tags=["mail-account"],
    dependencies=[Depends(limit_api_requests)],
)

_NO_KEY_RING = (
    "saving a mail account needs a secrets key on the server "
    "(SWARMFORGE_SECRETS_KEYS); see docs/security/key-management.md"
)


def _audit_details(account: MailAccount) -> dict:
    # Never the password: where mail goes and what the tools may do.
    return {
        "from_address": account.from_address,
        "smtp_host": account.smtp_host,
        "imap_host": account.imap_host,
        "allowed_recipients": len(account.allowed_recipients or []),
        "send_enabled": account.send_enabled,
        "read_enabled": account.read_enabled,
    }


@router.get("", response_model=MailAccountRead)
async def get_mail_account(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> MailAccountRead:
    try:
        account = await mail_accounts.get_for_scope(session, user.org_id)
    except MailAccountNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return mail_accounts.to_read(account)


@router.put("", response_model=MailAccountRead)
async def save_mail_account(
    data: MailAccountWrite,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("admin")),
) -> MailAccountRead:
    existing = await mail_accounts.find_for_scope(session, user.org_id)
    if existing is None and not data.password:
        raise HTTPException(status_code=422, detail="a new mail account needs a password")
    try:
        account, created = await mail_accounts.upsert(session, user.org_id, data, user.user_id)
    except SecretsNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=_NO_KEY_RING) from exc
    await audit_user_action(
        request,
        user,
        "mail_account.update",
        resource_type="mail_account",
        resource_id=account.id,
        details={
            **_audit_details(account),
            "created": created,
            "password_changed": bool(data.password),
        },
    )
    return mail_accounts.to_read(account)


@router.delete("", status_code=204)
async def delete_mail_account(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("admin")),
) -> None:
    try:
        account = await mail_accounts.delete(session, user.org_id)
    except MailAccountNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await audit_user_action(
        request,
        user,
        "mail_account.delete",
        resource_type="mail_account",
        resource_id=account.id,
        details=_audit_details(account),
    )


@router.post("/check", response_model=MailAccountCheck)
async def check_mail_account(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("admin")),
) -> MailAccountCheck:
    """Signs in to the saved servers without sending or changing any mail."""
    try:
        account = await mail_accounts.get_for_scope(session, user.org_id)
        return await mail_accounts.check(account)
    except MailAccountNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SecretsNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=_NO_KEY_RING) from exc
