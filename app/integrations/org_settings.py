"""An org's settings for the collaboration tools (table
`org_collab_settings`, app/api/routers/org_collab.py), read where a
provider needs them: which Microsoft tenant and app an org's members
sign in with, which Atlassian sites they use."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.models import OrgCollabSettings


async def settings_for(session: AsyncSession, org_id: str | None) -> dict[str, Any]:
    """The org's settings, or none (a personal space, or nothing saved)."""
    if not org_id:
        return {}
    row = await session.get(OrgCollabSettings, org_id)
    return dict(row.settings or {}) if row is not None else {}
