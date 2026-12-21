"""Who may use a swarm (app/api/access.py), and changing it.

`/v1/swarms/{id}/access`:

- `GET`: the caller's own level and why; owners also get the grants.
- `PATCH` (owner): visibility, the org default level, owner team, sponsor.
- `POST /grants` (owner): give a person, a team or the whole org a level,
  with an optional expiry and reason. Nobody grants more than they hold.
- `DELETE /grants/{grant_id}` (owner).
- `POST /join` (org admin, restricted swarms only): an admin adds
  themselves, with a reason, in the open; the audit log says so.
- `GET /effective` (owner): everyone named on the swarm and their level,
  and what everybody else in the org gets by role.

`/v1/access`:

- `GET /me`: every swarm the caller can use, and why.
- `GET /users/{user_id}` (org admin): the same for anyone in the org.
- `GET /swarms` (org admin): every swarm in the org, without agents, so a
  restricted one can be found and joined.

Changes need a signed-in person, not an API key, and are in the audit log
(`swarm.access.*`).
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import access, api_key_owners
from app.api import teams as store
from app.api.access import LEVEL_RANK, Access, Person
from app.api.auth import (
    AuthContext,
    is_personal,
    reject_api_key,
    require_role,
    require_role_or_personal,
)
from app.api.db import get_session
from app.api.models import ResourceGrant, SwarmDefinition, Team, TeamMember
from app.api.ratelimit import limit_api_requests
from app.api.routers.teams import check_org_member
from app.api.schemas import (
    AccessJoin,
    AccessSourceRead,
    GrantCreate,
    GrantRead,
    MyAccessRead,
    PersonAccessRead,
    SwarmAccessRead,
    SwarmAccessUpdate,
    SwarmDirectoryEntry,
    SwarmEffectiveRead,
    SwarmLevelRead,
)
from app.security.audit import audit_user_action

swarm_router = APIRouter(
    prefix="/v1/swarms/{swarm_id}/access",
    tags=["access"],
    dependencies=[Depends(limit_api_requests)],
)
router = APIRouter(prefix="/v1/access", tags=["access"], dependencies=[Depends(limit_api_requests)])


def _sources(found: Access) -> list[AccessSourceRead]:
    return [AccessSourceRead(kind=s.kind, level=s.level, detail=s.detail) for s in found.sources]


def _grant_read(grant: ResourceGrant) -> GrantRead:
    expires = grant.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    active = expires is None or expires > datetime.now(timezone.utc)
    return GrantRead.model_validate(grant).model_copy(update={"active": active})


def _grant_details(grant: ResourceGrant) -> dict:
    return {
        "swarm_id": grant.resource_id,
        "principal_type": grant.principal_type,
        "principal_id": grant.principal_id,
        "level": grant.level,
        "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
        "reason": grant.reason,
    }


async def _no_personal(user: AuthContext) -> None:
    if is_personal(user):
        raise HTTPException(
            status_code=409,
            detail="a personal space has only you in it, so there's no access to share",
        )


async def _team_in_org(session: AsyncSession, user: AuthContext, team_id: str) -> Team:
    try:
        return await store.get_team(session, user.org_id, team_id)
    except store.TeamNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def _view(swarm: SwarmDefinition, found: Access, session: AsyncSession) -> SwarmAccessRead:
    manage = access.at_least(found.level, "own")
    grants = [_grant_read(g) for g in await store.swarm_grants(session, swarm.id)] if manage else []
    return SwarmAccessRead(
        swarm_id=swarm.id,
        visibility=swarm.visibility,  # type: ignore[arg-type]
        org_level=swarm.org_level,  # type: ignore[arg-type]
        owner_team_id=swarm.owner_team_id,
        sponsor_id=swarm.sponsor_id,
        my_access=found.level,  # type: ignore[arg-type]
        my_sources=_sources(found),
        my_uncapped=found.uncapped if found.uncapped != found.level else None,  # type: ignore[arg-type]
        can_manage=manage,
        grants=grants,
    )


@swarm_router.get("", response_model=SwarmAccessRead)
async def get_access(
    swarm_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> SwarmAccessRead:
    swarm, found = await access.require(session, request, user, swarm_id, "view")
    return await _view(swarm, found, session)


@swarm_router.patch("", response_model=SwarmAccessRead)
async def update_access(
    swarm_id: str,
    data: SwarmAccessUpdate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> SwarmAccessRead:
    await _no_personal(user)
    await reject_api_key(request, user, "change who may use a swarm")
    swarm, _ = await access.require(session, request, user, swarm_id, "own")
    fields = data.model_fields_set
    if "owner_team_id" in fields and data.owner_team_id is not None:
        await _team_in_org(session, user, data.owner_team_id)
        if (
            not user.has_role_at_least("admin")
            and (await store.membership(session, data.owner_team_id, user.user_id)) is None
        ):
            raise HTTPException(
                status_code=403,
                detail="only an org admin can give a swarm to a team they're not in",
            )
    if "sponsor_id" in fields and data.sponsor_id is not None:
        await check_org_member(user.org_id, data.sponsor_id)
    before = {
        "visibility": swarm.visibility,
        "org_level": swarm.org_level,
        "owner_team_id": swarm.owner_team_id,
        "sponsor_id": swarm.sponsor_id,
    }
    after = before | {name: getattr(data, name) for name in fields}
    changed = sorted(k for k in after if after[k] != before[k])
    if changed:
        for key in changed:
            setattr(swarm, key, after[key])
        swarm.updated_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(swarm)
        await audit_user_action(
            request,
            user,
            "swarm.access.update",
            resource_type="swarm",
            resource_id=swarm.id,
            details={
                "changed": changed,
                "from": {k: before[k] for k in changed},
                "to": {k: after[k] for k in changed},
            },
        )
    found = await access.access_to(session, swarm, await access.caller(session, user))
    return await _view(swarm, found, session)


@swarm_router.post("/grants", response_model=GrantRead, status_code=201)
async def add_grant(
    swarm_id: str,
    data: GrantCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> GrantRead:
    """Gives a person, a team or the whole org a level on the swarm. A
    principal's second grant replaces the first."""
    await _no_personal(user)
    await reject_api_key(request, user, "change who may use a swarm")
    swarm, found = await access.require(session, request, user, swarm_id, "own")
    if found.level is None or LEVEL_RANK[data.level] > LEVEL_RANK[found.level]:
        raise HTTPException(status_code=403, detail="you can't grant more than you hold")
    if data.expires_at is not None:
        expires = data.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= datetime.now(timezone.utc):
            raise HTTPException(status_code=400, detail="expires_at must be in the future")
    if data.principal_type == "org":
        principal_id = user.org_id
        if data.principal_id not in (None, user.org_id):
            raise HTTPException(status_code=400, detail="an org grant is for this org only")
    elif not data.principal_id:
        raise HTTPException(status_code=400, detail="principal_id is required")
    elif data.principal_type == "team":
        principal_id = (await _team_in_org(session, user, data.principal_id)).id
    else:
        principal_id = data.principal_id
        await check_org_member(user.org_id, principal_id)
    grant, before = await store.put_grant(
        session,
        swarm,
        data.principal_type,
        principal_id,
        data.level,
        expires_at=data.expires_at,
        reason=data.reason,
        granted_by=user.user_id,
    )
    details = _grant_details(grant)
    if before is not None:
        details["replaced"] = {"level": before.level, "expires_at": _iso(before.expires_at)}
    await audit_user_action(
        request,
        user,
        "swarm.access.grant",
        resource_type="swarm",
        resource_id=swarm.id,
        details={"grant_id": grant.id} | details,
    )
    return _grant_read(grant)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@swarm_router.delete("/grants/{grant_id}", status_code=204)
