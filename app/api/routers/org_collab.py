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

from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthContext, require_role
from app.api.db import get_session
from app.api.ratelimit import limit_api_requests
from app.integrations.models import OrgCollabSettings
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


async def settings_for(session: AsyncSession, org_id: str | None) -> dict[str, Any]:
    """The org's settings, or none (a personal space, or nothing saved)."""
    if not org_id:
        return {}
    row = await session.get(OrgCollabSettings, org_id)
    return dict(row.settings or {}) if row is not None else {}


def _read(settings: dict[str, Any], row: OrgCollabSettings | None) -> dict[str, Any]:
    return {
        "disabled_tools": list(settings.get("disabled_tools") or []),
        "atlassian_sites": list(settings.get("atlassian_sites") or []),
        "tools": [
            {"id": t.id, "name": t.display_name, "vendor": t.vendor} for t in all_collab_tools()
        ],
        "updated_by": row.updated_by if row is not None else None,
        "updated_at": row.updated_at if row is not None else None,
    }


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
    return _read(dict(row.settings or {}) if row else {}, row)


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
    settings = {"disabled_tools": sorted(set(body.disabled_tools)), "atlassian_sites": sites}
    row = await session.get(OrgCollabSettings, user.org_id)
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
        details=settings,
    )
    return _read(dict(row.settings or {}), row)
