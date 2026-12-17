"""Scheduled runs against a real Temporal server (Temporal's local dev
server, started by the SDK): that the spec built from a person's choice
fires when they meant in their time zone, that saving it again replaces
it (pausing included), and that a firing reaches the worker's activity.

Like tests/test_durable_workflows_integration.py this downloads the
server, so it runs in CI and is deselected where that download isn't
allowed. The activity is a stand-in; tests/test_schedules.py covers the
real one.
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from app.api import schedules as schedules_service
from app.api.models import Schedule
from app.durable.scheduled_workflow import (
    START_SCHEDULED_RUN,
    ScheduledRunInput,
    ScheduledRunWorkflow,
)

pytestmark = pytest.mark.asyncio(loop_scope="module")

JERUSALEM = ZoneInfo("Asia/Jerusalem")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env():
    async with await WorkflowEnvironment.start_local() as environment:
        yield environment


def _row(spec: dict, tz: str = "Asia/Jerusalem", enabled: bool = True) -> Schedule:
    now = datetime.now(timezone.utc)
    return Schedule(
        id=str(uuid.uuid4()),
        org_id="org-it",
        swarm_id="swarm-it",
        name="it",
        task="t",
        spec=spec,
        timezone=tz,
        enabled=enabled,
        created_at=now,
        updated_at=now,
    )


async def _describe(env: WorkflowEnvironment, row: Schedule):
    handle = env.client.get_schedule_handle(schedules_service.temporal_schedule_id(row.id))
    return await handle.describe()


@pytest.fixture
def use_env_client(env, monkeypatch):
    async def client():
        return env.client

    monkeypatch.setattr(schedules_service, "_client", client)


async def test_weekly_fires_on_the_chosen_days_and_time_in_its_zone(env, use_env_client):
    row = _row({"kind": "weekly", "days": [0, 4], "time": "08:30"})
    await schedules_service._put_in_temporal(row)
    info = (await _describe(env, row)).info
    assert len(info.next_action_times) >= 4
    for moment in info.next_action_times:
        local = moment.astimezone(JERUSALEM)
        # Python: Monday is 0, so Sunday is 6 and Thursday is 3.
        assert local.weekday() in (6, 3)
        assert (local.hour, local.minute) == (8, 30)


async def test_once_fires_one_time(env, use_env_client):
    when = datetime.now(JERUSALEM) + timedelta(days=3)
    row = _row({"kind": "once", "date": when.strftime("%Y-%m-%d"), "time": "10:15"})
    await schedules_service._put_in_temporal(row)
    description = await _describe(env, row)
    assert description.schedule.state.limited_actions
    assert description.schedule.state.remaining_actions == 1
    (only,) = description.info.next_action_times
    local = only.astimezone(JERUSALEM)
    assert (local.date(), local.hour, local.minute) == (when.date(), 10, 15)


async def test_cron_and_monthly(env, use_env_client):
    cron = _row({"kind": "cron", "cron": "0 9 * * 1-5"}, tz="UTC")
    await schedules_service._put_in_temporal(cron)
    for moment in (await _describe(env, cron)).info.next_action_times:
        assert moment.astimezone(timezone.utc).hour == 9 and moment.weekday() < 5

    monthly = _row({"kind": "monthly", "day": 31, "time": "07:00"})
    await schedules_service._put_in_temporal(monthly)
    for moment in (await _describe(env, monthly)).info.next_action_times:
        assert moment.astimezone(JERUSALEM).day == 31


async def test_saving_again_replaces_it_and_pauses(env, use_env_client):
    row = _row({"kind": "daily", "time": "06:00"})
    await schedules_service._put_in_temporal(row)
    row.enabled = False
    row.spec = {"kind": "daily", "time": "07:45"}
    await schedules_service._put_in_temporal(row)
    description = await _describe(env, row)
    assert description.schedule.state.paused
    (calendar,) = description.schedule.spec.calendars
    assert calendar.hour[0].start == 7 and calendar.minute[0].start == 45

    await schedules_service._delete_in_temporal(row.id)
    # Deleting what's already gone is fine.
    await schedules_service._delete_in_temporal(row.id)


async def test_a_firing_reaches_the_activity(env, use_env_client):
    fired: asyncio.Queue[str] = asyncio.Queue()

    @activity.defn(name=START_SCHEDULED_RUN)
    async def stand_in(data: ScheduledRunInput) -> str:
        await fired.put(data.schedule_id)
        return "started run test"

    row = _row({"kind": "daily", "time": "03:00"})
    await schedules_service._put_in_temporal(row)
    async with Worker(
        env.client,
        task_queue="swarmforge-swarm",
        workflows=[ScheduledRunWorkflow],
        activities=[stand_in],
    ):
        handle = env.client.get_schedule_handle(schedules_service.temporal_schedule_id(row.id))
        await handle.trigger()
        assert await asyncio.wait_for(fired.get(), timeout=30) == row.id
