"""Who may do what with a swarm: teams, grants and the org role ceiling.

Each person has one of four levels on a swarm, or none:

- `view`: see the swarm and its runs' results;
- `run`: also start runs, stop the runs they started, and keep schedules
  of their own;
- `edit`: also change its agents and settings, stop anyone's run, manage
  anyone's schedule, and see every run's full trace (what each tool got
  and returned);
- `own`: also manage who has access, its owner team and its sponsor, and
  delete it.

Where a level comes from (the highest one wins):

- a grant to the person, to a team they are in, or to the whole org
  (`ResourceGrant`), unless it has expired;
- the swarm's sponsor: `own`;
- the swarm's owner team: members get `edit`, its maintainers `own`;
- the org default, when the swarm's visibility is "org": `org_level`,
  or for "by_role" (every swarm made before teams) the person's role:
  viewer → view, editor → edit, admin → own;
- an org admin: `own`, except on a "restricted" swarm, where an admin
  needs a grant like anyone else (`POST .../access/join` adds one and
  says so in the audit log).

On a "restricted" swarm only grants and the sponsor count: not the org
default, not the owner team and not the admin role.

Whatever the source, the org role is a ceiling: a viewer gets at most
`run`, an editor and an admin at most `own`. A personal API key counts
as its own role. In a personal space (no org) its one user owns
everything, as before.

A swarm the caller has no level on answers 404, the same as a swarm
that doesn't exist; a level too low for the action answers 403.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from fastapi import HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import PERSONAL_ORG_PREFIX, ROLE_RANK, AuthContext, is_personal
from app.api.models import ResourceGrant, SwarmDefinition, Team, TeamMember

LEVELS = ("view", "run", "edit", "own")
LEVEL_RANK = {level: rank for rank, level in enumerate(LEVELS)}
VISIBILITIES = ("private", "org", "restricted")
ORG_LEVELS = ("view", "run", "edit", "by_role")
# The most a role can be given on any swarm.
ROLE_CEILING = {"viewer": "run", "editor": "own", "admin": "own"}
# "by_role": how every swarm worked before teams.
BY_ROLE = {"viewer": "view", "editor": "edit", "admin": "own"}

SWARM = "swarm"
PERSONAL_PREFIX = PERSONAL_ORG_PREFIX
PRINCIPAL_TYPES = ("user", "team", "org")


def at_least(level: str | None, minimum: str) -> bool:
    return level is not None and LEVEL_RANK[level] >= LEVEL_RANK[minimum]


def _higher(a: str | None, b: str | None) -> str | None:
    if a is None:
        return b
    if b is None:
        return a
    return a if LEVEL_RANK[a] >= LEVEL_RANK[b] else b


def _lower(a: str, b: str) -> str:
    return a if LEVEL_RANK[a] <= LEVEL_RANK[b] else b


def top_role(roles: frozenset[str] | set[str] | tuple[str, ...]) -> str | None:
    ranked = [role for role in roles if role in ROLE_RANK]
    return max(ranked, key=lambda role: ROLE_RANK[role]) if ranked else None


def ceiling(role: str | None) -> str | None:
    return ROLE_CEILING.get(role) if role else None


@dataclass(frozen=True)
class Source:
    """One reason someone has a level: "grant" (to the person, a team or
    the org), "sponsor", "owner_team", "maintainer", "org_default" or
    "admin"."""

    kind: str
    level: str
    detail: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Access:
    """A person's level on one swarm, and why. `level` is after the role
    ceiling; `uncapped` before it."""

    level: str | None
    uncapped: str | None
    sources: tuple[Source, ...]
    role: str | None


@dataclass(frozen=True)
class Person:
    """Who access is worked out for: a user, their org role and the
    teams they're in."""

    user_id: str
    role: str | None
    team_ids: frozenset[str]
    maintains: frozenset[str]
    personal: bool = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _live(grant: ResourceGrant, now: datetime) -> bool:
    if grant.expires_at is None:
        return True
    expires = grant.expires_at
    if expires.tzinfo is None:  # SQLite hands it back without one
        expires = expires.replace(tzinfo=timezone.utc)
    return expires > now


async def person(session: AsyncSession, org_id: str, user_id: str, role: str | None) -> Person:
    rows = await session.execute(
        select(TeamMember.team_id, TeamMember.maintainer)
        .join(Team, Team.id == TeamMember.team_id)
        .where(Team.org_id == org_id, TeamMember.user_id == user_id)
    )
    teams, maintains = set(), set()
    for team_id, maintainer in rows:
        teams.add(team_id)
        if maintainer:
            maintains.add(team_id)
    return Person(user_id, role, frozenset(teams), frozenset(maintains))


async def caller(session: AsyncSession, user: AuthContext) -> Person:
    """The person behind a request."""
    if is_personal(user):
        return Person(
            user.user_id,
            top_role(user.roles) if user.api_key_id else "admin",
            frozenset(),
            frozenset(),
            personal=True,
        )
    return await person(session, user.org_id, user.user_id, top_role(user.roles))


