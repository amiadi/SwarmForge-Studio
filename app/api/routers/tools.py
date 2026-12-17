"""`GET /v1/tools`: what an agent can be given in `tool_names`, for the
web interface's agent editor.

Three kinds:

- `tool`: a tool some worker has (app/tools/catalog.py publishes them).
- `connected`: `connected:<provider>`, every tool of one service the
  person who starts the run has connected (Slack, Confluence), and
  `connected:*`, every service they connected (app/integrations/
  runtime.py).
- `email`: `email_send`, `email_list`, `email_read`, which work with the
  mail account saved for the org (app/tools/mail.py). They're listed
  whether or not one is saved; a run that asks for them without one fails
  with a message saying so.

Each entry says whether the caller's org tool policy allows it
(`allowed`, with the reason when it doesn't), checked the same way a
swarm is checked when it's saved, so the editor can say so before the
save is refused. `connected:*` is always allowed here: which tools it
brings is only known when a run starts, and those the policy rules out
are left out then.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthContext, require_role_or_personal
from app.api.db import get_session
from app.api.models import ToolCatalogEntry
from app.api.ratelimit import limit_api_requests
from app.integrations.registry import PROVIDER_CLASSES
from app.integrations.runtime import CONNECTED_PREFIX
from app.security import tool_policy_store
from app.security.tool_policy import check_requested_names
from app.tools.catalog import STALE_AFTER
from app.tools.mail import TOOL_INFO as EMAIL_TOOL_INFO

router = APIRouter(prefix="/v1/tools", tags=["tools"], dependencies=[Depends(limit_api_requests)])


class ToolRead(BaseModel):
    name: str
    kind: str  # "tool" | "connected" | "email"
    description: str
    permissions: list[str] = []
    parameters: dict = {}
    allowed: bool = True
    refusal: str | None = None
    # A tool no worker has reported for a while (STALE_AFTER).
    stale: bool = False


@router.get("", response_model=list[ToolRead])
async def list_tools(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> list[ToolRead]:
    policy = await tool_policy_store.get_policy(session, user.org_id)
    provider_tools = {name: list(cls.tool_names) for name, cls in PROVIDER_CLASSES.items()}

    def refusal(name: str, permissions: list[str] | None = None) -> str | None:
        if policy is None or policy.is_unrestricted():
            return None
        reasons = check_requested_names(policy, [name], provider_tools)
        if reasons:
            return reasons[0]
        blocked = sorted(set(permissions or []) & set(policy.denied_permissions))
        if blocked:
            return f"needs {', '.join(blocked)}, which this org's tool policy doesn't allow"
        return None

    now = datetime.now(timezone.utc)
    tools: list[ToolRead] = []
    entries = (
        await session.scalars(select(ToolCatalogEntry).order_by(ToolCatalogEntry.name))
    ).all()
    listed = {entry.name for entry in entries}
    for entry in entries:
        seen_at = (
            entry.seen_at if entry.seen_at.tzinfo else entry.seen_at.replace(tzinfo=timezone.utc)
        )
        reason = refusal(entry.name, list(entry.permissions or []))
        tools.append(
            ToolRead(
                name=entry.name,
                kind="tool",
                description=entry.description,
                permissions=list(entry.permissions or []),
                parameters=entry.parameters or {},
                allowed=reason is None,
                refusal=reason,
                stale=now - seen_at > STALE_AFTER,
            )
        )
    for name, (description, parameters, permissions) in EMAIL_TOOL_INFO.items():
        if name in listed:
            continue  # a worker's own tool of that name wins, as in a run
        reason = refusal(name, sorted(permissions))
        tools.append(
            ToolRead(
                name=name,
                kind="email",
                description=description,
                permissions=sorted(permissions),
                parameters=parameters,
                allowed=reason is None,
                refusal=reason,
            )
        )
    for provider, cls in PROVIDER_CLASSES.items():
        name = f"{CONNECTED_PREFIX}{provider}"
        reason = refusal(name)
        tools.append(
            ToolRead(
                name=name,
                kind="connected",
                description=(
                    f"Every {cls.display_name} tool, as the person who starts the run: "
                    + ", ".join(cls.tool_names)
                ),
                allowed=reason is None,
                refusal=reason,
            )
        )
    tools.append(
        ToolRead(
            name=f"{CONNECTED_PREFIX}*",
            kind="connected",
            description="Every service the person who starts the run has connected",
        )
    )
    return tools
