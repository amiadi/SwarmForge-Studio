"""Scheduled runs (app/api/schedules.py, app/api/routers/schedules.py and
the worker's activity, app/durable/scheduled_activity.py).

SQLite and a fake Temporal: `FakeTemporal` keeps schedules in a dict the
way the real server's schedule API does, and the run starts go to a
mocked `Client` like the other API tests. What Temporal itself does with
a spec (time zones, next times) is checked against a real server in
tests/test_schedules_temporal_integration.py.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from temporalio import activity
from temporalio.client import ScheduleRange, ScheduleUpdateInput
from temporalio.service import RPCError, RPCStatusCode

from app.api import schedules as schedules_service
from app.api.models import Run, RunStatus, Schedule
from app.api.schedules import build_temporal_spec, check_once_in_future
from app.api.schemas import ScheduleSpecIn
from app.durable.scheduled_activity import start_scheduled_run
from app.durable.scheduled_workflow import ScheduledRunInput
from app.security.models import AuditEvent


def _not_found() -> RPCError:
    return RPCError("not found", RPCStatusCode.NOT_FOUND, b"")


class FakeHandle:
    def __init__(self, temporal: "FakeTemporal", schedule_id: str):
        self.temporal = temporal
        self.id = schedule_id

    async def describe(self):
        if self.id not in self.temporal.schedules:
            raise _not_found()
        schedule = self.temporal.schedules[self.id]
        return SimpleNamespace(
            schedule=schedule,
            info=SimpleNamespace(next_action_times=self.temporal.next_times),
        )

    async def update(self, updater):
        description = await self.describe()
        result = updater(ScheduleUpdateInput(description=description))
        self.temporal.schedules[self.id] = result.schedule
        self.temporal.calls.append(("update", self.id))

    async def delete(self):
        if self.id not in self.temporal.schedules:
            raise _not_found()
        del self.temporal.schedules[self.id]
        self.temporal.calls.append(("delete", self.id))


class FakeTemporal:
    def __init__(self):
        self.schedules: dict = {}
        self.calls: list = []
        self.next_times = [datetime(2027, 1, 3, 7, 0, tzinfo=timezone.utc)]

    async def create_schedule(self, schedule_id, schedule):
        self.schedules[schedule_id] = schedule
        self.calls.append(("create", schedule_id))

    def get_schedule_handle(self, schedule_id):
        return FakeHandle(self, schedule_id)


@pytest.fixture
def temporal(monkeypatch):
    fake = FakeTemporal()
    monkeypatch.setattr(schedules_service, "_client", AsyncMock(return_value=fake))
    return fake


@pytest.fixture
def run_client():
    """The mocked Temporal client run starts go to."""
    with patch("app.api.service.Client") as cls:
        client = AsyncMock()
        client.start_workflow = AsyncMock(return_value=MagicMock())
        handle = AsyncMock()
        from temporalio.client import WorkflowExecutionStatus

        handle.describe = AsyncMock(return_value=MagicMock(status=WorkflowExecutionStatus.RUNNING))
        client.get_workflow_handle = MagicMock(return_value=handle)
        cls.connect = AsyncMock(return_value=client)
        yield client


def _swarm(name="sched-swarm"):
    return {"name": name, "agents": [{"name": "a", "model": "m", "system_prompt": "s"}]}


def _schedule(**over):
    body = {
        "name": "morning report",
        "task": "write the morning report",
        "spec": {"kind": "weekly", "days": [4, 0], "time": "08:30"},
        "timezone": "Asia/Jerusalem",
    }
    body.update(over)
    return body


async def _local_credential(api_client):
    resp = await api_client.post(
        "/v1/model-credentials",
        json={
            "name": "lab",
            "kind": "local",
            "api_base": "http://localhost:11434",
            "is_default": True,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _new_swarm(api_client, name="sched-swarm", shared=False):
    """A swarm made by the default admin; `shared` opens it to the org the
    way every swarm was before teams (viewers see it, editors run it)."""
    body = _swarm(name) | ({"visibility": "org", "org_level": "by_role"} if shared else {})
    resp = await api_client.post("/v1/swarms", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


# --- turning a choice into Temporal's spec ---------------------------------


def test_spec_for_each_kind():
    weekly = build_temporal_spec(
        {"kind": "weekly", "days": [0, 4], "time": "08:30"}, "Asia/Jerusalem"
    )
    assert weekly.time_zone_name == "Asia/Jerusalem"
    (cal,) = weekly.calendars
    assert cal.hour == [ScheduleRange(8)] and cal.minute == [ScheduleRange(30)]
    assert cal.second == [ScheduleRange(0)]
    assert cal.day_of_week == [ScheduleRange(0), ScheduleRange(4)]

    daily = build_temporal_spec({"kind": "daily", "time": "23:05"}, "UTC").calendars[0]
    assert daily.hour == [ScheduleRange(23)]
    assert daily.day_of_week == (ScheduleRange(0, 6, 1),)  # every day

    monthly = build_temporal_spec({"kind": "monthly", "day": 15, "time": "06:00"}, "UTC")
    assert monthly.calendars[0].day_of_month == [ScheduleRange(15)]

    once = build_temporal_spec({"kind": "once", "date": "2027-02-03", "time": "10:00"}, "UTC")
    cal = once.calendars[0]
    assert (cal.year, cal.month, cal.day_of_month) == (
        [ScheduleRange(2027)],
        [ScheduleRange(2)],
        [ScheduleRange(3)],
    )

    cron = build_temporal_spec({"kind": "cron", "cron": "*/30 8-18 * * 0-4"}, "UTC")
    assert cron.cron_expressions == ["*/30 8-18 * * 0-4"] and not cron.calendars


@pytest.mark.parametrize(
    "spec, message",
    [
        ({"kind": "daily"}, "time must be HH:MM"),
        ({"kind": "daily", "time": "24:00"}, "time must be HH:MM"),
        ({"kind": "weekly", "time": "08:00", "days": []}, "needs days"),
        ({"kind": "weekly", "time": "08:00", "days": [7]}, "needs days"),
        ({"kind": "monthly", "time": "08:00", "day": 32}, "1 to 31"),
        ({"kind": "once", "time": "08:00"}, "YYYY-MM-DD"),
        ({"kind": "once", "time": "08:00", "date": "2027-02-30"}, "no such date"),
        ({"kind": "cron", "cron": "* * *"}, "five fields"),
        ({"kind": "cron", "cron": "* * * * ; rm"}, "five fields"),
    ],
)
def test_bad_specs_are_refused(spec, message):
    with pytest.raises(ValueError, match=message):
        ScheduleSpecIn(**spec)


def test_spec_keeps_only_its_own_fields():
    spec = ScheduleSpecIn(kind="weekly", time="08:00", days=[3, 1, 3], day=5, cron="x")
    assert spec.model_dump(exclude_none=True) == {"kind": "weekly", "time": "08:00", "days": [1, 3]}


def test_once_must_be_in_the_future_in_its_time_zone():
    now = datetime(2027, 1, 1, 6, 30, tzinfo=timezone.utc)  # 08:30 in Jerusalem
    spec = ScheduleSpecIn(kind="once", date="2027-01-01", time="08:00")
    with pytest.raises(ValueError, match="in the future"):
        check_once_in_future(spec, "Asia/Jerusalem", now)
    # The same wall time is still ahead in New York.
    check_once_in_future(spec, "America/New_York", now)


# --- the API ---------------------------------------------------------------


async def test_create_list_and_audit(api_client, temporal, sqlite_session_factory):
    swarm = await _new_swarm(api_client)
    resp = await api_client.post(f"/v1/swarms/{swarm['id']}/schedules", json=_schedule())
    assert resp.status_code == 201, resp.text
    created = resp.json()
    assert created["spec"] == {"kind": "weekly", "days": [0, 4], "time": "08:30"}
    assert created["timezone"] == "Asia/Jerusalem"
    assert created["enabled"] is True
    assert created["created_by"] == "user-test"
    assert created["scheduler"] == "ok"
    assert created["next_runs"] == ["2027-01-03T07:00:00Z"]

    temporal_id = f"swarmforge-schedule-{created['id']}"
    stored = temporal.schedules[temporal_id]
    assert stored.state.paused is False and stored.state.limited_actions is False
    assert stored.action.args[0].schedule_id == created["id"]
    assert stored.action.task_queue == "swarmforge-swarm"
    # Temporal holds the timing and the id only, never the task.
    assert "morning report" not in repr(stored.action)

    listed = (await api_client.get(f"/v1/swarms/{swarm['id']}/schedules")).json()
    assert [s["id"] for s in listed] == [created["id"]]

    async with sqlite_session_factory() as session:
        actions = (await session.scalars(select(AuditEvent.action))).all()
    assert "schedule.create" in actions


async def test_viewer_reads_but_cannot_change(api_client, temporal, make_token):
    swarm = await _new_swarm(api_client, shared=True)
    viewer = {"Authorization": f"Bearer {make_token(roles=('viewer',), user_id='v')}"}
    url = f"/v1/swarms/{swarm['id']}/schedules"
    assert (await api_client.get(url, headers=viewer)).status_code == 200
    assert (await api_client.post(url, json=_schedule(), headers=viewer)).status_code == 403
    private = await _new_swarm(api_client, "private-swarm")
    url = f"/v1/swarms/{private['id']}/schedules"
    assert (await api_client.get(url, headers=viewer)).status_code == 404
    outsider = {"Authorization": f"Bearer {make_token(org_id='org-other')}"}
    assert (await api_client.get(url, headers=outsider)).status_code == 404


async def test_bad_input_is_refused(api_client, temporal):
    swarm = await _new_swarm(api_client)
    url = f"/v1/swarms/{swarm['id']}/schedules"
    resp = await api_client.post(url, json=_schedule(timezone="Mars/Olympus"))
    assert resp.status_code == 400 and "time zone" in resp.json()["detail"]
    resp = await api_client.post(
        url, json=_schedule(spec={"kind": "once", "date": "2020-01-01", "time": "09:00"})
    )
    assert resp.status_code == 400 and "future" in resp.json()["detail"]
    resp = await api_client.post(url, json=_schedule(spec={"kind": "weekly", "time": "9"}))
    assert resp.status_code == 422
    resp = await api_client.post(url, json=_schedule(credential_id="nope"))
    assert resp.status_code == 404
    assert temporal.schedules == {}


async def test_once_is_limited_to_one_firing(api_client, temporal):
    swarm = await _new_swarm(api_client)
    when = (datetime.now(ZoneInfo("Asia/Jerusalem")) + timedelta(days=2)).strftime("%Y-%m-%d")
    resp = await api_client.post(
        f"/v1/swarms/{swarm['id']}/schedules",
        json=_schedule(spec={"kind": "once", "date": when, "time": "09:00"}),
    )
    assert resp.status_code == 201, resp.text
    (stored,) = temporal.schedules.values()
    assert stored.state.limited_actions is True and stored.state.remaining_actions == 1


async def test_temporal_down_saves_nothing(api_client, monkeypatch, sqlite_session_factory):
    monkeypatch.setattr(
        schedules_service, "_client", AsyncMock(side_effect=RuntimeError("connection refused"))
    )
    swarm = await _new_swarm(api_client)
    resp = await api_client.post(f"/v1/swarms/{swarm['id']}/schedules", json=_schedule())
    assert resp.status_code == 503
    assert "Temporal" in resp.json()["detail"]
    async with sqlite_session_factory() as session:
        assert (await session.scalars(select(Schedule))).all() == []


async def test_pause_resume_and_edit(api_client, temporal):
    swarm = await _new_swarm(api_client)
    created = (
        await api_client.post(f"/v1/swarms/{swarm['id']}/schedules", json=_schedule())
    ).json()
    url = f"/v1/swarms/{swarm['id']}/schedules/{created['id']}"
    temporal_id = f"swarmforge-schedule-{created['id']}"

    paused = await api_client.patch(url, json={"enabled": False})
    assert paused.status_code == 200, paused.text
    assert paused.json()["enabled"] is False and paused.json()["next_runs"] == []
    assert temporal.schedules[temporal_id].state.paused is True

    resumed = (await api_client.patch(url, json={"enabled": True})).json()
    assert resumed["enabled"] is True
    assert temporal.schedules[temporal_id].state.paused is False

    temporal.calls.clear()
    # Only the task: nothing to change in Temporal.
    renamed = (await api_client.patch(url, json={"task": "a new task"})).json()
    assert renamed["task"] == "a new task"
    assert temporal.calls == []

    moved = await api_client.patch(
        url, json={"spec": {"kind": "daily", "time": "06:15"}, "timezone": "UTC"}
    )
    assert moved.status_code == 200, moved.text
    cal = temporal.schedules[temporal_id].spec.calendars[0]
    assert cal.hour == [ScheduleRange(6)] and cal.minute == [ScheduleRange(15)]
    assert temporal.schedules[temporal_id].spec.time_zone_name == "UTC"


async def test_missing_in_temporal_is_shown_and_recreated(api_client, temporal):
    swarm = await _new_swarm(api_client)
    created = (
        await api_client.post(f"/v1/swarms/{swarm['id']}/schedules", json=_schedule())
    ).json()
    temporal.schedules.clear()
    listed = (await api_client.get(f"/v1/swarms/{swarm['id']}/schedules")).json()
    assert listed[0]["scheduler"] == "missing"
    again = await api_client.patch(f"/v1/swarms/{swarm['id']}/schedules/{created['id']}", json={})
    assert again.status_code == 200
    assert again.json()["scheduler"] == "ok"
    assert f"swarmforge-schedule-{created['id']}" in temporal.schedules


async def test_unreachable_temporal_still_lists(api_client, temporal, monkeypatch):
    swarm = await _new_swarm(api_client)
    await api_client.post(f"/v1/swarms/{swarm['id']}/schedules", json=_schedule())
    monkeypatch.setattr(schedules_service, "_client", AsyncMock(side_effect=OSError("down")))
    listed = (await api_client.get(f"/v1/swarms/{swarm['id']}/schedules")).json()
    assert listed[0]["scheduler"] == "unreachable"


async def test_delete_schedule_and_swarm(api_client, temporal, sqlite_session_factory):
    swarm = await _new_swarm(api_client)
    url = f"/v1/swarms/{swarm['id']}/schedules"
    one = (await api_client.post(url, json=_schedule(name="one"))).json()
    two = (await api_client.post(url, json=_schedule(name="two"))).json()

    assert (await api_client.delete(f"{url}/{one['id']}")).status_code == 204
    assert f"swarmforge-schedule-{one['id']}" not in temporal.schedules
    assert (await api_client.delete(f"{url}/{one['id']}")).status_code == 404

    assert (await api_client.delete(f"/v1/swarms/{swarm['id']}")).status_code == 204
    assert temporal.schedules == {}
    async with sqlite_session_factory() as session:
        assert (await session.scalars(select(Schedule))).all() == []
    assert two["id"]


async def test_run_now(api_client, temporal, run_client, make_token):
    await _local_credential(api_client)
    swarm = await _new_swarm(api_client, shared=True)
    created = (
        await api_client.post(f"/v1/swarms/{swarm['id']}/schedules", json=_schedule())
    ).json()
    other = {"Authorization": f"Bearer {make_token(user_id='presser', roles=('editor',))}"}
    resp = await api_client.post(
        f"/v1/swarms/{swarm['id']}/schedules/{created['id']}/run", headers=other
    )
    assert resp.status_code == 201, resp.text
    run = resp.json()
    assert run["trigger"] == "schedule"
    assert run["schedule_id"] == created["id"]
    assert run["started_by"] == "presser"
    assert run["task"] == "write the morning report"

    listed = (await api_client.get(f"/v1/swarms/{swarm['id']}/schedules")).json()
    assert listed[0]["last_run_id"] == run["id"]
    assert listed[0]["last_run_status"] == "running"


async def test_run_now_without_a_key(api_client, temporal, run_client):
    swarm = await _new_swarm(api_client)
    created = (
        await api_client.post(f"/v1/swarms/{swarm['id']}/schedules", json=_schedule())
    ).json()
    resp = await api_client.post(f"/v1/swarms/{swarm['id']}/schedules/{created['id']}/run")
    assert resp.status_code == 400


# --- the worker's activity -------------------------------------------------


@pytest.fixture
def worker_client(monkeypatch, run_client):
    """`activity.client()` inside the activity: the worker's own client."""
    schedule_handle = AsyncMock()
    run_client.get_schedule_handle = MagicMock(return_value=schedule_handle)
    monkeypatch.setattr(activity, "client", lambda: run_client)
    return run_client