async def remove_grant(
    swarm_id: str,
    grant_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> Response:
    await _no_personal(user)
    await reject_api_key(request, user, "change who may use a swarm")
    swarm, _ = await access.require(session, request, user, swarm_id, "own")
    try:
        grant = await store.get_grant(session, swarm.id, grant_id)
    except store.GrantNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    details = _grant_details(grant)
    await store.delete_grant(session, grant)
    await audit_user_action(
        request,
        user,
        "swarm.access.revoke",
        resource_type="swarm",
        resource_id=swarm.id,
        details={"grant_id": grant_id} | details,
    )
    return Response(status_code=204)


@swarm_router.post("/join", response_model=SwarmAccessRead)
async def admin_join(
    swarm_id: str,
    data: AccessJoin,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("admin")),
) -> SwarmAccessRead:
    """An org admin adds themselves to a restricted swarm as an owner,
    with a reason. The audit log says so (`swarm.access.admin_join`)."""
    await reject_api_key(request, user, "join a restricted swarm")
    swarm = await session.get(SwarmDefinition, swarm_id)
    if swarm is None or swarm.org_id != user.org_id:
        raise HTTPException(status_code=404, detail=f"no swarm definition with id {swarm_id!r}")
    if swarm.visibility != "restricted":
        raise HTTPException(
            status_code=409, detail="only a restricted swarm needs this; admins own the others"
        )
    grant, _ = await store.put_grant(
        session,
        swarm,
        "user",
        user.user_id,
        "own",
        expires_at=None,
        reason=data.reason,
        granted_by=user.user_id,
    )
    await audit_user_action(
        request,
        user,
        "swarm.access.admin_join",
        resource_type="swarm",
        resource_id=swarm.id,
        details={"grant_id": grant.id, "name": swarm.name, "reason": data.reason},
    )
    found = await access.access_to(session, swarm, await access.caller(session, user))
    return await _view(swarm, found, session)


async def _role_of(org_id: str, user_id: str) -> str | None:
    """Their org role from Zitadel, or None when it can't be asked."""
    try:
        found = await api_key_owners.owner(org_id, user_id)
    except api_key_owners.OwnerCheckUnavailable:
        return None
    if found is None or found.state == "gone":
        return None
    return found.role


