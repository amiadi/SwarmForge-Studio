"""A swarm's schedules: when it runs by itself (app/api/schedules.py).

Who may do what is the swarm's access (app/api/access.py): anyone who
can see the swarm sees its schedules; `run` access adds schedules of
one's own (add them, change, pause, delete and run them now); `edit`
manages anyone's. A schedule runs as the person who made it, and each
firing checks they still have `run` access (app/durable/scheduled_activity.py).
Every change is in the audit log.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import access, schedules
from app.api.auth import AuthContext, require_role_or_personal
from app.api.db import get_session
from app.api.model_credentials import ModelCredentialNotFoundError, NoDefaultCredentialError
from app.api.models import Schedule, SwarmDefinition
from app.api.ratelimit import limit_api_requests
from app.api.schedules import ScheduleError, SchedulerUnavailable
from app.api.schemas import RunRead, ScheduleCreate, ScheduleRead, ScheduleUpdate
from app.api.service import NotEntitledError, NotFoundError
from app.security.audit import OUTCOME_DENIED, audit_user_action

router = APIRouter(
    prefix="/v1/swarms/{swarm_id}/schedules",
    tags=["schedules"],
    dependencies=[Depends(limit_api_requests)],
)


async def _swarm(
    session: AsyncSession, request: Request, user: AuthContext, swarm_id: str, minimum: str
) -> tuple[SwarmDefinition, access.Access]:
    return await access.require(session, request, user, swarm_id, minimum)


async def _may_manage(
    request: Request, user: AuthContext, found: access.Access, schedule: Schedule
) -> None:
    """A schedule of one's own needs `run` access; anyone else's `edit`."""
    needed = "run" if schedule.created_by == user.user_id else "edit"
    if not access.at_least(found.level, needed):
        await access.deny(request, user, schedule.swarm_id, needed, found.level)


async def _schedule(
    session: AsyncSession, org_id: str, swarm_id: str, schedule_id: str
) -> Schedule:
    try:
        return await schedules.get_schedule(session, org_id, swarm_id, schedule_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ModelCredentialNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ScheduleError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, SchedulerUnavailable):
        return HTTPException(status_code=503, detail=str(exc))
    return HTTPException(status_code=500, detail="could not save the schedule")


def _audit_details(schedule: Schedule) -> dict:
    return {
        "swarm_id": schedule.swarm_id,
        "name": schedule.name,
        "spec": schedule.spec,
        "timezone": schedule.timezone,
        "credential_id": schedule.credential_id,
        "enabled": schedule.enabled,
    }


async def _read(session: AsyncSession, schedule: Schedule) -> ScheduleRead:
    return (await schedules.describe(session, [schedule]))[0]


@router.get("", response_model=list[ScheduleRead])
async def list_schedules(
    swarm_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> list[ScheduleRead]:
    await _swarm(session, request, user, swarm_id, "view")
    rows = await schedules.list_schedules(session, user.org_id, swarm_id)
    return await schedules.describe(session, rows)


@router.post("", response_model=ScheduleRead, status_code=201)
async def create_schedule(
    swarm_id: str,
    data: ScheduleCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> ScheduleRead:
    swarm, _ = await _swarm(session, request, user, swarm_id, "run")
    try:
        schedule = await schedules.create_schedule(session, swarm, data, user.user_id)
    except (ModelCredentialNotFoundError, ScheduleError, SchedulerUnavailable) as exc:
        raise _http_error(exc) from exc
    await audit_user_action(
        request,
        user,
        "schedule.create",
        resource_type="schedule",
        resource_id=schedule.id,
        details=_audit_details(schedule),
    )
    return await _read(session, schedule)


@router.patch("/{schedule_id}", response_model=ScheduleRead)
async def update_schedule(
    swarm_id: str,
    schedule_id: str,
    data: ScheduleUpdate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> ScheduleRead:
    """Changes only the fields sent; `{"enabled": false}` pauses it and
    `{"enabled": true}` resumes it; `{"run_as_me": true}` makes it run
    as the caller. Sending `{}` to a schedule the list shows as
    "missing" recreates it in Temporal."""
    _, found = await _swarm(session, request, user, swarm_id, "view")
    schedule = await _schedule(session, user.org_id, swarm_id, schedule_id)
    await _may_manage(request, user, found, schedule)
    if data.run_as_me and not access.at_least(found.level, "run"):
        await access.deny(request, user, swarm_id, "run", found.level)
    previous_owner = schedule.created_by
    try:
        changed = await schedules.update_schedule(session, schedule, data, user.user_id)
        if not changed:
            read = await _read(session, schedule)
            if read.scheduler == "missing":
                await schedules.ensure_in_temporal(session, schedule)
                changed = ["recreated"]
    except (ModelCredentialNotFoundError, ScheduleError, SchedulerUnavailable) as exc:
        raise _http_error(exc) from exc
    if changed:
        await audit_user_action(
            request,
            user,
            "schedule.update",
            resource_type="schedule",
            resource_id=schedule.id,
            details=_audit_details(schedule)
            | {"changed": changed}
            | (
                {"runs_as": {"from": previous_owner, "to": schedule.created_by}}
                if "created_by" in changed
                else {}
            ),
        )
    return await _read(session, schedule)


@router.delete("/{schedule_id}", status_code=204)
async def delete_schedule(
    swarm_id: str,
    schedule_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> Response:
    _, found = await _swarm(session, request, user, swarm_id, "view")
    schedule = await _schedule(session, user.org_id, swarm_id, schedule_id)
    await _may_manage(request, user, found, schedule)
    details = _audit_details(schedule)
    try:
        await schedules.delete_schedule(session, schedule)
    except SchedulerUnavailable as exc:
        raise _http_error(exc) from exc
    await audit_user_action(
        request,
        user,
        "schedule.delete",
        resource_type="schedule",
        resource_id=schedule_id,
        details=details,
    )
    return Response(status_code=204)


@router.post("/{schedule_id}/run", response_model=RunRead, status_code=201)
async def run_schedule_now(
    swarm_id: str,
    schedule_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> RunRead:
    """Starts the schedule's task now, as the person who pressed it
    (`run` access); the schedule's own times don't change."""
    swarm, _ = await _swarm(session, request, user, swarm_id, "run")
    schedule = await _schedule(session, user.org_id, swarm_id, schedule_id)
    try:
        run = await schedules.run_now(session, swarm, schedule, user.user_id)
    except NotEntitledError as exc:
        await audit_user_action(
            request,
            user,
            "run.start",
            outcome=OUTCOME_DENIED,
            resource_type="schedule",
            resource_id=schedule_id,
            details={"swarm_id": swarm_id, "reason": str(exc)},
        )
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ModelCredentialNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NoDefaultCredentialError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await audit_user_action(
        request,
        user,
        "run.start",
        resource_type="run",
        resource_id=run.id,
        details={
            "swarm_id": swarm_id,
            "schedule_id": schedule_id,
            "credential_kind": "stored" if run.credential_id else "default",
            "credential_id": run.credential_id,
        },
    )
    return RunRead.model_validate(run).model_copy(update={"trace_visible": True})
