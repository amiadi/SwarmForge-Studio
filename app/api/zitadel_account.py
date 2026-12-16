"""A person's own sign-in security, managed from the web interface's
account page (`/v1/me/account/*`, app/api/routers/account.py), so they
never have to open Zitadel's console: their password, an authenticator
app (TOTP) as a second factor, and the places they're signed in.

**Whose account.** Always the caller's own: every call here takes the
user id from their verified token (`sub`), never from the request. No
endpoint lets anyone act on another user.

**Which credential.** Zitadel's user and session APIs (v2) are called
as a service account, never with the person's password:
`SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH` (the instance owner account
`swarmforge-admin-api`) when set, else the member-management account
(`SWARMFORGE_ZITADEL_API_TOKEN_PATH`). Without either, these answer
501.

**Proof before weakening.** Anything that makes the account easier to
get into checks the person's current password first, the same way
Zitadel's own sign-in does (a password check on a throwaway session,
deleted straight after): changing the password, and removing the
second factor. So a stolen access token alone can't remove the second
factor or lock the owner out. Adding a second factor and signing out
other places needs no password.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from app.api.config import Settings
from app.api.zitadel_members import _api_base, _host_header

_TIMEOUT = 15.0

# Zitadel's names for a user's sign-in methods -> ours.
METHODS = {
    "AUTHENTICATION_METHOD_TYPE_PASSWORD": "password",
    "AUTHENTICATION_METHOD_TYPE_PASSKEY": "passkey",
    "AUTHENTICATION_METHOD_TYPE_IDP": "identity_provider",
    "AUTHENTICATION_METHOD_TYPE_TOTP": "totp",
    "AUTHENTICATION_METHOD_TYPE_U2F": "security_key",
    "AUTHENTICATION_METHOD_TYPE_OTP_SMS": "sms_code",
    "AUTHENTICATION_METHOD_TYPE_OTP_EMAIL": "email_code",
}


def tidy_agent(description: object) -> str | None:
    """Zitadel describes a browser as a comma list with empty and repeated
    parts ("Chrome, 131.0, , , Blink, 131.0, , Linux"); keep each part once."""
    if not isinstance(description, str):
        return None
    parts: list[str] = []
    for part in description.split(","):
        part = part.strip()
        if part and part not in parts:
            parts.append(part)
    return ", ".join(parts) or None


class AccountNotConfigured(RuntimeError):
    """No credential for Zitadel's user API is configured."""


class WrongPassword(Exception):
    """The current password the person typed isn't right."""


class AccountNotFound(LookupError):
    pass


class AccountError(RuntimeError):
    """Zitadel refused or failed. `status` is its HTTP status (0 when it
    couldn't be reached); the message is Zitadel's own short message."""

    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


@dataclass
class AccountSummary:
    user_id: str
    login_name: str | None
    display_name: str | None
    email: str | None
    email_verified: bool
    methods: list[str] = field(default_factory=list)
    # A machine account, or one that signs in only through another
    # identity provider, has no password to change.
    has_password: bool = False


@dataclass
class SignedInPlace:
    id: str
    created_at: datetime | None
    last_used_at: datetime | None
    user_agent: str | None
    ip: str | None


def is_configured(settings: Settings) -> bool:
    return bool(settings.zitadel_admin_token_path or settings.zitadel_api_token_path)


def _token(settings: Settings) -> str:
    for path in (settings.zitadel_admin_token_path, settings.zitadel_api_token_path):
        if not path:
            continue
        try:
            with open(path, encoding="utf-8") as f:
                token = f.read().strip()
        except OSError as exc:
            raise AccountNotConfigured(f"Zitadel token file unreadable: {exc.strerror}") from exc
        if token:
            return token
    raise AccountNotConfigured(
        "account security isn't set up on this server (needs "
        "SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH or SWARMFORGE_ZITADEL_API_TOKEN_PATH)"
    )