async def _schedule_row(api_client, temporal, **over):
    swarm = await _new_swarm(api_client, over.pop("swarm_name", "sched-swarm"))
    created = (
        await api_client.post(f"/v1/swarms/{swarm['id']}/schedules", json=_schedule(**over))
    ).json()
    return swarm, created


async def test_firing_starts_a_run(api_client, temporal, worker_client, sqlite_session_factory):
    await _local_credential(api_client)
    swarm, created = await _schedule_row(api_client, temporal)

    result = await start_scheduled_run(ScheduledRunInput(schedule_id=created["id"]))
    assert result.startswith("started run ")

    # Started with the worker's own client, as the schedule's maker.
    assert worker_client.start_workflow.await_count == 1
    async with sqlite_session_factory() as session:
        (run,) = (await session.scalars(select(Run))).all()
        schedule = await session.get(Schedule, created["id"])
        events = (
            await session.scalars(select(AuditEvent).where(AuditEvent.action == "schedule.fire"))
        ).all()
    assert run.trigger == "schedule" and run.schedule_id == created["id"]
    assert run.started_by == "user-test"
    assert run.status == RunStatus.running
    assert schedule.last_run_id == run.id and schedule.last_error is None
    assert schedule.last_fired_at is not None
    assert [e.outcome for e in events] == ["success"]
    assert events[0].actor_type == "system"

    # The run is still going at the next firing: that one is skipped.
    again = await start_scheduled_run(ScheduledRunInput(schedule_id=created["id"]))
    assert again.startswith("skipped: the run it started last time was still going")
    assert worker_client.start_workflow.await_count == 1
    async with sqlite_session_factory() as session:
        schedule = await session.get(Schedule, created["id"])
    assert "still going" in schedule.last_error

    # Once it has finished, the next firing starts a new one.
    async with sqlite_session_factory() as session:
        finished = await session.get(Run, run.id)
        finished.status = RunStatus.succeeded
        await session.commit()
    third = await start_scheduled_run(ScheduledRunInput(schedule_id=created["id"]))
    assert third.startswith("started run ")


