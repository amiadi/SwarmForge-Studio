"""System-wide integrations, for system admins: the platform's own OAuth
app for each service people connect (Slack, Atlassian Confluence), set
from the admin area instead of environment variables, and a switch that
turns a service off for everyone.

What a system admin sets here is stored in `integration_apps`
(migration 0018), with the secrets encrypted, and wins over the
environment (app/integrations/config.py). Removing it goes back to the
environment's values. Secrets are never sent back: the page sees only
whether each one is set.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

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
    environment_settings,
    get_integration_settings,
    refresh_integration_apps,
)
from app.integrations.confluence import SCOPES as CONFLUENCE_SCOPES
from app.integrations.models import IntegrationApp, UserConnection
from app.integrations.registry import PROVIDER_CLASSES
from app.integrations.slack import USER_SCOPES as SLACK_SCOPES
from app.security.audit import audit_user_action

router = APIRouter(
    prefix="/v1/admin/integrations",
    tags=["admin"],
    dependencies=[Depends(limit_api_requests)],
)
_system_admin = require_system_admin()

# The permissions each service's app must grant, for the setup guide.
SCOPES: dict[str, tuple[str, ...]] = {"slack": SLACK_SCOPES, "confluence": CONFLUENCE_SCOPES}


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
        scopes=list(SCOPES.get(provider, ())),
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
