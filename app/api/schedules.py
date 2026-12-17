"""Scheduled runs: a swarm that runs by itself at set times.

Each schedule is a row in `schedules` (app/api/models.py) and a Temporal
Schedule with the id `swarmforge-schedule-<row id>`. Temporal does the
timing (time zones, daylight saving, a worker that was down for a few
minutes); when it fires it starts `ScheduledRunWorkflow`, whose one
activity reads the row and starts the run (app/durable/
scheduled_activity.py). The row is the source of truth: Temporal's copy
holds no task or credential, only the timing and the row's id, and is
rebuilt from the row whenever the row is saved.

Every change goes to Temporal before the database commits, so a change
Temporal refused never shows as saved. If the two drift apart anyway (a
Temporal that lost its data, a delete that reached only the database),
the list shows the schedule as "missing" and saving it again recreates
it, and a firing whose row is gone deletes its own Temporal schedule.
"""

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import (
    Client,
    ScheduleActionStartWorkflow,
    ScheduleCalendarSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleRange,
    ScheduleSpec,
    ScheduleState,
    ScheduleUpdate,
)
from temporalio.client import Schedule as TemporalSchedule
from temporalio.service import RPCError, RPCStatusCode

from app.api import model_credentials, service
from app.api.models import Run, Schedule, SwarmDefinition
from app.api.schemas import (
    CredentialIn,
    ScheduleCreate,
    ScheduleRead,
    ScheduleSpecIn,
)
from app.api.schemas import ScheduleUpdate as Update
from app.durable.scheduled_workflow import ScheduledRunInput, ScheduledRunWorkflow

logger = logging.getLogger(__name__)

# A firing that Temporal couldn't make on time (its server or every
# worker was down) still happens if it comes back within this window;
# later than that it's skipped rather than running hours late.
CATCHUP_WINDOW = timedelta(minutes=15)
MAX_SCHEDULES_PER_SWARM = 50


class ScheduleError(ValueError):
    """A schedule that can't be saved as asked (a time zone or a cron
    expression Temporal doesn't know, a one-time date in the past)."""


class SchedulerUnavailable(RuntimeError):
    """Temporal couldn't be reached or refused for a reason of its own;
    nothing was saved."""


def temporal_schedule_id(schedule_id: str) -> str:
    return f"swarmforge-schedule-{schedule_id}"


def check_timezone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ScheduleError(f"unknown time zone {name!r}") from exc
    return name


def _hm(time: str) -> tuple[int, int]:
    hour, minute = time.split(":")
    return int(hour), int(minute)


def check_once_in_future(spec: ScheduleSpecIn, tz: str, now: datetime | None = None) -> None:
    if spec.kind != "once":
        return
    assert spec.date is not None and spec.time is not None
    hour, minute = _hm(spec.time)
    year, month, day = (int(part) for part in spec.date.split("-"))
    when = datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(tz))
    if when <= (now or datetime.now(timezone.utc)):
        raise ScheduleError("a one-time schedule must be in the future")


def build_temporal_spec(spec: dict, tz: str) -> ScheduleSpec:
    """The person's choice (`Schedule.spec`) as Temporal's spec. Days of
    the week use Temporal's numbering, which is ours: 0 is Sunday."""
    kind = spec["kind"]
    if kind == "cron":
        return ScheduleSpec(cron_expressions=[spec["cron"]], time_zone_name=tz)
    hour, minute = _hm(spec["time"])
    fields: dict = {
        "second": [ScheduleRange(0)],
        "minute": [ScheduleRange(minute)],
        "hour": [ScheduleRange(hour)],
    }
    if kind == "once":
        year, month, day = (int(part) for part in spec["date"].split("-"))
        fields |= {
            "year": [ScheduleRange(year)],
            "month": [ScheduleRange(month)],
            "day_of_month": [ScheduleRange(day)],
        }
    elif kind == "weekly":
        fields["day_of_week"] = [ScheduleRange(day) for day in spec["days"]]
    elif kind == "monthly":
        fields["day_of_month"] = [ScheduleRange(spec["day"])]
    return ScheduleSpec(calendars=[ScheduleCalendarSpec(**fields)], time_zone_name=tz)


