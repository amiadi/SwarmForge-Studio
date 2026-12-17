"""Teams, team members and swarm grants: the stored side of
app/api/access.py.

A team belongs to one org and is a named list of its members; some of
them are maintainers. Org admins create and delete teams; admins and a
team's maintainers manage its members. A team gives nobody power of its
own: what it brings is the grants made to it and the swarms it owns.

When someone leaves the org (`DELETE /v1/members/{id}`), `forget_person`
takes them out of every team, removes the grants made to them, and
clears them as sponsor of any swarm, so nothing is left in their name.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.access import SWARM
from app.api.models import ResourceGrant, SwarmDefinition, Team, TeamMember


class TeamNotFound(LookupError):
    pass


class TeamNameTaken(ValueError):
    pass


class GrantNotFound(LookupError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def list_teams(session: AsyncSession, org_id: str) -> list[Team]:
    return list(
        (
            await session.scalars(
                select(Team).where(Team.org_id == org_id).order_by(func.lower(Team.name))
            )
        ).all()
    )


async def member_counts(session: AsyncSession, team_ids: list[str]) -> dict[str, int]:
    if not team_ids:
        return {}
    rows = await session.execute(
        select(TeamMember.team_id, func.count())
        .where(TeamMember.team_id.in_(team_ids))
        .group_by(TeamMember.team_id)
    )
    return {team_id: int(count) for team_id, count in rows}


async def swarm_counts(session: AsyncSession, team_ids: list[str]) -> dict[str, int]:
    if not team_ids:
        return {}
    rows = await session.execute(
        select(SwarmDefinition.owner_team_id, func.count())
        .where(SwarmDefinition.owner_team_id.in_(team_ids))
        .group_by(SwarmDefinition.owner_team_id)
    )
    return {str(team_id): int(count) for team_id, count in rows}


async def get_team(session: AsyncSession, org_id: str, team_id: str) -> Team:
    team = await session.get(Team, team_id)
    if team is None or team.org_id != org_id:
        raise TeamNotFound(f"no team with id {team_id!r}")
    return team


async def members(session: AsyncSession, team_id: str) -> list[TeamMember]:
    return list(
        (
            await session.scalars(
                select(TeamMember)
                .where(TeamMember.team_id == team_id)
                .order_by(TeamMember.maintainer.desc(), TeamMember.created_at)
            )
        ).all()
    )


async def membership(session: AsyncSession, team_id: str, user_id: str) -> TeamMember | None:
    return await session.get(TeamMember, (team_id, user_id))


async def create_team(
    session: AsyncSession, org_id: str, name: str, description: str | None, created_by: str
) -> Team:
    now = _now()
    team = Team(
        org_id=org_id,
        name=name,
        description=description,
        created_by=created_by,
        created_at=now,
        updated_at=now,
    )
    session.add(team)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise TeamNameTaken(f"a team named {name!r} already exists") from exc
    await session.refresh(team)
    return team


async def update_team(session: AsyncSession, team: Team, changes: dict) -> list[str]:
    changed = sorted(k for k, v in changes.items() if getattr(team, k) != v)
    if not changed:
        return []
    for key in changed:
        setattr(team, key, changes[key])
    team.updated_at = _now()
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise TeamNameTaken(f"a team named {changes.get('name')!r} already exists") from exc
    await session.refresh(team)
    return changed


async def delete_team(session: AsyncSession, team: Team) -> dict:
    """Deletes the team, its memberships and the grants made to it. The
    swarms it owned keep going, with no owner team."""
    owned = list(
        (
            await session.scalars(
                select(SwarmDefinition.id).where(SwarmDefinition.owner_team_id == team.id)
            )
        ).all()
    )
    await session.execute(
        update(SwarmDefinition)
        .where(SwarmDefinition.owner_team_id == team.id)
        .values(owner_team_id=None)
        .execution_options(synchronize_session=False)
    )
    grants = await session.execute(
        delete(ResourceGrant)
        .where(ResourceGrant.principal_type == "team", ResourceGrant.principal_id == team.id)
        .execution_options(synchronize_session=False)
    )
    await session.execute(delete(TeamMember).where(TeamMember.team_id == team.id))
    await session.delete(team)
    await session.commit()
    return {"swarms_unowned": owned, "grants_removed": int(getattr(grants, "rowcount", 0) or 0)}


async def add_member(
    session: AsyncSession, team: Team, user_id: str, maintainer: bool, added_by: str
) -> TeamMember:
    """Adds `user_id`, or sets whether they maintain the team if they're
    in it already."""
    row = await membership(session, team.id, user_id)
    if row is None:
        row = TeamMember(
            team_id=team.id,
            user_id=user_id,
            maintainer=maintainer,
            added_by=added_by,
            created_at=_now(),
        )
        session.add(row)
    else:
        row.maintainer = maintainer
    await session.commit()
    await session.refresh(row)
    return row


async def remove_member(session: AsyncSession, row: TeamMember) -> None:
    await session.delete(row)
    await session.commit()


@dataclass(frozen=True)
class Forgotten:
    teams: list[str]
    grants: list[str]
    sponsored: list[str]

    def __bool__(self) -> bool:
        return bool(self.teams or self.grants or self.sponsored)


async def forget_person(session: AsyncSession, org_id: str, user_id: str) -> Forgotten:
    """Takes a person who left the org out of its teams, removes the
    grants made to them and clears them as sponsor."""
    team_ids = list(
        (
            await session.scalars(
                select(TeamMember.team_id)
                .join(Team, Team.id == TeamMember.team_id)
                .where(Team.org_id == org_id, TeamMember.user_id == user_id)
            )
        ).all()
    )
    if team_ids:
        await session.execute(
            delete(TeamMember)
            .where(TeamMember.user_id == user_id, TeamMember.team_id.in_(team_ids))
            .execution_options(synchronize_session=False)
        )
    grant_ids = list(
        (
            await session.scalars(
                select(ResourceGrant.id).where(
                    ResourceGrant.org_id == org_id,
                    ResourceGrant.principal_type == "user",
                    ResourceGrant.principal_id == user_id,
                )
            )
        ).all()
    )
    if grant_ids:
        await session.execute(
            delete(ResourceGrant)
            .where(ResourceGrant.id.in_(grant_ids))
            .execution_options(synchronize_session=False)
        )
    sponsored = list(
        (
            await session.scalars(
                select(SwarmDefinition.id).where(
                    SwarmDefinition.org_id == org_id, SwarmDefinition.sponsor_id == user_id
                )
            )
        ).all()
    )
    if sponsored:
        await session.execute(
            update(SwarmDefinition)
            .where(SwarmDefinition.id.in_(sponsored))
            .values(sponsor_id=None)
            .execution_options(synchronize_session=False)
        )
    await session.commit()
    return Forgotten(team_ids, grant_ids, sponsored)


# --- grants on swarms --------------------------------------------------------


async def swarm_grants(session: AsyncSession, swarm_id: str) -> list[ResourceGrant]:
    return list(
        (
            await session.scalars(
                select(ResourceGrant)
                .where(ResourceGrant.resource_type == SWARM, ResourceGrant.resource_id == swarm_id)
                .order_by(ResourceGrant.created_at)
            )
        ).all()
    )


async def put_grant(
    session: AsyncSession,
    swarm: SwarmDefinition,
    principal_type: str,
    principal_id: str,
    level: str,
    *,
    expires_at: datetime | None,
    reason: str | None,
    granted_by: str,
) -> tuple[ResourceGrant, ResourceGrant | None]:
    """Gives `principal` `level` on `swarm`, replacing a grant they had.
    Returns the grant and a copy of the one it replaced."""
    existing = await session.scalar(
        select(ResourceGrant).where(
            ResourceGrant.resource_type == SWARM,
            ResourceGrant.resource_id == swarm.id,
            ResourceGrant.principal_type == principal_type,
            ResourceGrant.principal_id == principal_id,
        )
    )
    before = None
    if existing is not None:
        before = ResourceGrant(
            id=existing.id,
            org_id=existing.org_id,
            resource_type=existing.resource_type,
            resource_id=existing.resource_id,
            principal_type=existing.principal_type,
            principal_id=existing.principal_id,
            level=existing.level,
            expires_at=existing.expires_at,
            reason=existing.reason,
            granted_by=existing.granted_by,
            created_at=existing.created_at,
        )
        existing.level = level
        existing.expires_at = expires_at
        existing.reason = reason
        existing.granted_by = granted_by
        existing.created_at = _now()
        grant = existing
    else:
        grant = ResourceGrant(
            org_id=swarm.org_id,
            resource_type=SWARM,
            resource_id=swarm.id,
            principal_type=principal_type,
            principal_id=principal_id,
            level=level,
            expires_at=expires_at,
            reason=reason,
            granted_by=granted_by,
            created_at=_now(),
        )
        session.add(grant)
    await session.commit()
    await session.refresh(grant)
    return grant, before


async def get_grant(session: AsyncSession, swarm_id: str, grant_id: str) -> ResourceGrant:
    grant = await session.get(ResourceGrant, grant_id)
    if grant is None or grant.resource_type != SWARM or grant.resource_id != swarm_id:
        raise GrantNotFound(f"no grant with id {grant_id!r} on this swarm")
    return grant


async def delete_grant(session: AsyncSession, grant: ResourceGrant) -> None:
    await session.delete(grant)
    await session.commit()


async def delete_swarm_grants(session: AsyncSession, swarm_id: str) -> None:
    """With the swarm: no grant is left behind for a swarm that's gone."""
    await session.execute(
        delete(ResourceGrant)
        .where(ResourceGrant.resource_type == SWARM, ResourceGrant.resource_id == swarm_id)
        .execution_options(synchronize_session=False)
    )
