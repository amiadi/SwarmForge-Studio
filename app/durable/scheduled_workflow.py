"""The workflow a schedule starts each time it fires.

A schedule (app/api/schedules.py) is a Temporal Schedule whose action
starts `ScheduledRunWorkflow` with the schedule's id. The workflow only
calls one activity, `start_scheduled_run` (app/durable/
scheduled_activity.py), which reads the schedule from the database as it
is now and starts the swarm run the same way the API does, so the run
gets its row, its events and its place in the runs list like any other.

It is a workflow and not the schedule's action directly because a run
must have its database row before its `SwarmWorkflow` starts, and only
an activity may touch the database.

The activity is named, not imported, so this module stays free of
everything the activity needs (the database, the API's code) when
Temporal's sandbox imports it.
"""

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

START_SCHEDULED_RUN = "start_scheduled_run"


@dataclass
class ScheduledRunInput:
    schedule_id: str


@workflow.defn
class ScheduledRunWorkflow:
    @workflow.run
    async def run(self, data: ScheduledRunInput) -> str:
        # A few retries for a database or Temporal blip; the activity
        # itself turns "nothing to run" cases (no key, a refused tool, a
        # run still going) into a result, not a failure.
        result: str = await workflow.execute_activity(
            START_SCHEDULED_RUN,
            data,
            result_type=str,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=RetryPolicy(
                maximum_attempts=3,
                initial_interval=timedelta(seconds=5),
                backoff_coefficient=2.0,
            ),
        )
        return result
