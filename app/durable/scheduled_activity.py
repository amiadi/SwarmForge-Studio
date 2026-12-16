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
  the org's tool policy now refuses one of the swarm's tools.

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
