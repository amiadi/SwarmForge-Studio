"""The caller's own sign-in security (`/v1/me/account/*`), for the web
interface's account page. See app/api/zitadel_account.py for whose
account (always the caller's own), which credential, and which changes
need the current password.

Needs no org role: anyone signed in manages their own account. Every
change is written to the caller's audit trail (`account.*`), never with
a password or code in it.
"""

from collections.abc import Awaitable
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.auth import AuthContext, get_current_user, require_signed_in_user
from app.api.config import get_settings
from app.api.ratelimit import limit_api_requests
from app.api.zitadel_account import (
    AccountError,
    AccountNotConfigured,
    AccountNotFound,
    WrongPassword,
    ZitadelAccount,
)
from app.security.audit import OUTCOME_DENIED, audit_user_action

router = APIRouter(
    prefix="/v1/me/account",
    tags=["account"],
    # The account's own sign-in (password, two-step, sessions) is for the
    # person, not for a personal API key (app/api/api_keys.py).
    dependencies=[Depends(limit_api_requests), Depends(require_signed_in_user())],
)


class AccountRead(BaseModel):
    user_id: str
    login_name: str | None
    display_name: str | None
    email: str | None
    email_verified: bool
    # Any of: password, passkey, identity_provider, totp, security_key,
    # sms_code, email_code.
    methods: list[str]
    has_password: bool


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class PasswordProof(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class TotpStart(BaseModel):
    # otpauth:// URI to show as a QR code, and the same secret to type in.
    uri: str
    secret: str


class TotpCode(BaseModel):
    code: str = Field(pattern=r"^[0-9]{6,8}$")


class SignedInPlaceRead(BaseModel):
    id: str
    created_at: datetime | None
    last_used_at: datetime | None
    user_agent: str | None
    ip: str | None


def _account(user: AuthContext) -> ZitadelAccount:
    return ZitadelAccount(get_settings(), user.user_id)


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, AccountNotConfigured):
        return HTTPException(status_code=501, detail=str(exc))
    if isinstance(exc, AccountNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, WrongPassword):
        return HTTPException(status_code=400, detail=str(exc))
    assert isinstance(exc, AccountError)
    return HTTPException(status_code=502, detail=f"Zitadel: {exc}")


_ERRORS = (AccountNotConfigured, AccountNotFound, WrongPassword, AccountError)


@router.get("", response_model=AccountRead)
async def my_account(user: AuthContext = Depends(get_current_user)) -> AccountRead:
    try:
        summary = await _account(user).summary()
    except _ERRORS as exc:
        raise _http_error(exc) from exc
    return AccountRead(**summary.__dict__)


async def _audited(request: Request, user: AuthContext, action: str, call: Awaitable[None]) -> None:
    try:
        await call
    except WrongPassword as exc:
        await audit_user_action(request, user, action, outcome=OUTCOME_DENIED)
        raise _http_error(exc) from exc
    except _ERRORS as exc:
        raise _http_error(exc) from exc
    await audit_user_action(request, user, action, resource_type="user", resource_id=user.user_id)


@router.post("/password", status_code=204)
async def change_password(
    data: PasswordChange, request: Request, user: AuthContext = Depends(get_current_user)
) -> Response:
    await _audited(
        request,
        user,
        "account.password.change",
        _account(user).change_password(data.current_password, data.new_password),
    )
    return Response(status_code=204)


@router.post("/totp", response_model=TotpStart)
async def start_totp(user: AuthContext = Depends(get_current_user)) -> TotpStart:
    """Starts adding an authenticator app. It counts only after
    `POST /totp/verify` with a code from the app."""
    try:
        uri, secret = await _account(user).start_totp()
    except _ERRORS as exc:
        raise _http_error(exc) from exc
    return TotpStart(uri=uri, secret=secret)


@router.post("/totp/verify", status_code=204)
async def verify_totp(
    data: TotpCode, request: Request, user: AuthContext = Depends(get_current_user)
) -> Response:
    await _audited(request, user, "account.totp.add", _account(user).verify_totp(data.code))
    return Response(status_code=204)


@router.post("/totp/remove", status_code=204)
async def remove_totp(
    data: PasswordProof, request: Request, user: AuthContext = Depends(get_current_user)
) -> Response:
    """Removes the authenticator app; needs the current password. (A
    POST, not a DELETE, because it carries the password in its body.)"""
    await _audited(request, user, "account.totp.remove", _account(user).remove_totp(data.password))
    return Response(status_code=204)


@router.get("/sessions", response_model=list[SignedInPlaceRead])
async def signed_in_places(
    user: AuthContext = Depends(get_current_user),
) -> list[SignedInPlaceRead]:
    try:
        places = await _account(user).places()
    except _ERRORS as exc:
        raise _http_error(exc) from exc
    return [SignedInPlaceRead(**place.__dict__) for place in places]


@router.delete("/sessions/{session_id}", status_code=204)
async def sign_out_place(
    session_id: str, request: Request, user: AuthContext = Depends(get_current_user)
) -> Response:
    await _audited(request, user, "account.session.end", _account(user).sign_out_place(session_id))
    return Response(status_code=204)
