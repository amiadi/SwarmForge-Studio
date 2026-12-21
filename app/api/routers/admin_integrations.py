"""System-wide integrations, for system admins: the platform's own OAuth
app for each service people connect (Slack, Atlassian Confluence), set
from the admin area instead of environment variables, and a switch that
turns a service off for everyone.

What a system admin sets here is stored in `integration_apps`
(migration 0018), with the secrets encrypted, and wins over the
environment (app/integrations/config.py). Removing it goes back to the
environment's values. Secrets are never sent back: the page sees only
whether each one is set.

The system's own address (`/address`) is set here too: each service's
redirect address hangs on it, and so does where the browser may come
back to after someone connects an account. The installer sets it from
the API's name; what a system admin sets here (`integration_settings`,
migration 0020) wins over that.
"""

from __future__ import annotations

import ipaddress
import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthContext, require_system_admin
from app.api.db import get_session
from app.api.ratelimit import limit_api_requests
from app.api.secrets import decrypt_secret, encrypt_secret
from app.integrations.config import (
    APP_FIELDS,
    ATLASSIAN_PRODUCTS,
    DEFAULT_PUBLIC_BASE_URL,
    admin_address,
    environment_settings,
    get_integration_settings,
    refresh_integration_apps,
)
from app.integrations.confluence import PRODUCT_NAMES, scopes_for
from app.integrations.microsoft import setup_script as microsoft_setup
from app.integrations.models import IntegrationApp, IntegrationSettingsRow, UserConnection
from app.integrations.registry import PROVIDER_CLASSES
from app.integrations.slack import USER_SCOPES as SLACK_SCOPES
from app.integrations.slack import app_manifest as slack_manifest
from app.integrations.slack import new_app_link as slack_new_app_link
from app.security.audit import audit_user_action

router = APIRouter(
    prefix="/v1/admin/integrations",
    tags=["admin"],
    dependencies=[Depends(limit_api_requests)],
)
_system_admin = require_system_admin()

# The permissions each service's app must grant, for the setup guide.
SCOPES: dict[str, tuple[str, ...]] = {"slack": SLACK_SCOPES}


def _scopes(provider: str) -> list[str]:
    if provider == "confluence":
        return list(scopes_for(get_integration_settings().atlassian_products))
    cls = PROVIDER_CLASSES.get(provider)
    return list(SCOPES.get(provider) or getattr(cls, "app_scopes", ()) or ())


class IntegrationAppRead(BaseModel):
    provider: str
    display_name: str
    enabled: bool
    # Whether people can connect it now: an app is set and it's on.
    available: bool
    # Where the app's values come from: "admin" (set here),
    # "environment" (SWARMFORGE_* variables) or "none".
    source: str
    client_id: str | None
    has_client_secret: bool
    # Slack only: the signing secret for its events endpoint.
    uses_signing_secret: bool
    has_signing_secret: bool
    # Values to paste into the service's own app settings.
    redirect_uri: str
    events_url: str | None
    tools: list[str]
    # The permissions the service's app must grant (Slack: user token scopes).
    scopes: list[str]
    # Atlassian only: the products its one sign-in covers, and all it can.
    products: list[str] | None = None
    product_choices: list[dict[str, str]] | None = None
    # Opens the service's "create an app" with everything filled in, where
    # the service offers that (Slack's app manifests), and the same
    # settings to paste by hand.
    create_app_url: str | None = None
    manifest: dict | None = None
    # A script that makes the service's app (Microsoft: Azure's CLI).
    setup_script: str | None = None
    # More redirect addresses to register (Microsoft: the page an org's
    # admin comes back to after approving).
    extra_redirect_uris: list[str] = []
    # Whether the service can reach this system's address from the
    # internet (needed for pushed events); False for a private address.
    public_address: bool = True
    connected_users: int
    updated_by: str | None
    updated_at: datetime | None


class IntegrationAppUpdate(BaseModel):
    model_config = {"extra": "forbid"}

    enabled: bool = True
    client_id: str | None = Field(default=None, max_length=255)
    # Left out or null: keep the stored one. "" clears it.
    client_secret: str | None = Field(default=None, max_length=1000)
    signing_secret: str | None = Field(default=None, max_length=1000)
    # Atlassian only: which products the sign-in asks for. Left out: keep.
    products: list[str] | None = Field(default=None, max_length=10)


class AddressRead(BaseModel):
    # The address in use now, and where it comes from: "admin" (set
    # here), "environment" (SWARMFORGE_PUBLIC_BASE_URL, which the
    # installer sets) or "default" (nothing set: http://localhost:8000,
    # right only on a developer's own machine).
    public_base_url: str
    source: str
    environment_value: str | None
    # Other addresses the browser may come back to after a connect: the
    # ones set here, and the environment's (read-only here).
    return_origins: list[str]
    environment_return_origins: list[str]
    # What to paste into each service's app settings.
    callback_urls: dict[str, str]
    slack_events_url: str
    updated_by: str | None
    updated_at: datetime | None


