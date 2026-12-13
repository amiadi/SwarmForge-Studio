"""Reading and writing an org's tool policy (table `org_tool_policies`)."""

from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.security.models import OrgToolPolicy
from app.security.tool_policy import ToolPolicy, check_requested_names


async def get_policy(session: AsyncSession, org_id: str) -> ToolPolicy | None:
    row = await session.get(OrgToolPolicy, org_id)
    return ToolPolicy.from_dict(row.policy) if row else None


async def set_policy(
    session: AsyncSession, org_id: str, policy: ToolPolicy, updated_by: str | None
) -> OrgToolPolicy:
    row = await session.get(OrgToolPolicy, org_id)
    now = datetime.now(timezone.utc)
    if row is None:
        row = OrgToolPolicy(org_id=org_id, policy=policy.to_dict(), updated_by=updated_by)
        session.add(row)
    else:
        row.policy = policy.to_dict()
        row.updated_by = updated_by
    row.updated_at = now
    await session.commit()
    await session.refresh(row)
    return row


async def delete_policy(session: AsyncSession, org_id: str) -> bool:
    row = await session.get(OrgToolPolicy, org_id)
    if row is None:
        return False
    await session.delete(row)
    await session.commit()
    return True


def refusals_for_agents(policy: ToolPolicy | None, agents: list[dict]) -> list[str]:
    """Every refusal for a swarm's agents' `tool_names` under `policy`."""
    if policy is None or policy.is_unrestricted():
        return []
    from app.integrations.registry import PROVIDER_CLASSES

    provider_tools = {name: list(cls.tool_names) for name, cls in PROVIDER_CLASSES.items()}
    refusals: list[str] = []
    for agent in agents:
        for reason in check_requested_names(policy, agent.get("tool_names") or [], provider_tools):
            refusals.append(f"agent {agent.get('name')!r}: {reason}")
    return refusals