async def test_firing_without_a_key_records_why(
    api_client, temporal, worker_client, sqlite_session_factory
):
    _, created = await _schedule_row(api_client, temporal)
    result = await start_scheduled_run(ScheduledRunInput(schedule_id=created["id"]))
    assert result.startswith("skipped:")
    async with sqlite_session_factory() as session:
        schedule = await session.get(Schedule, created["id"])
        runs = (await session.scalars(select(Run))).all()
    assert runs == []
    assert "default" in schedule.last_error
    listed = (await api_client.get(f"/v1/swarms/{schedule.swarm_id}/schedules")).json()
    assert listed[0]["last_error"] == schedule.last_error


async def test_firing_refused_by_tool_policy(
    api_client, temporal, worker_client, sqlite_session_factory
):
    await _local_credential(api_client)
    _, created = await _schedule_row(api_client, temporal)
    with patch(
        "app.api.service.tool_policy_store.refusals_for_agents",
        return_value=["a: tool 'shell' is not allowed"],
    ):
        result = await start_scheduled_run(ScheduledRunInput(schedule_id=created["id"]))
    assert "tool policy" in result
    async with sqlite_session_factory() as session:
        events = (
            await session.scalars(select(AuditEvent).where(AuditEvent.action == "schedule.fire"))
        ).all()
    assert [e.outcome for e in events] == ["denied"]