class AddressUpdate(BaseModel):
    model_config = {"extra": "forbid"}

    # Null or "": forget what was set here, so the environment's applies.
    public_base_url: str | None = Field(default=None, max_length=500)
    return_origins: list[str] = Field(default_factory=list, max_length=20)


def consent_return(settings: Any) -> str:
    """Where Microsoft sends an org's admin back after they approve the
    permissions: the collaboration area, which says so."""
    return f"{settings.public_base_url.rstrip('/')}/app/collab"


_PRIVATE_SUFFIXES = (".internal", ".local", ".lan", ".home", ".corp", ".localdomain", ".test")


def is_public_address(base_url: str) -> bool:
    """Whether a service on the internet could plausibly call this
    address: https, and not localhost, a private IP or an internal-only
    name. A guess from the name alone; nothing is looked up."""
    parts = urlsplit(base_url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or "." not in host:
        return False
    if host == "localhost" or host.endswith(_PRIVATE_SUFFIXES):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return address.is_global


def _origin_or_422(value: str, what: str) -> str:
    """`scheme://host[:port]` in lower case, or a 422 that says what's wrong.
    Only an address with nothing after the host: the paths are added."""
    raw = value.strip()
    parts = urlsplit(raw)
    problem = None
    if parts.scheme.lower() not in ("http", "https"):
        problem = "must start with https:// (or http://)"
    elif not parts.hostname:
        problem = "needs a host name"
    elif parts.username or parts.password:
        problem = "can't hold a user name or password"
    elif parts.path not in ("", "/") or parts.query or parts.fragment:
        problem = (
            "must be just the address, with nothing after the host (like https://api.example.com)"
        )
    else:
        try:
            parts.port  # noqa: B018 - raises on a bad port
        except ValueError:
            problem = "has a port that isn't a number"
    if problem:
        raise HTTPException(status_code=422, detail=f"{what} {raw!r} {problem}")
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def _address_read() -> AddressRead:
    env = environment_settings()
    effective = get_integration_settings()
    stored = admin_address()
    env_value = env.public_base_url if env.public_base_url != DEFAULT_PUBLIC_BASE_URL else None
    source = "admin" if stored.get("public_base_url") else "environment" if env_value else "default"
    base = effective.public_base_url.rstrip("/")
    return AddressRead(
        public_base_url=base,
        source=source,
        environment_value=env_value,
        return_origins=list(stored.get("return_origins") or []),
        environment_return_origins=list(env.integration_redirect_allowlist),
        callback_urls={
            name: effective.redirect_uri(name) for name in PROVIDER_CLASSES if name in APP_FIELDS
        },
        slack_events_url=f"{base}/v1/integrations/slack/events",
        updated_by=stored.get("updated_by"),
        updated_at=stored.get("updated_at"),
    )


def _fields(provider: str) -> dict[str, str]:
    if provider not in PROVIDER_CLASSES or provider not in APP_FIELDS:
        raise HTTPException(status_code=404, detail=f"no integration named {provider!r}")
    return APP_FIELDS[provider]


def _stored(row: IntegrationApp | None) -> dict[str, str]:
    if row is None or not row.encrypted_secrets:
        return {}
    try:
        value = json.loads(decrypt_secret(row.encrypted_secrets))
    except ValueError:
        return {}
    return {k: v for k, v in value.items() if isinstance(v, str) and v}


async def _read(session: AsyncSession, provider: str) -> IntegrationAppRead:
    fields = _fields(provider)
    cls = PROVIDER_CLASSES[provider]
    row = await session.get(IntegrationApp, provider)
    stored = _stored(row)
    env = environment_settings()
    effective = get_integration_settings()
    env_values = {name: getattr(env, field) for name, field in fields.items()}
    admin_set = row is not None and bool(row.client_id or stored)
    source = "admin" if admin_set else "environment" if env_values.get("client_id") else "none"
    provider_obj = cls(effective)
    public = is_public_address(effective.public_base_url)
    manifest = None
    if provider == "slack":
        events = f"{effective.public_base_url.rstrip('/')}/v1/integrations/slack/events"
        manifest = slack_manifest(effective.redirect_uri(provider), events if public else None)
    connected = await session.scalar(
        select(func.count()).select_from(UserConnection).where(UserConnection.provider == provider)
    )
    return IntegrationAppRead(
        provider=provider,
        display_name=cls.display_name,
        enabled=row.enabled if row is not None else provider not in env.disabled_providers,
        available=provider_obj.is_available(),
        source=source,
        client_id=getattr(effective, fields["client_id"]),
        has_client_secret=bool(getattr(effective, fields["client_secret"])),
        uses_signing_secret="signing_secret" in fields,
        has_signing_secret=bool(getattr(effective, fields["signing_secret"]))
        if "signing_secret" in fields
        else False,
        redirect_uri=effective.redirect_uri(provider),
        events_url=f"{effective.public_base_url.rstrip('/')}/v1/integrations/slack/events"
        if provider == "slack"
        else None,
        tools=list(cls.tool_names),
        scopes=_scopes(provider),
        products=list(effective.atlassian_products) if provider == "confluence" else None,
        product_choices=[{"id": p, "name": PRODUCT_NAMES[p]} for p in ATLASSIAN_PRODUCTS]
        if provider == "confluence"
        else None,
        create_app_url=slack_new_app_link(manifest) if manifest else None,
        setup_script=microsoft_setup(
            [effective.redirect_uri(provider), consent_return(effective)], org_only=False
        )
        if provider == "microsoft365"
        else None,
        extra_redirect_uris=[consent_return(effective)] if provider == "microsoft365" else [],
        manifest=manifest,
        public_address=public,
        connected_users=int(connected or 0),
        updated_by=row.updated_by if row is not None else None,
        updated_at=row.updated_at if row is not None else None,
    )


@router.get("", response_model=list[IntegrationAppRead])
async def list_integration_apps(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_system_admin),
) -> list[IntegrationAppRead]:
    await refresh_integration_apps(force=True)
    return [await _read(session, name) for name in PROVIDER_CLASSES if name in APP_FIELDS]


