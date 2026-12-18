"""The activity behind each firing of a schedule (app/api/schedules.py).

It reads the schedule's row as it is now and starts the swarm run the
same way the API does (`app.api.service.start_run`), with the worker's
own Temporal client, as the person who made the schedule and with
trigger "schedule". What it finds is written back on the row:
`last_run_id` and `last_fired_at` for a run it started, `last_error`
for a firing that started none. Those cases return a short result
instead of raising, because retrying wouldn't change them:

- the schedule's row is gone (its swarm or the schedule was deleted
  while Temporal couldn't be reached): the Temporal schedule deletes
  itself;
- it's paused in the database (Temporal didn't hear in time);
- the run it started last is still going: this firing is skipped;
- the swarm, the saved credential or a default credential is gone, or
  the org's tool policy now refuses one of the swarm's tools;
- the person it runs as may no longer run the swarm (app/api/access.py):
  they left the org, lost their role, or their access to the swarm was
  taken away. Then the schedule is also paused, here and in Temporal,
  and the audit log says why (`schedule.pause`); someone who may run the
  swarm can resume it. Their role comes from Zitadel when the
  server has its service credential; without one it's taken to be
  editor. When Zitadel can't be reached, the firing is skipped, not
  paused.

Anything else (the database or Temporal down) raises, and the workflow's
retry policy tries again a few times.

Every firing that starts a run or is refused is in the org's audit log,
as the system acting for the schedule.
"""

from datetime import datetime, timezone

from temporalio import activity

from app.durable.scheduled_workflow import START_SCHEDULED_RUN, ScheduledRunInput

ACTIVE = ("pending", "running")


async def _audit(org_id: str, schedule_id: str, outcome: str, details: dict) -> None:
    from app.security.audit import ACTOR_SYSTEM, record_event

    await record_event(
        org_id=org_id,
        action="schedule.fire",
        outcome=outcome,
        actor_type=ACTOR_SYSTEM,
        actor_id=f"schedule:{schedule_id}",
        resource_type="schedule",
        resource_id=schedule_id,
        details=details,
    )


async def _audit_pause(org_id: str, schedule_id: str, owner: str | None, reason: str) -> None:
    from app.security.audit import ACTOR_SYSTEM, record_event

    await record_event(
        org_id=org_id,
        action="schedule.pause",
        actor_type=ACTOR_SYSTEM,
        actor_id=f"schedule:{schedule_id}",
        resource_type="schedule",
        resource_id=schedule_id,
        details={"reason": reason, "runs_as": owner},
    )


async def _owner_may_run(session, schedule) -> tuple[bool | None, str]:  # type: ignore[no-untyped-def]
    """Whether the person the schedule runs as may still run its swarm:
    True, False (with why), or None when it can't be told right now."""
    from app.api import access, api_key_owners
    from app.api.models import SwarmDefinition

    owner = schedule.created_by
    swarm = await session.get(SwarmDefinition, schedule.swarm_id)
    if owner is None or swarm is None:
        # A schedule from before owners were kept, or a swarm that's gone
        # (that's reported further on).
        return True, ""
    try:
        found = await api_key_owners.owner(schedule.org_id, owner)
    except api_key_owners.OwnerCheckUnavailable:
        return None, "couldn't check with Zitadel whether its owner may still run the swarm"
    if found is not None and found.state == "gone":
        return False, "the person it runs as was deactivated or removed"
    if found is not None and found.role is None:
        return False, "the person it runs as no longer has a role in this organization"
    if found is not None and found.state == "locked":
        return None, "the account of the person it runs as is locked"
    role = found.role if found is not None else "editor"
    if schedule.org_id.startswith(access.PERSONAL_PREFIX):
        return True, ""
    who = await access.person(session, schedule.org_id, owner, role)
    level = (await access.access_to(session, swarm, who)).level
    if not access.at_least(level, "run"):
        return False, "the person it runs as may no longer run this swarm"
    return True, ""


@activity.defn(name=START_SCHEDULED_RUN)
async def start_scheduled_run(data: ScheduledRunInput) -> str:
    # Imported here, like app/durable/stored_credentials.py, so the
    # worker loads the API's code and needs the database only when a
    # schedule actually fires.
    from app.api import service
    from app.api.db import get_session_factory
    from app.api.model_credentials import (
        ModelCredentialNotFoundError,
        NoDefaultCredentialError,
    )
    from app.api.models import Schedule
    from app.api.schedules import temporal_schedule_id
    from app.api.schemas import CredentialIn
    from app.security.audit import OUTCOME_DENIED, OUTCOME_FAILURE, OUTCOME_SUCCESS

    async with get_session_factory()() as session:
        schedule = await session.get(Schedule, data.schedule_id)
        if schedule is None:
            await (
                activity.client().get_schedule_handle(temporal_schedule_id(data.schedule_id))
            ).delete()
            return "deleted: the schedule no longer exists"
        if not schedule.enabled:
            return "skipped: paused"

        now = datetime.now(timezone.utc)
        org_id, schedule_id = schedule.org_id, schedule.id

        async def refused(reason: str, outcome: str) -> str:
            schedule.last_fired_at = now
            schedule.last_error = reason
            await session.commit()
            await _audit(org_id, schedule_id, outcome, {"reason": reason})
            return f"skipped: {reason}"

        allowed, why = await _owner_may_run(session, schedule)
        if allowed is None:
            return await refused(why, OUTCOME_FAILURE)
        if not allowed:
            schedule.enabled = False
            try:
                await (
                    activity.client().get_schedule_handle(temporal_schedule_id(schedule_id))
                ).pause(note=f"paused by SwarmForge: {why}")
            except Exception:  # noqa: BLE001 - paused in the database either way
                activity.logger.warning("couldn't pause schedule %s in Temporal", schedule_id)
            await _audit_pause(org_id, schedule_id, schedule.created_by, why)
            return await refused(f"paused: {why}", OUTCOME_DENIED)

        if schedule.last_run_id:
            try:
                # Reading it syncs its status from Temporal first.
                last = await service.get_run(session, org_id, schedule.last_run_id)
            except service.NotFoundError:
                last = None
            if last is not None and last.status.value in ACTIVE:
                return await refused(
                    "the run it started last time was still going", OUTCOME_FAILURE
                )

        try:
            swarm = await service.get_swarm(session, org_id, schedule.swarm_id)
            credential = (
                CredentialIn(kind="stored", credential_id=schedule.credential_id)
                if schedule.credential_id
                else None
            )
            run = await service.start_run(
                session,
                swarm,
                schedule.task,
                credential,
                owner_user_id=schedule.created_by,
                trigger="schedule",
                schedule_id=schedule_id,
                client=activity.client(),
            )
        except service.ToolPolicyRefused as exc:
            await session.rollback()
            return await refused(f"the org's tool policy refused it: {exc}", OUTCOME_DENIED)
        except (
            service.NotFoundError,
            service.NotEntitledError,
            ModelCredentialNotFoundError,
            NoDefaultCredentialError,
        ) as exc:
            await session.rollback()
            return await refused(str(exc), OUTCOME_FAILURE)

        schedule.last_run_id = run.id
        schedule.last_fired_at = now
        schedule.last_error = None
        await session.commit()
        await _audit(
            org_id,
            schedule_id,
            OUTCOME_SUCCESS,
            {"run_id": run.id, "swarm_id": swarm.id, "credential_id": run.credential_id},
        )
        return f"started run {run.id}"