async def test_firing_of_a_deleted_schedule_removes_it_from_temporal(worker_client, api_client):
    result = await start_scheduled_run(ScheduledRunInput(schedule_id="gone"))
    assert result.startswith("deleted")
    worker_client.get_schedule_handle.assert_called_once_with("swarmforge-schedule-gone")
    worker_client.get_schedule_handle.return_value.delete.assert_awaited_once()


async def test_firing_while_paused_does_nothing(api_client, temporal, worker_client):
    await _local_credential(api_client)
    swarm, created = await _schedule_row(api_client, temporal, enabled=False)
    result = await start_scheduled_run(ScheduledRunInput(schedule_id=created["id"]))
    assert result == "skipped: paused"
    assert worker_client.start_workflow.await_count == 0
    assert swarm


# --- schedules and swarm access (teams, stage 1) ---------------------------


async def test_firing_pauses_when_the_owner_may_no_longer_run(
    api_client, temporal, worker_client, sqlite_session_factory
):
    await _local_credential(api_client)
    swarm, created = await _schedule_row(api_client, temporal, swarm_name="private-one")
    # The swarm is private and its maker was the sponsor. Hand the
    # sponsorship to someone else: the maker no longer reaches the swarm.
    moved = await api_client.patch(
        f"/v1/swarms/{swarm['id']}/access", json={"sponsor_id": "someone-else"}
    )
    assert moved.status_code == 200, moved.text

    result = await start_scheduled_run(ScheduledRunInput(schedule_id=created["id"]))
    assert result.startswith("skipped: paused:")
    assert worker_client.start_workflow.await_count == 0
    worker_client.get_schedule_handle.return_value.pause.assert_awaited_once()
    async with sqlite_session_factory() as session:
        schedule = await session.get(Schedule, created["id"])
        runs = (await session.scalars(select(Run))).all()
        events = (
            await session.scalars(select(AuditEvent).where(AuditEvent.action == "schedule.pause"))
        ).all()
    assert runs == []
    assert schedule.enabled is False
    assert "may no longer run" in schedule.last_error
    assert len(events) == 1 and events[0].actor_type == "system"