def build_temporal_schedule(schedule: Schedule, task_queue: str) -> TemporalSchedule:
    once = schedule.spec.get("kind") == "once"
    return TemporalSchedule(
        action=ScheduleActionStartWorkflow(
            ScheduledRunWorkflow.run,
            ScheduledRunInput(schedule_id=schedule.id),
            id=temporal_schedule_id(schedule.id),
            task_queue=task_queue,
            execution_timeout=timedelta(minutes=10),
        ),
        spec=build_temporal_spec(schedule.spec, schedule.timezone),
        policy=SchedulePolicy(
            # The workflow only starts the run, so firings never overlap
            # in practice; a run that's still going is skipped by the
            # activity, which can see it.
            overlap=ScheduleOverlapPolicy.SKIP,
            catchup_window=CATCHUP_WINDOW,
        ),
        state=ScheduleState(
            paused=not schedule.enabled,
            note=None if schedule.enabled else "paused in SwarmForge",
            limited_actions=once,
            remaining_actions=1 if once else 0,
        ),
    )


async def _client() -> Client:
    return await service._temporal_client()


def _unavailable(exc: Exception) -> SchedulerUnavailable:
    return SchedulerUnavailable(f"the scheduler (Temporal) refused or couldn't be reached: {exc}")


def _refused_spec(exc: RPCError) -> bool:
    return exc.status == RPCStatusCode.INVALID_ARGUMENT


async def _put_in_temporal(schedule: Schedule) -> None:
    """Creates the Temporal schedule, or replaces it whole if it's there."""
    try:
        client = await _client()
        built = build_temporal_schedule(schedule, service.TASK_QUEUE)
        handle = client.get_schedule_handle(temporal_schedule_id(schedule.id))
        try:
            await handle.update(lambda _input: ScheduleUpdate(schedule=built))
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise
            await client.create_schedule(temporal_schedule_id(schedule.id), built)
    except RPCError as exc:
        if _refused_spec(exc):
            raise ScheduleError(f"the scheduler refused this schedule: {exc.message}") from exc
        raise _unavailable(exc) from exc
    except (OSError, RuntimeError) as exc:
        raise _unavailable(exc) from exc


async def _delete_in_temporal(schedule_id: str) -> None:
    try:
        client = await _client()
        await client.get_schedule_handle(temporal_schedule_id(schedule_id)).delete()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            return
        raise _unavailable(exc) from exc
    except (OSError, RuntimeError) as exc:
        raise _unavailable(exc) from exc


async def _check_credential(session: AsyncSession, org_id: str, credential_id: str | None) -> None:
    # Raises ModelCredentialNotFoundError for another scope's or a
    # deleted credential, so the router answers 404 like a run would.
    if credential_id is not None:
        await model_credentials.get(session, org_id, credential_id)


async def list_schedules(session: AsyncSession, org_id: str, swarm_id: str) -> list[Schedule]:
    result = await session.scalars(
        select(Schedule)
        .where(Schedule.org_id == org_id, Schedule.swarm_id == swarm_id)
        .order_by(Schedule.created_at, Schedule.id)
    )
    return list(result.all())


async def get_schedule(
    session: AsyncSession, org_id: str, swarm_id: str, schedule_id: str
) -> Schedule:
    schedule = await session.get(Schedule, schedule_id)
    if schedule is None or schedule.org_id != org_id or schedule.swarm_id != swarm_id:
        raise service.NotFoundError(f"no schedule with id {schedule_id!r}")
    return schedule


async def create_schedule(
    session: AsyncSession, swarm: SwarmDefinition, data: ScheduleCreate, created_by: str | None
) -> Schedule:
    tz = check_timezone(data.timezone)
    check_once_in_future(data.spec, tz)
    await _check_credential(session, swarm.org_id, data.credential_id)
    existing = await list_schedules(session, swarm.org_id, swarm.id)
    if len(existing) >= MAX_SCHEDULES_PER_SWARM:
        raise ScheduleError(f"a swarm can have at most {MAX_SCHEDULES_PER_SWARM} schedules")
    now = datetime.now(timezone.utc)
    schedule = Schedule(
        org_id=swarm.org_id,
        swarm_id=swarm.id,
        name=data.name,
        task=data.task,
        credential_id=data.credential_id,
        spec=data.spec.model_dump(exclude_none=True),
        timezone=tz,
        enabled=data.enabled,
        created_by=created_by,
        created_at=now,
        updated_at=now,
    )
    session.add(schedule)
    await session.flush()
    try:
        await _put_in_temporal(schedule)
    except Exception:
        await session.rollback()
        raise
    await session.commit()
    await session.refresh(schedule)
    return schedule