@router.get("/address", response_model=AddressRead)
async def get_address(user: AuthContext = Depends(_system_admin)) -> AddressRead:
    await refresh_integration_apps(force=True)
    return _address_read()


@router.put("/address", response_model=AddressRead)
async def set_address(
    body: AddressUpdate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_system_admin),
) -> AddressRead:
    base = (body.public_base_url or "").strip()
    public_base_url = _origin_or_422(base, "The system's address") if base else None
    origins: list[str] = []
    for value in body.return_origins:
        if not value.strip():
            continue
        origin = _origin_or_422(value, "The return address")
        if origin not in origins:
            origins.append(origin)
    row = await session.get(IntegrationSettingsRow, 1)
    now = datetime.now(timezone.utc)
    if public_base_url is None and not origins:
        if row is not None:
            await session.delete(row)
    else:
        if row is None:
            row = IntegrationSettingsRow(id=1, updated_at=now)
            session.add(row)
        row.public_base_url = public_base_url
        row.return_origins = origins
        row.updated_by = user.user_id
        row.updated_at = now
    await session.commit()
    await refresh_integration_apps(force=True)
    await audit_user_action(
        request,
        user,
        "admin.integration.address_update",
        resource_type="integration_settings",
        resource_id="address",
        details={"public_base_url": public_base_url, "return_origins": origins},
    )
    return _address_read()


@router.put("/{provider}", response_model=IntegrationAppRead)
async def set_integration_app(
    provider: str,
    body: IntegrationAppUpdate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_system_admin),
) -> IntegrationAppRead:
    fields = _fields(provider)
    row = await session.get(IntegrationApp, provider)
    secrets = _stored(row)
    changed: list[str] = []
    for name in ("client_secret", "signing_secret"):
        value = getattr(body, name)
        if value is None or name not in fields:
            continue
        value = value.strip()
        if value:
            secrets[name] = value
        else:
            secrets.pop(name, None)
        changed.append(name)
    client_id = (body.client_id or "").strip() or None
    if (
        client_id
        and not secrets.get("client_secret")
        and not getattr(environment_settings(), fields["client_secret"])
    ):
        raise HTTPException(status_code=422, detail="the app's client secret is needed too")
    now = datetime.now(timezone.utc)
    if row is None:
        row = IntegrationApp(provider=provider, updated_at=now)
        session.add(row)
    row.enabled = body.enabled
    row.client_id = client_id
    if body.products is not None and provider == "confluence":
        products = [p for p in ATLASSIAN_PRODUCTS if p in body.products]
        if not products:
            raise HTTPException(status_code=422, detail="pick at least one Atlassian product")
        row.options = {**(row.options or {}), "products": products}
        changed.append("products")
    row.encrypted_secrets = encrypt_secret(json.dumps(secrets)) if secrets else None
    row.updated_by = user.user_id
    row.updated_at = now
    await session.commit()
    await refresh_integration_apps(force=True)
    await audit_user_action(
        request,
        user,
        "admin.integration.update",
        resource_type="integration_app",
        resource_id=provider,
        details={
            "enabled": body.enabled,
            "client_id": client_id,
            "updated_fields": changed,
        },
    )
    return await _read(session, provider)


@router.delete("/{provider}", response_model=IntegrationAppRead)
async def reset_integration_app(
    provider: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_system_admin),
) -> IntegrationAppRead:
    """Forgets what was set here, so the environment's values apply again."""
    _fields(provider)
    row = await session.get(IntegrationApp, provider)
    if row is not None:
        await session.delete(row)
        await session.commit()
    await refresh_integration_apps(force=True)
    await audit_user_action(
        request,
        user,
        "admin.integration.reset",
        resource_type="integration_app",
        resource_id=provider,
    )
    return await _read(session, provider)