async def _grants_for(
    session: AsyncSession, org_id: str, who: Person, swarm_ids: list[str] | None
) -> list[ResourceGrant]:
    principals = [
        (ResourceGrant.principal_type == "user") & (ResourceGrant.principal_id == who.user_id),
        (ResourceGrant.principal_type == "org") & (ResourceGrant.principal_id == org_id),
    ]
    if who.team_ids:
        principals.append(
            (ResourceGrant.principal_type == "team") & ResourceGrant.principal_id.in_(who.team_ids)
        )
    query = select(ResourceGrant).where(
        ResourceGrant.org_id == org_id,
        ResourceGrant.resource_type == SWARM,
        or_(*principals),
    )
    if swarm_ids is not None:
        query = query.where(ResourceGrant.resource_id.in_(swarm_ids))
    return list((await session.scalars(query)).all())


def work_out(
    swarm: SwarmDefinition, who: Person, grants: list[ResourceGrant], now: datetime
) -> Access:
    if who.personal:
        # Their own space: they own it all. A key there keeps its role's
        # reach, as before teams.
        level = BY_ROLE.get(who.role) if who.role else None
        return Access(level, "own", (Source("personal", "own"),), who.role)

    sources: list[Source] = []
    restricted = swarm.visibility == "restricted"
    for grant in grants:
        if not _live(grant, now):
            continue
        sources.append(
            Source(
                "grant",
                grant.level,
                {
                    "grant_id": grant.id,
                    "principal_type": grant.principal_type,
                    "principal_id": grant.principal_id,
                    "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
                },
            )
        )
    if swarm.sponsor_id and swarm.sponsor_id == who.user_id:
        sources.append(Source("sponsor", "own"))
    if not restricted:
        if swarm.owner_team_id and swarm.owner_team_id in who.team_ids:
            if swarm.owner_team_id in who.maintains:
                sources.append(Source("maintainer", "own", {"team_id": swarm.owner_team_id}))
            else:
                sources.append(Source("owner_team", "edit", {"team_id": swarm.owner_team_id}))
        if swarm.visibility == "org" and who.role:
            default = BY_ROLE[who.role] if swarm.org_level == "by_role" else swarm.org_level
            sources.append(Source("org_default", default, {"org_level": swarm.org_level}))
        if who.role == "admin":
            sources.append(Source("admin", "own"))

    uncapped: str | None = None
    for source in sources:
        uncapped = _higher(uncapped, source.level)
    cap = ceiling(who.role)
    level = _lower(uncapped, cap) if uncapped and cap else None
    return Access(level, uncapped, tuple(sources), who.role)


async def access_to(session: AsyncSession, swarm: SwarmDefinition, who: Person) -> Access:
    grants = [] if who.personal else await _grants_for(session, swarm.org_id, who, [swarm.id])
    return work_out(swarm, who, grants, _now())


async def levels(session: AsyncSession, org_id: str, who: Person) -> dict[str, Access]:
    """`who`'s access to every swarm in `org_id` they have any level on."""
    swarms = list(
        (
            await session.scalars(select(SwarmDefinition).where(SwarmDefinition.org_id == org_id))
        ).all()
    )
    if not swarms:
        return {}
    grants = [] if who.personal else await _grants_for(session, org_id, who, None)
    by_swarm: dict[str, list[ResourceGrant]] = {}
    for grant in grants:
        by_swarm.setdefault(grant.resource_id, []).append(grant)
    now = _now()
    found = {}
    for swarm in swarms:
        access = work_out(swarm, who, by_swarm.get(swarm.id, []), now)
        if access.level is not None:
            found[swarm.id] = access
    return found


async def visible_swarm_ids(session: AsyncSession, user: AuthContext) -> set[str]:
    return set(await levels(session, user.org_id, await caller(session, user)))


def can_see_trace(level: str | None, started_by: str | None, user_id: str) -> bool:
    """A run's full trace (every tool call's input and output): editors
    and owners, and whoever started the run."""
    if level is None:
        return False
    return at_least(level, "edit") or (started_by is not None and started_by == user_id)


async def require(
    session: AsyncSession,
    request: Request,
    user: AuthContext,
    swarm_id: str,
    minimum: str,
) -> tuple[SwarmDefinition, Access]:
    """The swarm and the caller's access to it: 404 when the caller has
    no level on it (or it doesn't exist), 403 (audited) when it's lower
    than `minimum`."""
    swarm = await session.get(SwarmDefinition, swarm_id)
    if swarm is None or swarm.org_id != user.org_id:
        raise HTTPException(status_code=404, detail=f"no swarm definition with id {swarm_id!r}")
    access = await access_to(session, swarm, await caller(session, user))
    if access.level is None:
        raise HTTPException(status_code=404, detail=f"no swarm definition with id {swarm_id!r}")
    if not at_least(access.level, minimum):
        await deny(request, user, swarm_id, minimum, access.level)
    return swarm, access


async def deny(
    request: Request, user: AuthContext, swarm_id: str, minimum: str, level: str | None
) -> None:
    from app.security.audit import OUTCOME_DENIED, audit_user_action

    await audit_user_action(
        request,
        user,
        "authz.denied",
        outcome=OUTCOME_DENIED,
        resource_type=SWARM,
        resource_id=swarm_id,
        details={
            "method": request.method,
            "path": request.url.path,
            "required": f"swarm:{minimum}",
            "has": f"swarm:{level}",
        },
    )
    raise HTTPException(
        status_code=403,
        detail=f"this needs {minimum!r} access to the swarm; you have {level!r}",
    )