async def test_firing_waits_when_zitadel_cant_say(
    api_client, temporal, worker_client, sqlite_session_factory
):
    from app.api import api_key_owners

    await _local_credential(api_client)
    _, created = await _schedule_row(api_client, temporal)
    with patch.object(
        api_key_owners, "owner", AsyncMock(side_effect=api_key_owners.OwnerCheckUnavailable())
    ):
        result = await start_scheduled_run(ScheduledRunInput(schedule_id=created["id"]))
    assert result.startswith("skipped:")
    assert worker_client.start_workflow.await_count == 0
    worker_client.get_schedule_handle.return_value.pause.assert_not_called()
    async with sqlite_session_factory() as session:
        schedule = await session.get(Schedule, created["id"])
    assert schedule.enabled is True


async def test_run_as_me_takes_a_schedule_over(api_client, temporal, make_token):
    swarm = await _new_swarm(api_client, "taken-over", shared=True)
    created = (
        await api_client.post(f"/v1/swarms/{swarm['id']}/schedules", json=_schedule())
    ).json()
    editor = {"Authorization": f"Bearer {make_token(roles=('editor',), user_id='ed')}"}
    resp = await api_client.patch(
        f"/v1/swarms/{swarm['id']}/schedules/{created['id']}",
        json={"run_as_me": True},
        headers=editor,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["created_by"] == "ed"

    # A viewer can't take over someone else's schedule.
    viewer = {"Authorization": f"Bearer {make_token(roles=('viewer',), user_id='vv')}"}
    resp = await api_client.patch(
        f"/v1/swarms/{swarm['id']}/schedules/{created['id']}",
        json={"run_as_me": True},
        headers=viewer,
    )
    assert resp.status_code == 403
