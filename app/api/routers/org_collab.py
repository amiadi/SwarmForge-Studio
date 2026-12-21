"""An organization's choices for the collaboration tools its members
connect (`/v1/org/collab-settings`): which tools members may use, and,
for Atlassian, which of the org's sites.

Every member can read them (the web interface explains a turned-off tool
with them); only an org admin changes them. They apply in that org's
space: connecting a tool, and the "Collaboration tools" area
(app/api/routers/collab.py). What agents may use is the org's tool policy
(`/v1/security/tool-policy`), as before.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthContext, require_role
from app.api.db import get_session
from app.api.ratelimit import limit_api_requests
from app.api.secrets import encrypt_secret
from app.integrations.models import OrgCollabSettings
from app.integrations.org_settings import settings_for  # noqa: F401 - re-exported
from app.integrations.registry import all_collab_tools
from app.security.audit import audit_user_action

router = APIRouter(
    prefix="/v1/org/collab-settings",
    tags=["org"],
    dependencies=[Depends(limit_api_requests)],
)


class CollabSettingsWrite(BaseModel):
    model_config = {"extra": "forbid"}

    # Tools members of the org may not use here (tool ids, e.g. "slack").
    disabled_tools: list[str] = Field(default_factory=list, max_length=50)
    # The org's own Atlassian sites (https://acme.atlassian.net). Empty:
    # any site the member's Atlassian account reaches.
    atlassian_sites: list[str] = Field(default_factory=list, max_length=20)
    # Microsoft 365: the org's tenant (its id, or a domain such as
    # acme.onmicrosoft.com); members sign in there. Empty: any work account.
    microsoft_tenant: str | None = Field(default=None, max_length=200)
    # The org's own Entra app, instead of the system's. The secret: left
    # out or null keeps the saved one, "" removes it.
    microsoft_client_id: str | None = Field(default=None, max_length=100)
    microsoft_client_secret: str | None = Field(default=None, max_length=500)


def _microsoft(settings: dict[str, Any], org_id: str) -> dict[str, Any]:
    """What the page shows an org admin for Microsoft 365: the addresses
    to register, a script that makes the org's own app, and the link where
    the org's Microsoft admin approves the permissions for everyone."""
    from app.api.routers.admin_integrations import consent_return
    from app.integrations.config import get_integration_settings
    from app.integrations.microsoft import MicrosoftProvider, setup_script

    effective = get_integration_settings()
    provider = MicrosoftProvider(effective).configured_for(org_id, settings)
    redirects = [effective.redirect_uri("microsoft365"), consent_return(effective)]
    tenant = str(settings.get("microsoft_tenant") or "")
    return {
        "microsoft_tenant": tenant or None,
        "microsoft_client_id": settings.get("microsoft_client_id"),
        "has_microsoft_secret": bool(settings.get("microsoft_secret")),
        "microsoft_redirect_uris": redirects,
        "microsoft_setup_script": setup_script(redirects, org_only=True),
        "microsoft_admin_consent_url": provider.admin_consent_url(
            tenant, consent_return(effective), "admin-consent"
        )
        if provider.is_configured()
        else None,
    }


def _read(settings: dict[str, Any], row: OrgCollabSettings | None, org_id: str) -> dict[str, Any]:
    return {
        **_microsoft(settings, org_id),
        "disabled_tools": list(settings.get("disabled_tools") or []),
        "atlassian_sites": list(settings.get("atlassian_sites") or []),
        "tools": [
            {"id": t.id, "name": t.display_name, "vendor": t.vendor} for t in all_collab_tools()
        ],
        "updated_by": row.updated_by if row is not None else None,
        "updated_at": row.updated_at if row is not None else None,
    }


_TENANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{1,99}$")


def _tenant_or_422(value: str | None) -> str | None:
    """A Microsoft tenant: its id (a GUID) or one of its domains."""
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.lower() in ("common", "consumers", "organizations") or not _TENANT.match(raw):
        raise HTTPException(
            status_code=422,
            detail=f"{value!r} isn't a Microsoft tenant: give its id or a domain "
            "such as acme.onmicrosoft.com",
        )
    return raw


def _site_or_422(value: str) -> str:
    raw = value.strip().rstrip("/")
    parts = urlsplit(raw if "://" in raw else f"https://{raw}")
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or "." not in host or parts.path not in ("", "/"):
        raise HTTPException(
            status_code=422,
            detail=f"{value!r} isn't an Atlassian site address like https://acme.atlassian.net",
        )
    return f"https://{host}"


@router.get("")
async def get_settings(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("viewer")),
) -> dict[str, Any]:
    row = await session.get(OrgCollabSettings, user.org_id)
    return _read(dict(row.settings or {}) if row else {}, row, user.org_id)


@router.put("")
async def put_settings(
    body: CollabSettingsWrite,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("admin")),
) -> dict[str, Any]:
    known = {t.id for t in all_collab_tools()}
    unknown = [t for t in body.disabled_tools if t not in known]
    if unknown:
        raise HTTPException(status_code=422, detail=f"no such tools: {', '.join(unknown)}")
    sites: list[str] = []
    for value in body.atlassian_sites:
        if value.strip():
            site = _site_or_422(value)
            if site not in sites:
                sites.append(site)
    settings: dict[str, Any] = {
        "disabled_tools": sorted(set(body.disabled_tools)),
        "atlassian_sites": sites,
        "microsoft_tenant": _tenant_or_422(body.microsoft_tenant),
        "microsoft_client_id": (body.microsoft_client_id or "").strip() or None,
    }
    row = await session.get(OrgCollabSettings, user.org_id)
    stored = dict(row.settings or {}) if row is not None else {}
    secret = stored.get("microsoft_secret")
    if body.microsoft_client_secret is not None:
        value = body.microsoft_client_secret.strip()
        secret = encrypt_secret(json.dumps({"secret": value})) if value else None
    if settings["microsoft_client_id"] and not secret:
        raise HTTPException(status_code=422, detail="the app's client secret is needed too")
    settings["microsoft_secret"] = secret if settings["microsoft_client_id"] else None
    now = datetime.now(timezone.utc)
    if row is None:
        row = OrgCollabSettings(org_id=user.org_id, settings=settings, updated_at=now)
        session.add(row)
    else:
        row.settings = {**(row.settings or {}), **settings}
    row.updated_by = user.user_id
    row.updated_at = now
    await session.commit()
    await audit_user_action(
        request,
        user,
        "org.collab_settings.update",
        resource_type="org_collab_settings",
        resource_id=user.org_id,
        details={k: v for k, v in settings.items() if k != "microsoft_secret"}
        | {"microsoft_secret_set": bool(settings["microsoft_secret"])},
    )
    return _read(dict(row.settings or {}), row, user.org_id)
