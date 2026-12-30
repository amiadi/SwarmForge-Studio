from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import access, readiness, service
from app.api import teams as team_store
from app.api.auth import AuthContext, is_personal, require_role_or_personal
from app.api.db import get_session
from app.api.model_credentials import ModelCredentialNotFoundError, NoDefaultCredentialError
from app.api.models import SwarmDefinition
from app.api.ratelimit import limit_api_requests
from app.api.schemas import (
    ReadinessMissing,
    ReadinessRead,
    RunCreate,
    RunRead,
    SwarmCreate,
    SwarmDefinitionCreate,
    SwarmDefinitionRead,
    SwarmDefinitionUpdate,
)
from app.api.service import (
    NotEntitledError,
    NotFoundError,
    RunStillActiveError,
    SwarmNameTakenError,
    SwarmVersionConflict,
    ToolPolicyRefused,
    TurnTimeoutTooLong,
)
from app.security.audit import OUTCOME_DENIED, audit_user_action

router = APIRouter(prefix="/v1/swarms", tags=["swarms"], dependencies=[Depends(limit_api_requests)])

# List endpoints page with `limit`/`offset` query parameters and report
# the total number of matching rows in this header, so the response body
# stays a plain JSON list (unchanged for existing callers).
TOTAL_COUNT_HEADER = "X-Total-Count"
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 500


def _read(swarm: SwarmDefinition, level: str | None) -> SwarmDefinitionRead:
    return SwarmDefinitionRead.model_validate(swarm).model_copy(update={"my_access": level})


async def _check_owner_team(session: AsyncSession, user: AuthContext, team_id: str | None) -> None:
    """A swarm's owner team must be one of the org's teams, and one the
    caller is in, unless they're an org admin."""
    if team_id is None:
        return
    if is_personal(user):
        raise HTTPException(status_code=400, detail="a personal space has no teams")
    try:
        await team_store.get_team(session, user.org_id, team_id)
    except team_store.TeamNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if (
        not user.has_role_at_least("admin")
        and (await team_store.membership(session, team_id, user.user_id)) is None
    ):
        raise HTTPException(
            status_code=403, detail="only an org admin can give a swarm to a team they're not in"
        )


@router.post("", response_model=SwarmDefinitionRead, status_code=201)
async def create_swarm(
    data: SwarmCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("editor")),
) -> SwarmDefinitionRead:
    """A new swarm: private, unless `visibility` says otherwise, with its
    creator as sponsor and owner (app/api/access.py)."""
    tool_names = sorted({name for agent in data.agents for name in agent.tool_names})
    await _check_owner_team(session, user, data.owner_team_id)
    personal = is_personal(user)
    try:
        swarm = await service.create_swarm(
            session,
            user.org_id,
            SwarmDefinitionCreate.model_validate(
                data.model_dump(include=set(SwarmDefinitionCreate.model_fields), exclude_unset=True)
            ),
            created_by=user.user_id,
            visibility="private" if personal else data.visibility,
            org_level=data.org_level,
            owner_team_id=data.owner_team_id,
        )
    except SwarmNameTakenError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TurnTimeoutTooLong as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ToolPolicyRefused as exc:
        await audit_user_action(
            request,
            user,
            "swarm.create",
            outcome=OUTCOME_DENIED,
            resource_type="swarm",
            details={"name": data.name, "tool_names": tool_names, "refusals": exc.refusals},
        )
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    await audit_user_action(
        request,
        user,
        "swarm.create",
        resource_type="swarm",
        resource_id=swarm.id,
        details={
            "name": swarm.name,
            "tool_names": tool_names,
            "visibility": swarm.visibility,
            "org_level": swarm.org_level,
            "owner_team_id": swarm.owner_team_id,
            "sponsor_id": swarm.sponsor_id,
        },
    )
    found = await access.access_to(session, swarm, await access.caller(session, user))
    return _read(swarm, found.level)


def _etag(swarm: SwarmDefinition) -> str:
    return f'"{swarm.version}"'


def _parse_if_match(value: str | None) -> int | None:
    """`If-Match: "3"` (or `3`, or `W/"3"`) means "only if the swarm is
    still at version 3". `*` or no header means unconditional."""
    if value is None or value.strip() in ("", "*"):
        return None
    raw = value.strip().removeprefix("W/").strip('"')
    try:
        return int(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail='If-Match must be a swarm version, e.g. "3"'
        ) from exc


def _agent_names(agents: list[dict]) -> set[str]:
    return {str(agent.get("name")) for agent in agents}