async def update_schedule(
    session: AsyncSession, schedule: Schedule, data: Update, by: str | None = None
) -> list[str]:
    """Applies the fields sent and returns their names (empty if nothing
    changed). `run_as_me` makes `by` the person it runs as."""
    sent = data.model_fields_set
    changed: list[str] = []
    if data.run_as_me and by is not None and by != schedule.created_by:
        schedule.created_by = by
        changed.append("created_by")
    if data.timezone is not None and data.timezone != schedule.timezone:
        schedule.timezone = check_timezone(data.timezone)
        changed.append("timezone")
    if data.spec is not None:
        new_spec = data.spec.model_dump(exclude_none=True)
        if new_spec != schedule.spec:
            schedule.spec = new_spec
            changed.append("spec")
    if "spec" in changed or "timezone" in changed:
        check_once_in_future(ScheduleSpecIn(**schedule.spec), schedule.timezone)
    for field in ("name", "task", "enabled"):
        value = getattr(data, field)
        if value is not None and value != getattr(schedule, field):
            setattr(schedule, field, value)
            changed.append(field)
    if "credential_id" in sent and data.credential_id != schedule.credential_id:
        await _check_credential(session, schedule.org_id, data.credential_id)
        schedule.credential_id = data.credential_id
        changed.append("credential_id")
    if not changed:
        return changed
    if schedule.enabled and "enabled" in changed:
        # Resuming: the next firing should be judged afresh.
        schedule.last_error = None
    schedule.updated_at = datetime.now(timezone.utc)
    if {"spec", "timezone", "enabled"} & set(changed):
        try:
            await _put_in_temporal(schedule)
        except Exception:
            await session.rollback()
            raise
    await session.commit()
    await session.refresh(schedule)
    return changed


async def ensure_in_temporal(session: AsyncSession, schedule: Schedule) -> None:
    """Recreates a schedule Temporal lost (the list shows it "missing")."""
    await _put_in_temporal(schedule)


async def delete_schedule(session: AsyncSession, schedule: Schedule) -> None:
    await _delete_in_temporal(schedule.id)
    await session.delete(schedule)
    await session.commit()


async def delete_swarm_schedules(session: AsyncSession, org_id: str, swarm_id: str) -> None:
    """Before a swarm is deleted. A Temporal schedule this can't reach is
    left behind and deletes itself the next time it fires."""
    for schedule in await list_schedules(session, org_id, swarm_id):
        try:
            await _delete_in_temporal(schedule.id)
        except SchedulerUnavailable as exc:
            logger.warning("schedule %s: %s", schedule.id, exc)


async def run_now(
    session: AsyncSession, swarm: SwarmDefinition, schedule: Schedule, user_id: str | None
) -> Run:
    """Starts the schedule's run at once, as the person who pressed it."""
    run = await service.start_run(
        session,
        swarm,
        schedule.task,
        _credential(schedule),
        owner_user_id=user_id,
        trigger="schedule",
        schedule_id=schedule.id,
    )
    schedule.last_run_id = run.id
    schedule.last_fired_at = run.created_at
    schedule.last_error = None
    await session.commit()
    return run


def _credential(schedule: Schedule) -> CredentialIn | None:
    if schedule.credential_id is None:
        return None
    return CredentialIn(kind="stored", credential_id=schedule.credential_id)


async def describe(session: AsyncSession, schedules: list[Schedule]) -> list[ScheduleRead]:
    """The rows as read models, with Temporal's next firing times and the
    last run's status. One Temporal connection for the whole list; when
    Temporal can't be reached every row says so instead of failing."""
    reads = [ScheduleRead.model_validate(schedule) for schedule in schedules]
    run_ids = [read.last_run_id for read in reads if read.last_run_id]
    if run_ids:
        runs = await session.scalars(select(Run).where(Run.id.in_(run_ids)))
        statuses = {run.id: run.status for run in runs.all()}
        for read in reads:
            if read.last_run_id:
                read.last_run_status = statuses.get(read.last_run_id)
    if not reads:
        return reads
    try:
        client = await _client()
    except (OSError, RuntimeError, RPCError) as exc:
        logger.warning("schedules: Temporal unreachable: %s", exc)
        for read in reads:
            read.scheduler = "unreachable"
        return reads
    for read in reads:
        try:
            info = await client.get_schedule_handle(temporal_schedule_id(read.id)).describe()
        except RPCError as exc:
            read.scheduler = "missing" if exc.status == RPCStatusCode.NOT_FOUND else "unreachable"
            continue
        except (OSError, RuntimeError):
            read.scheduler = "unreachable"
            continue
        read.next_runs = list(info.info.next_action_times)[:3] if read.enabled else []
    return reads