def _person_read(who: Person, found: Access, known_role: bool) -> PersonAccessRead:
    # Without the person's role the ceiling can't be applied: show the
    # level before it.
    level = found.level if known_role else found.uncapped
    return PersonAccessRead(
        user_id=who.user_id,
        role=who.role,
        level=level,  # type: ignore[arg-type]
        sources=_sources(found),
    )


@swarm_router.get("/effective", response_model=SwarmEffectiveRead)
async def effective_access(
    swarm_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> SwarmEffectiveRead:
    """Everyone named on the swarm (grants to people, members of granted
    teams and of the owner team, the sponsor) and their level; and what
    everybody else in the org gets by role. A person's role comes from
    Zitadel when the server can ask it; without it the level is shown
    before the role ceiling."""
    await _no_personal(user)
    swarm, _ = await access.require(session, request, user, swarm_id, "own")
    grants = await store.swarm_grants(session, swarm.id)
    named: set[str] = {g.principal_id for g in grants if g.principal_type == "user"}
    team_ids = {g.principal_id for g in grants if g.principal_type == "team"}
    if swarm.owner_team_id:
        team_ids.add(swarm.owner_team_id)
    if team_ids:
        named |= set(
            (
                await session.scalars(
                    select(TeamMember.user_id).where(TeamMember.team_id.in_(team_ids))
                )
            ).all()
        )
    if swarm.sponsor_id:
        named.add(swarm.sponsor_id)
    people = []
    for user_id in sorted(named)[:200]:
        role = (
            access.top_role(user.roles)
            if user_id == user.user_id
            else await _role_of(user.org_id, user_id)
        )
        who = await access.person(session, user.org_id, user_id, role)
        found = await access.access_to(session, swarm, who)
        people.append(_person_read(who, found, role is not None))
    people.sort(key=lambda p: (-(LEVEL_RANK[p.level] if p.level else -1), p.user_id))
    everyone_else = {}
    for role in ("viewer", "editor", "admin"):
        nobody = Person("", role, frozenset(), frozenset())
        everyone_else[role] = access.work_out(swarm, nobody, _org_grants(grants), _now()).level
    return SwarmEffectiveRead(swarm_id=swarm.id, people=people, everyone_else=everyone_else)  # type: ignore[arg-type]


def _org_grants(grants: list[ResourceGrant]) -> list[ResourceGrant]:
    return [g for g in grants if g.principal_type == "org"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _levels_read(
    session: AsyncSession, user: AuthContext, who: Person, known_role: bool
) -> MyAccessRead:
    found = await access.levels(session, user.org_id, who)
    names: dict[str, str] = {
        row[0]: row[1]
        for row in (
            await session.execute(
                select(SwarmDefinition.id, SwarmDefinition.name).where(
                    SwarmDefinition.org_id == user.org_id
                )
            )
        ).all()
    }
    team_names: dict[str, str] = (
        {
            row[0]: row[1]
            for row in (
                await session.execute(select(Team.id, Team.name).where(Team.id.in_(who.team_ids)))
            ).all()
        }
        if who.team_ids
        else {}
    )
    swarms = [
        SwarmLevelRead(
            swarm_id=swarm_id,
            name=names.get(swarm_id, swarm_id),
            level=(a.level if known_role else a.uncapped),  # type: ignore[arg-type]
            sources=_sources(a),
        )
        for swarm_id, a in found.items()
    ]
    swarms.sort(key=lambda s: s.name.lower())
    return MyAccessRead(
        user_id=who.user_id,
        role=who.role,
        teams=sorted(team_names.get(t, t) for t in who.team_ids),
        swarms=swarms,
    )


@router.get("/me", response_model=MyAccessRead)
async def my_access(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> MyAccessRead:
    return await _levels_read(session, user, await access.caller(session, user), True)


@router.get("/users/{user_id}", response_model=MyAccessRead)
async def user_access(
    user_id: str,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("admin")),
) -> MyAccessRead:
    """What one member of the org can use, and why (org admins)."""
    await _no_personal(user)
    if user_id == user.user_id:
        return await _levels_read(session, user, await access.caller(session, user), True)
    role = await _role_of(user.org_id, user_id)
    who = await access.person(session, user.org_id, user_id, role)
    return await _levels_read(session, user, who, role is not None)


@router.get("/swarms", response_model=list[SwarmDirectoryEntry])
async def swarm_directory(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("admin")),
) -> list[SwarmDirectoryEntry]:
    await _no_personal(user)
    rows = (
        await session.scalars(
            select(SwarmDefinition)
            .where(SwarmDefinition.org_id == user.org_id)
            .order_by(SwarmDefinition.name)
        )
    ).all()
    levels = await access.levels(session, user.org_id, await access.caller(session, user))
    return [
        SwarmDirectoryEntry(
            swarm_id=swarm.id,
            name=swarm.name,
            visibility=swarm.visibility,  # type: ignore[arg-type]
            owner_team_id=swarm.owner_team_id,
            sponsor_id=swarm.sponsor_id,
            my_access=levels[swarm.id].level if swarm.id in levels else None,  # type: ignore[arg-type]
        )
        for swarm in rows
    ]