def _message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"Zitadel returned {response.status_code}"
    message = body.get("message") if isinstance(body, dict) else None
    return str(message or f"Zitadel returned {response.status_code}")[:300]


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class ZitadelAccount:
    """One person's account. `transport` is for tests."""

    def __init__(
        self,
        settings: Settings,
        user_id: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.user_id = user_id
        self._base = _api_base(settings)
        self._transport = transport

    async def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        headers = {
            "Authorization": f"Bearer {_token(self.settings)}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        host = _host_header(self.settings, self._base)
        if host:
            headers["Host"] = host
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, transport=self._transport) as client:
                response = await client.request(
                    method, f"{self._base}{path}", headers=headers, json=body
                )
        except httpx.HTTPError as exc:
            raise AccountError(0, f"Zitadel can't be reached: {type(exc).__name__}") from exc
        if response.status_code == 404:
            raise AccountNotFound(_message(response))
        if response.status_code >= 400:
            raise AccountError(response.status_code, _message(response))
        if not response.content:
            return {}
        data = response.json()
        return data if isinstance(data, dict) else {}

    # --- what the account page shows -----------------------------------

    async def summary(self) -> AccountSummary:
        user = (await self._call("GET", f"/v2/users/{self.user_id}")).get("user", {})
        human = user.get("human") or {}
        profile = human.get("profile") or {}
        email = human.get("email") or {}
        methods_raw = await self._call("GET", f"/v2/users/{self.user_id}/authentication_methods")
        methods = [METHODS[m] for m in methods_raw.get("authMethodTypes", []) or [] if m in METHODS]
        return AccountSummary(
            user_id=self.user_id,
            login_name=user.get("preferredLoginName") or user.get("username") or None,
            display_name=profile.get("displayName") or None,
            email=email.get("email") or None,
            email_verified=bool(email.get("isVerified")),
            methods=methods,
            has_password=bool(human) and "password" in methods,
        )

    # --- proof of the current password -----------------------------------

    async def check_password(self, password: str) -> None:
        """Raises `WrongPassword` unless `password` is the person's
        current one. Checked on a session made for this alone and
        deleted straight after; a wrong guess counts toward Zitadel's
        lockout like any other."""
        try:
            created = await self._call(
                "POST",
                "/v2/sessions",
                {"checks": {"user": {"userId": self.user_id}, "password": {"password": password}}},
            )
        except AccountError as exc:
            if exc.status in (400, 412):
                raise WrongPassword("the current password isn't right") from exc
            raise
        session_id = created.get("sessionId")
        if session_id:
            try:
                await self._call("DELETE", f"/v2/sessions/{session_id}", {})
            except (AccountError, AccountNotFound):
                pass  # it expires by itself; the check already passed

    # --- password ----------------------------------------------------------

    async def change_password(self, current: str, new: str) -> None:
        try:
            await self._call(
                "POST",
                f"/v2/users/{self.user_id}/password",
                {
                    "newPassword": {"password": new, "changeRequired": False},
                    "currentPassword": current,
                },
            )
        except AccountError as exc:
            # Zitadel says which: a wrong current password, or a new one
            # its password rules refuse. Both are the person's to fix.
            if exc.status in (400, 412):
                raise WrongPassword(str(exc)) from exc
            raise

    # --- authenticator app (TOTP) -----------------------------------------

    async def start_totp(self) -> tuple[str, str]:
        """Starts adding an authenticator app: (otpauth:// URI for a QR
        code, the same secret for typing in by hand)."""
        data = await self._call("POST", f"/v2/users/{self.user_id}/totp", {})
        return str(data.get("uri", "")), str(data.get("secret", ""))

    async def verify_totp(self, code: str) -> None:
        try:
            await self._call("POST", f"/v2/users/{self.user_id}/totp/verify", {"code": code})
        except AccountError as exc:
            if exc.status in (400, 412):
                raise WrongPassword("the code isn't right; check the app's clock") from exc
            raise

    async def remove_totp(self, password: str) -> None:
        await self.check_password(password)
        await self._call("DELETE", f"/v2/users/{self.user_id}/totp")

    # --- where they're signed in -------------------------------------------

    async def places(self) -> list[SignedInPlace]:
        data = await self._call(
            "POST",
            "/v2/sessions/search",
            {
                "query": {"limit": 100},
                "queries": [{"userIdQuery": {"id": self.user_id}}],
                "sortingColumn": "SESSION_FIELD_NAME_CREATION_DATE",
            },
        )
        places = []
        for session in data.get("sessions", []) or []:
            user = (session.get("factors") or {}).get("user") or {}
            if user.get("id") and user.get("id") != self.user_id:
                continue  # never someone else's, whatever the search returned
            agent = session.get("userAgent") or {}
            places.append(
                SignedInPlace(
                    id=str(session.get("id", "")),
                    created_at=_time(session.get("creationDate")),
                    last_used_at=_time(session.get("changeDate")),
                    user_agent=tidy_agent(agent.get("description")),
                    ip=agent.get("ip") or None,
                )
            )
        return places

    async def sign_out_place(self, session_id: str) -> None:
        # The id sent to Zitadel is the one Zitadel listed for this
        # account, never the caller's text.
        place = next((p for p in await self.places() if p.id == session_id), None)
        if place is None:
            raise AccountNotFound(f"no sign-in {session_id!r} on this account")
        await self._call("DELETE", f"/v2/sessions/{place.id}", {})