async def _update_swarm(
    swarm_id: str,
    data: SwarmDefinitionCreate | SwarmDefinitionUpdate,
    if_match: str | None,
    request: Request,
    response: Response,
    session: AsyncSession,
    user: AuthContext,
) -> SwarmDefinitionRead:
    expected_version = _parse_if_match(if_match)
    before, found = await access.require(session, request, user, swarm_id, "edit")
    before_agents = _agent_names(list(before.agents))
    before_version = before.version
    try:
        swarm, changed = await service.update_swarm(
            session, user.org_id, swarm_id, data, expected_version=expected_version
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SwarmVersionConflict as exc:
        raise HTTPException(status_code=412, detail=str(exc)) from exc
    except SwarmNameTakenError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TurnTimeoutTooLong as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ToolPolicyRefused as exc:
        await audit_user_action(
            request,
            user,
            "swarm.update",
            outcome=OUTCOME_DENIED,
            resource_type="swarm",
            resource_id=swarm_id,
            details={"refusals": exc.refusals},
        )
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if changed:
        after_agents = _agent_names(list(swarm.agents))
        await audit_user_action(
            request,
            user,
            "swarm.update",
            resource_type="swarm",
            resource_id=swarm.id,
            details={
                "name": swarm.name,
                "changed": changed,
                "version": {"from": before_version, "to": swarm.version},
                "agents_added": sorted(after_agents - before_agents),
                "agents_removed": sorted(before_agents - after_agents),
                "tool_names": sorted(
                    {name for agent in swarm.agents for name in agent.get("tool_names", [])}
                ),
            },
        )
    response.headers["ETag"] = _etag(swarm)
    return _read(swarm, found.level)


@router.put("/{swarm_id}", response_model=SwarmDefinitionRead)
async def replace_swarm(
    swarm_id: str,
    data: SwarmDefinitionCreate,
    request: Request,
    response: Response,
    if_match: str | None = Header(None, alias="If-Match"),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> SwarmDefinitionRead:
    """Replaces the whole definition (`edit` access). Runs already going keep the
    agents they started with; the next run uses the new ones."""
    return await _update_swarm(swarm_id, data, if_match, request, response, session, user)


@router.patch("/{swarm_id}", response_model=SwarmDefinitionRead)
async def edit_swarm(
    swarm_id: str,
    data: SwarmDefinitionUpdate,
    request: Request,
    response: Response,
    if_match: str | None = Header(None, alias="If-Match"),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> SwarmDefinitionRead:
    """Changes only the fields sent (`edit` access) (`agents` is always the whole list)."""
    return await _update_swarm(swarm_id, data, if_match, request, response, session, user)


@router.get("", response_model=list[SwarmDefinitionRead])
async def list_swarms(
    response: Response,
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> list[SwarmDefinitionRead]:
    """The swarms the caller has any access to (app/api/access.py)."""
    levels = await access.levels(session, user.org_id, await access.caller(session, user))
    swarms = await service.list_swarms(
        session, user.org_id, limit=limit, offset=offset, ids=levels.keys()
    )
    response.headers[TOTAL_COUNT_HEADER] = str(
        await service.count_swarms(session, user.org_id, ids=levels.keys())
    )
    return [_read(swarm, levels[swarm.id].level) for swarm in swarms]


@router.get("/{swarm_id}", response_model=SwarmDefinitionRead)
async def get_swarm(
    swarm_id: str,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> SwarmDefinitionRead:
    swarm, found = await access.require(session, request, user, swarm_id, "view")
    response.headers["ETag"] = _etag(swarm)
    return _read(swarm, found.level)


@router.get("/{swarm_id}/readiness", response_model=ReadinessRead)
async def swarm_readiness(
    swarm_id: str,
    request: Request,
    credential_id: str | None = Query(None, max_length=36),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> ReadinessRead:
    """Whether the caller can run this swarm now (with the saved model
    key `credential_id`, or the space's default), and if not, every
    reason and where it's fixed (app/api/readiness.py). Needs `view`."""
    swarm, found = await access.require(session, request, user, swarm_id, "view")
    result = await readiness.check(session, user, swarm, found.level, credential_id)
    return ReadinessRead(
        ready=result.ready,
        level=result.level,
        missing=[ReadinessMissing.model_validate(m, from_attributes=True) for m in result.missing],
    )


@router.delete("/{swarm_id}", status_code=204)
async def delete_swarm(
    swarm_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> Response:
    """Deletes the swarm, its run history and the grants on it (`own`
    access). Refused (409) while one of its runs is still going."""
    swarm, _ = await access.require(session, request, user, swarm_id, "own")
    name = swarm.name
    try:
        await service.delete_swarm(session, user.org_id, swarm_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RunStillActiveError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await audit_user_action(
        request,
        user,
        "swarm.delete",
        resource_type="swarm",
        resource_id=swarm_id,
        details={"name": name},
    )
    return Response(status_code=204)


@router.post("/{swarm_id}/runs", response_model=RunRead, status_code=201)
async def start_run(
    swarm_id: str,
    data: RunCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> RunRead:
    """Starts a run (`run` access), as the caller."""
    swarm, _ = await access.require(session, request, user, swarm_id, "run")
    credential_kind = data.credential.kind if data.credential else "default"
    try:
        run = await service.start_run(
            session, swarm, data.task, data.credential, owner_user_id=user.user_id
        )
    except NotEntitledError as exc:
        await audit_user_action(
            request,
            user,
            "run.start",
            outcome=OUTCOME_DENIED,
            resource_type="swarm",
            resource_id=swarm_id,
            details={"credential_kind": credential_kind, "reason": str(exc)},
        )
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ModelCredentialNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NoDefaultCredentialError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Never the credential itself — only which kind (and, for a saved
    # one, which id) was used.
    await audit_user_action(
        request,
        user,
        "run.start",
        resource_type="run",
        resource_id=run.id,
        details={
            "swarm_id": swarm_id,
            "credential_kind": "stored" if run.credential_id else credential_kind,
            "credential_id": run.credential_id,
        },
    )
    return RunRead.model_validate(run).model_copy(update={"trace_visible": True})


@router.get("/{swarm_id}/runs", response_model=list[RunRead])
async def list_runs(
    swarm_id: str,
    request: Request,
    response: Response,
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> list[RunRead]:
    _, found = await access.require(session, request, user, swarm_id, "view")
    runs = await service.list_runs_for_swarm(
        session, user.org_id, swarm_id, limit=limit, offset=offset
    )
    response.headers[TOTAL_COUNT_HEADER] = str(
        await service.count_runs_for_swarm(session, user.org_id, swarm_id)
    )
    return [
        RunRead.model_validate(run).model_copy(
            update={
                "trace_visible": access.can_see_trace(found.level, run.started_by, user.user_id)
            }
        )
        for run in runs
    ]
