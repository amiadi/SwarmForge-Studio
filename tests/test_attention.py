"""The home page's "needs you" list (`/v1/attention`, app/api/attention.py)."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.api.models import ApiKey, Run, RunStatus, Schedule, SwarmDefinition
from tests.conftest import DEFAULT_TEST_ORG

NOW = datetime.now(timezone.utc)


async def _swarm(factory, name="s", **fields):
    async with factory() as session:
        swarm = SwarmDefinition(
            org_id=fields.pop("org_id", DEFAULT_TEST_ORG),
            name=name,
            agents=[],
            visibility=fields.pop("visibility", "org"),
            org_level=fields.pop("org_level", "by_role"),
            created_at=NOW,
            updated_at=NOW,
            **fields,
        )
        session.add(swarm)
        await session.commit()
        return swarm.id


async def _run(
    factory,
    swarm_id,
    *,
    status=RunStatus.failed,
    days_ago=1,
    started_by="user-test",
    error="the model said no\nmore detail",
    org_id=DEFAULT_TEST_ORG,
):
    async with factory() as session:
        when = NOW - timedelta(days=days_ago)
        run = Run(
            org_id=org_id,
            swarm_id=swarm_id,
            task="t",
            status=status,
            error=error,
            started_by=started_by,
            created_at=when,
            updated_at=when,
        )
        session.add(run)
        await session.commit()
        return run.id


async def _schedule(factory, swarm_id, *, enabled=True, last_error=None, created_by="someone"):
    async with factory() as session:
        schedule = Schedule(
            org_id=DEFAULT_TEST_ORG,
            swarm_id=swarm_id,
            name="nightly",
            task="t",
            spec={"kind": "daily", "time": "09:00"},
            timezone="UTC",
            enabled=enabled,
            last_error=last_error,
            last_fired_at=NOW - timedelta(hours=1),
            created_by=created_by,
            created_at=NOW,
            updated_at=NOW,
        )
        session.add(schedule)
        await session.commit()
        return schedule.id


async def _key(factory, *, days, user_id="user-test", revoked=False):
    async with factory() as session:
        key = ApiKey(
            org_id=DEFAULT_TEST_ORG,
            user_id=user_id,
            name="ci",
            prefix=f"sfk_{uuid.uuid4().hex[:8]}",
            key_hash=uuid.uuid4().hex,
            role="editor",
            expires_at=NOW + timedelta(days=days),
            revoked_at=NOW if revoked else None,
            created_at=NOW,
        )
        session.add(key)
        await session.commit()
        return key.id


async def _items(client, **kwargs):
    resp = await client.get("/v1/attention", **kwargs)
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_empty_when_nothing_needs_you(api_client):
    assert await _items(api_client) == {"items": [], "dismissed": 0}


@pytest.mark.asyncio
async def test_failed_runs_of_the_last_week(api_client, sqlite_session_factory):
    swarm = await _swarm(sqlite_session_factory, "Billing")
    recent = await _run(sqlite_session_factory, swarm)
    await _run(sqlite_session_factory, swarm, days_ago=9)  # too old
    await _run(sqlite_session_factory, swarm, status=RunStatus.succeeded)
    await _run(sqlite_session_factory, swarm, org_id="org-other")  # another org
    items = (await _items(api_client))["items"]
    assert [(i["kind"], i["target_id"]) for i in items] == [("run_failed", recent)]
    assert items[0]["swarm_name"] == "Billing"
    assert items[0]["detail"] == "the model said no"  # first line only
    assert items[0]["severity"] == "high"


@pytest.mark.asyncio
async def test_viewers_see_only_the_failures_they_started(
    api_client, sqlite_session_factory, make_token
):
    swarm = await _swarm(sqlite_session_factory)
    mine = await _run(sqlite_session_factory, swarm, started_by="viewer-1")
    await _run(sqlite_session_factory, swarm, started_by="someone-else")
    viewer = {"Authorization": f"Bearer {make_token(roles=('viewer',), user_id='viewer-1')}"}
    items = (await _items(api_client, headers=viewer))["items"]
    assert [i["target_id"] for i in items] == [mine]


@pytest.mark.asyncio
async def test_paused_and_failing_schedules(api_client, sqlite_session_factory):
    swarm = await _swarm(sqlite_session_factory)
    paused = await _schedule(
        sqlite_session_factory, swarm, enabled=False, last_error="paused: the owner left"
    )
    failing = await _schedule(sqlite_session_factory, swarm, last_error="no saved model key")
    await _schedule(sqlite_session_factory, swarm)  # fine
    await _schedule(sqlite_session_factory, swarm, enabled=False)  # paused by a person
    items = (await _items(api_client))["items"]
    got = {(i["kind"], i["target_id"], i["detail"]) for i in items}
    assert got == {
        ("schedule_paused", paused, "the owner left"),
        ("schedule_failing", failing, "no saved model key"),
    }
    # The paused one is more pressing.
    assert items[0]["kind"] == "schedule_paused"


@pytest.mark.asyncio
async def test_own_api_keys_about_to_expire(api_client, sqlite_session_factory):
    soon = await _key(sqlite_session_factory, days=5)
    gone = await _key(sqlite_session_factory, days=-2)
    await _key(sqlite_session_factory, days=60)  # not soon
    await _key(sqlite_session_factory, days=-30)  # long gone
    await _key(sqlite_session_factory, days=3, revoked=True)
    await _key(sqlite_session_factory, days=3, user_id="someone-else")
    items = (await _items(api_client))["items"]
    assert {(i["target_id"], i["extra"]["expired"]) for i in items} == {
        (soon, "false"),
        (gone, "true"),
    }
    assert items[0]["target_id"] == gone  # expired comes first


@pytest.mark.asyncio
async def test_swarms_whose_sponsor_left(api_client, sqlite_session_factory, make_token):
    orphan = await _swarm(sqlite_session_factory, "orphan", org_level="view")
    await _swarm(sqlite_session_factory, "legacy")  # by role: no sponsor by design
    await _swarm(sqlite_session_factory, "kept", org_level="view", sponsor_id="u-9")
    items = (await _items(api_client))["items"]
    assert [(i["kind"], i["target_id"]) for i in items] == [("swarm_no_sponsor", orphan)]
    editor = {"Authorization": f"Bearer {make_token(roles=('editor',), user_id='e-1')}"}
    assert (await _items(api_client, headers=editor))["items"] == []


@pytest.mark.asyncio
async def test_clearing_an_item_is_per_person_and_can_be_undone(
    api_client, sqlite_session_factory, make_token
):
    swarm = await _swarm(sqlite_session_factory)
    await _run(sqlite_session_factory, swarm, started_by="user-test")
    [item] = (await _items(api_client))["items"]
    resp = await api_client.post("/v1/attention/dismissals", json={"key": item["key"]})
    assert resp.status_code == 204
    # Twice is fine.
    again = await api_client.post("/v1/attention/dismissals", json={"key": item["key"]})
    assert again.status_code == 204
    assert await _items(api_client) == {"items": [], "dismissed": 1}
    # Another admin still sees it.
    other = {"Authorization": f"Bearer {make_token(user_id='admin-2')}"}
    assert len((await _items(api_client, headers=other))["items"]) == 1
    assert (await api_client.delete("/v1/attention/dismissals")).status_code == 204
    assert len((await _items(api_client))["items"]) == 1


@pytest.mark.asyncio
async def test_a_new_failure_of_a_cleared_schedule_shows_again(api_client, sqlite_session_factory):
    swarm = await _swarm(sqlite_session_factory)
    schedule_id = await _schedule(sqlite_session_factory, swarm, last_error="no key")
    [item] = (await _items(api_client))["items"]
    await api_client.post("/v1/attention/dismissals", json={"key": item["key"]})
    assert (await _items(api_client))["items"] == []
    async with sqlite_session_factory() as session:
        schedule = await session.get(Schedule, schedule_id)
        schedule.last_fired_at = NOW
        await session.commit()
    assert len((await _items(api_client))["items"]) == 1


@pytest.mark.asyncio
async def test_a_bad_key_is_refused(api_client):
    resp = await api_client.post("/v1/attention/dismissals", json={"key": "<script>"})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_personal_space_works(api_client, make_token, sqlite_session_factory):
    personal = "personal:solo"
    swarm = await _swarm(sqlite_session_factory, org_id=personal)
    run = await _run(sqlite_session_factory, swarm, org_id=personal, started_by="solo")
    token = make_token(org_id=None, roles=(), user_id="solo")
    items = (await _items(api_client, headers={"Authorization": f"Bearer {token}"}))["items"]
    assert [i["target_id"] for i in items] == [run]
