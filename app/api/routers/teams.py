"""Teams (app/api/teams.py): named groups of an org's members.

Everyone in the org sees its teams and their members. Org admins create,
rename and delete teams; admins and a team's maintainers add and remove
members and choose its maintainers; anyone may leave a team. Changes
need a signed-in person, not an API key, and every one is in the audit
log (`team.*`).

When the server has a Zitadel service credential (the one `/v1/members`
uses), a person added to a team is checked to be a member of the org.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import api_key_owners
from app.api import teams as store
from app.api.auth import AuthContext, get_current_user, is_personal, reject_api_key, require_role
from app.api.db import get_session
from app.api.models import Team, TeamMember
from app.api.ratelimit import limit_api_requests
from app.api.schemas import (
    TeamCreate,
    TeamMemberAdd,
    TeamMemberRead,
    TeamMemberUpdate,
    TeamRead,
    TeamUpdate,
)
from app.security.audit import OUTCOME_DENIED, audit_user_action

router = APIRouter(prefix="/v1/teams", tags=["teams"], dependencies=[Depends(limit_api_requests)])


async def _org_member(
    request: Request, user: AuthContext = Depends(get_current_user)
) -> AuthContext:
    if is_personal(user):
        raise HTTPException(
            status_code=409, detail="you belong to no organization, so there are no teams"
        )
    return await require_role("viewer")(request, user)


async def _signed_in(
    request: Request, user: AuthContext = Depends(_org_member)
) -> AuthContext:
    await reject_api_key(request, user, "change teams")
    return user


async def _team(session: AsyncSession, user: AuthContext, team_id: str) -> Team:
    try:
        return await store.get_team(session, user.org_id, team_id)
    except store.TeamNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def _refuse(request: Request, user: AuthContext, team: Team, what: str) -> None:
    await audit_user_action(
        request,
        user,
        "authz.denied",
        outcome=OUTCOME_DENIED,
        resource_type="team",
        resource_id=team.id,
        details={"method": request.method, "path": request.url.path, "required": what},
    )
    raise HTTPException(status_code=403, detail=f"only {what} can do this")


async def _admin(request: Request, user: AuthContext, team: Team) -> None:
    if not user.has_role_at_least("admin"):
        await _refuse(request, user, team, "an org admin")


async def _admin_or_maintainer(
    request: Request, session: AsyncSession, user: AuthContext, team: Team
) -> None:
    if user.has_role_at_least("admin"):
        return
    row = await store.membership(session, team.id, user.user_id)
    if row is None or not row.maintainer:
        await _refuse(request, user, team, "an org admin or one of the team's maintainers")


async def check_org_member(org_id: str, user_id: str) -> None:
    """400 when Zitadel says `user_id` has no role in the org; nothing
    to check without a Zitadel service credential."""
    try:
        found = await api_key_owners.owner(org_id, user_id, fresh=True)
    except api_key_owners.OwnerCheckUnavailable as exc:
        raise HTTPException(
            status_code=503, detail="can't check the org's members right now; try again"
        ) from exc
    if found is not None and (found.state == "gone" or found.role is None):
        raise HTTPException(
            status_code=400, detail=f"{user_id!r} is not a member of this organization"
        )


async def _reads(session: AsyncSession, user: AuthContext, rows: list[Team]) -> list[TeamRead]:
    ids = [team.id for team in rows]
    counts = await store.member_counts(session, ids)
    swarms = await store.swarm_counts(session, ids)
    mine: dict[str, bool] = {}
    for team in rows:
        row = await store.membership(session, team.id, user.user_id)
        if row is not None:
            mine[team.id] = row.maintainer
    return [
        TeamRead(
            id=team.id,
            org_id=team.org_id,
            name=team.name,
            description=team.description,
            created_by=team.created_by,
            created_at=team.created_at,
            updated_at=team.updated_at,
            member_count=counts.get(team.id, 0),
            swarm_count=swarms.get(team.id, 0),
            my_membership=(
                None if team.id not in mine else "maintainer" if mine[team.id] else "member"
            ),
        )
        for team in rows
    ]


async def _full(session: AsyncSession, user: AuthContext, team: Team) -> TeamRead:
    read = (await _reads(session, user, [team]))[0]
    rows = await store.members(session, team.id)
    return read.model_copy(update={"members": [TeamMemberRead.model_validate(r) for r in rows]})


def _member_details(team: Team, row: TeamMember) -> dict:
    return {"team": team.name, "user_id": row.user_id, "maintainer": row.maintainer}


@router.get("", response_model=list[TeamRead])
async def list_teams(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_org_member),
) -> list[TeamRead]:
    return await _reads(session, user, await store.list_teams(session, user.org_id))


@router.post("", response_model=TeamRead, status_code=201)
async def create_team(
    data: TeamCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_signed_in),
) -> TeamRead:
    """An org admin makes a team."""
    if not user.has_role_at_least("admin"):
        await audit_user_action(
            request,
            user,
            "authz.denied",
            outcome=OUTCOME_DENIED,
            details={"method": request.method, "path": request.url.path, "required": "admin"},
        )
        raise HTTPException(status_code=403, detail="only an org admin can create a team")
    try:
        team = await store.create_team(
            session, user.org_id, data.name, data.description, user.user_id
        )
    except store.TeamNameTaken as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await audit_user_action(
        request,
        user,
        "team.create",
        resource_type="team",
        resource_id=team.id,
        details={"name": team.name},
    )
    return await _full(session, user, team)


@router.get("/{team_id}", response_model=TeamRead)
async def get_team(
    team_id: str,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_org_member),
) -> TeamRead:
    return await _full(session, user, await _team(session, user, team_id))


@router.patch("/{team_id}", response_model=TeamRead)
async def update_team(
    team_id: str,
    data: TeamUpdate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_signed_in),
) -> TeamRead:
    team = await _team(session, user, team_id)
    await _admin_or_maintainer(request, session, user, team)
    before = {"name": team.name, "description": team.description}
    try:
        changed = await store.update_team(
            session, team, data.model_dump(include=data.model_fields_set)
        )
    except store.TeamNameTaken as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if changed:
        await audit_user_action(
            request,
            user,
            "team.update",
            resource_type="team",
            resource_id=team.id,
            details={"changed": changed, "from": {k: before[k] for k in changed}},
        )
    return await _full(session, user, team)


@router.delete("/{team_id}", status_code=204)
async def delete_team(
    team_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_signed_in),
) -> Response:
    """Deletes the team, its memberships and the grants made to it. The
    swarms it owned stay, with no owner team."""
    team = await _team(session, user, team_id)
    await _admin(request, user, team)
    name = team.name
    outcome = await store.delete_team(session, team)
    await audit_user_action(
        request,
        user,
        "team.delete",
        resource_type="team",
        resource_id=team_id,
        details={"name": name} | outcome,
    )
    return Response(status_code=204)


@router.post("/{team_id}/members", response_model=TeamMemberRead, status_code=201)
async def add_member(
    team_id: str,
    data: TeamMemberAdd,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_signed_in),
) -> TeamMemberRead:
    """Adds a member (someone already in it just gets `maintainer` set)."""
    return await _set_member(request, session, user, team_id, data.user_id, data.maintainer)


@router.patch("/{team_id}/members/{member_id}", response_model=TeamMemberRead)
async def update_member(
    team_id: str,
    member_id: str,
    data: TeamMemberUpdate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_signed_in),
) -> TeamMemberRead:
    """Makes a member a maintainer, or not."""
    team = await _team(session, user, team_id)
    if await store.membership(session, team.id, member_id) is None:
        raise HTTPException(status_code=404, detail=f"{member_id!r} is not in this team")
    return await _set_member(request, session, user, team_id, member_id, data.maintainer)


async def _set_member(
    request: Request,
    session: AsyncSession,
    user: AuthContext,
    team_id: str,
    member_id: str,
    maintainer: bool,
) -> TeamMemberRead:
    team = await _team(session, user, team_id)
    await _admin_or_maintainer(request, session, user, team)
    before = await store.membership(session, team.id, member_id)
    if before is None:
        await check_org_member(user.org_id, member_id)
    was = None if before is None else before.maintainer
    row = await store.add_member(session, team, member_id, maintainer, user.user_id)
    if was is None:
        await audit_user_action(
            request,
            user,
            "team.member.add",
            resource_type="team",
            resource_id=team.id,
            details=_member_details(team, row),
        )
    elif was != maintainer:
        await audit_user_action(
            request,
            user,
            "team.member.update",
            resource_type="team",
            resource_id=team.id,
            details=_member_details(team, row),
        )
    return TeamMemberRead.model_validate(row)


@router.delete("/{team_id}/members/{member_id}", status_code=204)
async def remove_member(
    team_id: str,
    member_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_signed_in),
) -> Response:
    """Admins and maintainers remove anyone; anyone may leave."""
    team = await _team(session, user, team_id)
    if member_id != user.user_id:
        await _admin_or_maintainer(request, session, user, team)
    row = await store.membership(session, team.id, member_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"{member_id!r} is not in this team")
    details = _member_details(team, row)
    await store.remove_member(session, row)
    await audit_user_action(
        request,
        user,
        "team.member.remove",
        resource_type="team",
        resource_id=team.id,
        details=details,
    )
    return Response(status_code=204)
