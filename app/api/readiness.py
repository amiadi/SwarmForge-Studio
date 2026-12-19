"""Whether a swarm can run, and if not, what's missing.

The run form asks before the person presses the button
(`GET /v1/swarms/{id}/readiness`), so a run that would be refused is
never started: the button is off, with each reason and where to fix it.
The same checks the run would hit (app/api/service.py `start_run`):

- `no_access`: the caller's level on the swarm is below "run".
- `no_agents`: the swarm has no agents.
- `no_model_key`: the space has no saved model key at all.
- `no_default_key`: keys are saved but none is the default, and the
  form chose none.
- `key_not_found`: the key the form chose isn't this space's.
- `tool_refused`: the org's tool policy rules out a tool an agent has
  (one item per refusal).

`fix` says where it's fixed (a page of the interface), and whether the
caller can fix it there themselves (`can_fix`); when they can't, the
page says whom to ask.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.api import access, model_credentials
from app.api.auth import AuthContext, is_personal
from app.api.models import SwarmDefinition
from app.security import tool_policy_store


@dataclass(frozen=True)
class Missing:
    code: str
    detail: str | None
    fix: str
    can_fix: bool


@dataclass(frozen=True)
class Readiness:
    level: str | None
    missing: list[Missing] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return not self.missing


async def check(
    session: AsyncSession,
    user: AuthContext,
    swarm: SwarmDefinition,
    level: str | None,
    credential_id: str | None = None,
) -> Readiness:
    personal = is_personal(user)
    can_edit = access.at_least(level, "edit")
    manages_keys = personal or user.has_role_at_least("editor")
    admin = not personal and user.has_role_at_least("admin")
    missing: list[Missing] = []

    if not access.at_least(level, "run"):
        missing.append(Missing("no_access", level, f"/swarms/{swarm.id}", False))
    if not swarm.agents:
        missing.append(Missing("no_agents", None, f"/swarms/{swarm.id}", can_edit))

    keys = await model_credentials.list_for_scope(session, user.org_id)
    if credential_id:
        if not any(k.id == credential_id for k in keys):
            missing.append(Missing("key_not_found", None, "/keys", manages_keys))
    elif not keys:
        missing.append(Missing("no_model_key", None, "/keys", manages_keys))
    elif not any(k.is_default for k in keys):
        missing.append(Missing("no_default_key", None, "/keys", manages_keys))

    policy = await tool_policy_store.get_policy(session, swarm.org_id)
    for refusal in tool_policy_store.refusals_for_agents(policy, swarm.agents or []):
        missing.append(Missing("tool_refused", refusal, "/policy", admin))
    return Readiness(level, missing)
