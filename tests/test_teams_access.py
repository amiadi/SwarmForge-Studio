"""Teams and who may do what on a swarm (teams model, stage 1).

The access engine itself (`app.api.access.work_out`) is tested on plain
objects; the rest goes through the API, on SQLite with a mocked
Temporal, like tests/test_web_interface_api.py.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select
from temporalio.client import WorkflowExecutionStatus

from app.api import access
from app.api.access import Person, work_out
from app.api.models import ResourceGrant, TeamMember
from app.security.models import AuditEvent

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


def _swarm_obj(**over):
    base = dict(
        visibility="private", org_level="view", owner_team_id=None, sponsor_id=None
    )
    base.update(over)
    return SimpleNamespace(**base)


def _who(user_id="u", role="editor", teams=(), maintains=(), personal=False):
    return Person(user_id, role, frozenset(teams), frozenset(maintains), personal)


def _grant(level, principal_type="user", principal_id="u", expires_at=None):
    return SimpleNamespace(
        id="g",
        level=level,
        principal_type=principal_type,
        principal_id=principal_id,
        expires_at=expires_at,
    )


# --- the engine ------------------------------------------------------------


def test_private_swarm_reaches_no_one_by_default():
    assert work_out(_swarm_obj(), _who(), [], NOW).level is None


def test_sponsor_owns_and_admin_owns_unless_restricted():
    assert work_out(_swarm_obj(sponsor_id="u"), _who(), [], NOW).level == "own"
    admin = _who(user_id="a", role="admin")
    assert work_out(_swarm_obj(), admin, [], NOW).level == "own"
    assert work_out(_swarm_obj(visibility="restricted"), admin, [], NOW).level is None


def test_org_visibility_gives_the_org_level_or_by_role():
    viewer = _who(role="viewer")
    editor = _who(role="editor")
    shared = _swarm_obj(visibility="org", org_level="run")
    assert work_out(shared, viewer, [], NOW).level == "run"
    assert work_out(shared, editor, [], NOW).level == "run"
    by_role = _swarm_obj(visibility="org", org_level="by_role")
    assert work_out(by_role, viewer, [], NOW).level == "view"
    assert work_out(by_role, editor, [], NOW).level == "edit"


def test_owner_team_gives_edit_and_its_maintainers_own():
    swarm = _swarm_obj(owner_team_id="t")
    assert work_out(swarm, _who(teams=["t"]), [], NOW).level == "edit"
    assert work_out(swarm, _who(teams=["t"], maintains=["t"]), [], NOW).level == "own"
    # Not in a restricted swarm.
    closed = _swarm_obj(owner_team_id="t", visibility="restricted")
    assert work_out(closed, _who(teams=["t"], maintains=["t"]), [], NOW).level is None


def test_the_role_caps_what_a_grant_gives():
    viewer = _who(role="viewer")
    found = work_out(_swarm_obj(), viewer, [_grant("own")], NOW)
    assert found.level == "run" and found.uncapped == "own"
    assert work_out(_swarm_obj(), _who(role=None), [_grant("own")], NOW).level is None


def test_expired_grants_count_for_nothing():
    old = _grant("edit", expires_at=NOW - timedelta(minutes=1))
    assert work_out(_swarm_obj(), _who(), [old], NOW).level is None
    live = _grant("edit", expires_at=NOW + timedelta(days=1))
    assert work_out(_swarm_obj(), _who(), [live], NOW).level == "edit"


def test_restricted_swarm_counts_grants_and_the_sponsor_only():
    swarm = _swarm_obj(visibility="restricted", sponsor_id="s")
    assert work_out(swarm, _who(user_id="s"), [], NOW).level == "own"
    assert work_out(swarm, _who(), [_grant("run")], NOW).level == "run"


def test_personal_space_owns_everything_and_keys_keep_their_role():
    found = work_out(_swarm_obj(), _who(role=None, personal=True), [], NOW)
    assert found.uncapped == "own"
    keyed = work_out(_swarm_obj(), _who(role="viewer", personal=True), [], NOW)
    assert keyed.level == "view"


def test_trace_is_for_editors_and_the_runs_starter():
    assert access.can_see_trace("edit", "x", "u")
    assert access.can_see_trace("view", "u", "u")
    assert not access.can_see_trace("run", "x", "u")
    assert not access.can_see_trace(None, "u", "u")


# --- through the API ---------------------------------------------------------


def _swarm(name="team-swarm", **extra):
    body = {"name": name, "agents": [{"name": "a", "model": "m", "system_prompt": "s"}]}
    body.update(extra)
    return body


def _temporal(mock_client_cls):
    client = AsyncMock()
    client.start_workflow = AsyncMock(return_value=MagicMock())
    handle = AsyncMock()
    handle.describe = AsyncMock(
        return_value=MagicMock(status=WorkflowExecutionStatus.RUNNING)
    )
    client.get_workflow_handle = MagicMock(return_value=handle)
    mock_client_cls.connect = AsyncMock(return_value=client)
    return client


@pytest.fixture
def as_user(make_token):
    def _headers(user_id, role="editor"):
        return {"Authorization": f"Bearer {make_token(roles=(role,), user_id=user_id)}"}

    return _headers


async def test_new_swarm_is_private_to_its_maker(api_client, as_user):
    alice = as_user("alice")
    created = await api_client.post("/v1/swarms", json=_swarm(), headers=alice)
    assert created.status_code == 201, created.text
    swarm = created.json()
    assert swarm["visibility"] == "private"
    assert swarm["sponsor_id"] == "alice"
    assert swarm["my_access"] == "own"

    bob = as_user("bob")
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}", headers=bob)).status_code == 404
    listed = (await api_client.get("/v1/swarms", headers=bob)).json()
    assert swarm["id"] not in {s["id"] for s in listed}
    # An admin still sees it.
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}")).status_code == 200


async def test_too_low_a_level_is_refused_and_audited(
    api_client, as_user, sqlite_session_factory
):
    swarm = (
        await api_client.post(
            "/v1/swarms", json=_swarm(visibility="org", org_level="view")
        )
    ).json()
    bob = as_user("bob")
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}", headers=bob)).status_code == 200
    changed = await api_client.patch(
        f"/v1/swarms/{swarm['id']}", json={"description": "x"}, headers=bob
    )
    assert changed.status_code == 403
    async with sqlite_session_factory() as session:
        denied = (
            await session.scalars(select(AuditEvent).where(AuditEvent.action == "authz.denied"))
        ).all()
    assert any((e.details or {}).get("required") == "swarm:edit" for e in denied)


async def test_teams_and_grants_open_a_swarm(api_client, as_user, sqlite_session_factory):
    team = await api_client.post("/v1/teams", json={"name": "Research"})
    assert team.status_code == 201, team.text
    team_id = team.json()["id"]
    added = await api_client.post(f"/v1/teams/{team_id}/members", json={"user_id": "carol"})
    assert added.status_code == 201, added.text

    swarm = (await api_client.post("/v1/swarms", json=_swarm(owner_team_id=team_id))).json()
    assert swarm["owner_team_id"] == team_id
    carol = as_user("carol")
    mine = await api_client.get(f"/v1/swarms/{swarm['id']}", headers=carol)
    assert mine.status_code == 200 and mine.json()["my_access"] == "edit"

    dave = as_user("dave", role="viewer")
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}", headers=dave)).status_code == 404
    granted = await api_client.post(
        f"/v1/swarms/{swarm['id']}/access/grants",
        json={"principal_type": "user", "principal_id": "dave", "level": "own"},
    )
    assert granted.status_code == 201, granted.text
    # A viewer's role caps them at run.
    seen = await api_client.get(f"/v1/swarms/{swarm['id']}/access", headers=dave)
    assert seen.json()["my_access"] == "run"
    assert seen.json()["my_uncapped"] == "own"
    assert seen.json()["can_manage"] is False

    revoked = await api_client.delete(
        f"/v1/swarms/{swarm['id']}/access/grants/{granted.json()['id']}"
    )
    assert revoked.status_code == 204
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}", headers=dave)).status_code == 404

    async with sqlite_session_factory() as session:
        actions = {
            e.action for e in (await session.scalars(select(AuditEvent))).all()
        }
    assert {"team.create", "team.member.add", "swarm.access.grant", "swarm.access.revoke"} <= (
        actions
    )


async def test_no_one_grants_more_than_they_hold(api_client, as_user):
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    await api_client.post(
        f"/v1/swarms/{swarm['id']}/access/grants",
        json={"principal_type": "user", "principal_id": "erin", "level": "edit"},
    )
    erin = as_user("erin")
    resp = await api_client.post(
        f"/v1/swarms/{swarm['id']}/access/grants",
        json={"principal_type": "user", "principal_id": "frank", "level": "view"},
        headers=erin,
    )
    assert resp.status_code == 403  # managing access needs own


async def test_expiry_must_be_in_the_future(api_client):
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    resp = await api_client.post(
        f"/v1/swarms/{swarm['id']}/access/grants",
        json={"principal_type": "user", "principal_id": "x", "level": "view", "expires_at": past},
    )
    assert resp.status_code == 400


async def test_restricted_swarm_shuts_out_admins_until_they_join(
    api_client, as_user, sqlite_session_factory
):
    alice = as_user("alice")
    swarm = (
        await api_client.post("/v1/swarms", json=_swarm(visibility="restricted"), headers=alice)
    ).json()
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}")).status_code == 404

    short = await api_client.post(f"/v1/swarms/{swarm['id']}/access/join", json={"reason": "x"})
    assert short.status_code == 422
    joined = await api_client.post(
        f"/v1/swarms/{swarm['id']}/access/join", json={"reason": "incident review"}
    )
    assert joined.status_code == 200, joined.text
    assert joined.json()["my_access"] == "own"
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}")).status_code == 200
    async with sqlite_session_factory() as session:
        joins = (
            await session.scalars(
                select(AuditEvent).where(AuditEvent.action == "swarm.access.admin_join")
            )
        ).all()
    assert len(joins) == 1

    # Joining is only for restricted swarms.
    open_swarm = (await api_client.post("/v1/swarms", json=_swarm(name="open"))).json()
    again = await api_client.post(
        f"/v1/swarms/{open_swarm['id']}/access/join", json={"reason": "why not"}
    )
    assert again.status_code == 409


async def test_existing_style_swarm_keeps_role_based_reach(api_client, as_user):
    swarm = (
        await api_client.post("/v1/swarms", json=_swarm(visibility="org", org_level="by_role"))
    ).json()
    viewer = as_user("v", role="viewer")
    editor = as_user("e", role="editor")
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}", headers=viewer)).json()[
        "my_access"
    ] == "view"
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}", headers=editor)).json()[
        "my_access"
    ] == "edit"
    # Deleting needs own: an editor can't, an admin can.
    assert (
        await api_client.delete(f"/v1/swarms/{swarm['id']}", headers=editor)
    ).status_code == 403
    assert (await api_client.delete(f"/v1/swarms/{swarm['id']}")).status_code == 204


async def test_deleting_a_swarm_removes_its_grants(api_client, sqlite_session_factory):
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    await api_client.post(
        f"/v1/swarms/{swarm['id']}/access/grants",
        json={"principal_type": "org", "level": "view"},
    )
    assert (await api_client.delete(f"/v1/swarms/{swarm['id']}")).status_code == 204
    async with sqlite_session_factory() as session:
        assert (await session.scalars(select(ResourceGrant))).all() == []


@patch("app.api.service.Client")
async def test_trace_is_hidden_below_edit_except_for_your_own_runs(cls, api_client, as_user):
    _temporal(cls)
    swarm = (
        await api_client.post("/v1/swarms", json=_swarm(visibility="org", org_level="run"))
    ).json()
    run = (
        await api_client.post(
            f"/v1/swarms/{swarm['id']}/runs",
            json={"task": "t", "credential": {"kind": "api_key", "api_key": "sk"}},
        )
    ).json()
    gina = as_user("gina")
    read = await api_client.get(f"/v1/runs/{run['id']}", headers=gina)
    assert read.status_code == 200 and read.json()["trace_visible"] is False
    assert (
        await api_client.get(f"/v1/runs/{run['id']}/timeline", headers=gina)
    ).status_code == 403
    # Gina can still stop... no: stopping someone else's run needs edit.
    assert (
        await api_client.post(f"/v1/runs/{run['id']}/cancel", headers=gina)
    ).status_code == 403

    hers = (
        await api_client.post(
            f"/v1/swarms/{swarm['id']}/runs",
            json={"task": "t", "credential": {"kind": "api_key", "api_key": "sk"}},
            headers=gina,
        )
    ).json()
    assert hers["trace_visible"] is True
    timeline = await api_client.get(f"/v1/runs/{hers['id']}/timeline", headers=gina)
    assert timeline.status_code == 200
    assert (await api_client.get(f"/v1/runs/{run['id']}")).json()["trace_visible"] is True


@patch("app.api.service.Client")
async def test_runs_list_shows_only_swarms_you_reach(cls, api_client, as_user):
    _temporal(cls)
    hidden = (await api_client.post("/v1/swarms", json=_swarm(name="hidden"))).json()
    await api_client.post(
        f"/v1/swarms/{hidden['id']}/runs",
        json={"task": "t", "credential": {"kind": "api_key", "api_key": "sk"}},
    )
    hank = as_user("hank")
    assert (await api_client.get("/v1/runs", headers=hank)).json() == []
    assert len((await api_client.get("/v1/runs")).json()) == 1


async def test_team_rules(api_client, as_user):
    team = (await api_client.post("/v1/teams", json={"name": "Ops"})).json()
    assert (await api_client.post("/v1/teams", json={"name": "Ops"})).status_code == 409

    ivan = as_user("ivan")
    assert (
        await api_client.post("/v1/teams", json={"name": "Mine"}, headers=ivan)
    ).status_code == 403
    assert (
        await api_client.patch(f"/v1/teams/{team['id']}", json={"name": "X"}, headers=ivan)
    ).status_code == 403

    await api_client.post(
        f"/v1/teams/{team['id']}/members", json={"user_id": "ivan", "maintainer": True}
    )
    renamed = await api_client.patch(
        f"/v1/teams/{team['id']}", json={"description": "on call"}, headers=ivan
    )
    assert renamed.status_code == 200, renamed.text
    added = await api_client.post(
        f"/v1/teams/{team['id']}/members", json={"user_id": "jo"}, headers=ivan
    )
    assert added.status_code == 201

    jo = as_user("jo")
    # Jo isn't a maintainer, but may leave.
    assert (
        await api_client.delete(f"/v1/teams/{team['id']}/members/ivan", headers=jo)
    ).status_code == 403
    assert (
        await api_client.delete(f"/v1/teams/{team['id']}/members/jo", headers=jo)
    ).status_code == 204
    assert (
        await api_client.patch(
            f"/v1/teams/{team['id']}/members/jo", json={"maintainer": True}
        )
    ).status_code == 404

    full = (await api_client.get(f"/v1/teams/{team['id']}")).json()
    assert [m["user_id"] for m in full["members"]] == ["ivan"]
    # Only an admin deletes a team.
    assert (await api_client.delete(f"/v1/teams/{team['id']}", headers=ivan)).status_code == 403
    assert (await api_client.delete(f"/v1/teams/{team['id']}")).status_code == 204


async def test_deleting_a_team_leaves_its_swarms_unowned(api_client):
    team = (await api_client.post("/v1/teams", json={"name": "Gone"})).json()
    swarm = (await api_client.post("/v1/swarms", json=_swarm(owner_team_id=team["id"]))).json()
    assert (await api_client.delete(f"/v1/teams/{team['id']}")).status_code == 204
    after = (await api_client.get(f"/v1/swarms/{swarm['id']}")).json()
    assert after["owner_team_id"] is None


async def test_non_admin_picks_only_a_team_they_are_in(api_client, as_user):
    team = (await api_client.post("/v1/teams", json={"name": "Closed"})).json()
    kim = as_user("kim")
    resp = await api_client.post(
        "/v1/swarms", json=_swarm(owner_team_id=team["id"]), headers=kim
    )
    assert resp.status_code in (400, 403)


async def test_removing_a_member_forgets_them(api_client, sqlite_session_factory):
    team = (await api_client.post("/v1/teams", json={"name": "Leavers"})).json()
    await api_client.post(f"/v1/teams/{team['id']}/members", json={"user_id": "leo"})
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    await api_client.post(
        f"/v1/swarms/{swarm['id']}/access/grants",
        json={"principal_type": "user", "principal_id": "leo", "level": "run"},
    )
    await api_client.patch(f"/v1/swarms/{swarm['id']}/access", json={"sponsor_id": "leo"})

    from app.api import teams as team_store

    async with sqlite_session_factory() as session:
        forgot = await team_store.forget_person(session, swarm["org_id"], "leo")
        await session.commit()
    assert forgot
    async with sqlite_session_factory() as session:
        assert (await session.scalars(select(TeamMember))).all() == []
        assert (await session.scalars(select(ResourceGrant))).all() == []
    after = (await api_client.get(f"/v1/swarms/{swarm['id']}")).json()
    assert after["sponsor_id"] is None


async def test_effective_access_and_my_access(api_client, as_user):
    swarm = (await api_client.post("/v1/swarms", json=_swarm())).json()
    await api_client.post(
        f"/v1/swarms/{swarm['id']}/access/grants",
        json={"principal_type": "user", "principal_id": "mia", "level": "run"},
    )
    effective = await api_client.get(f"/v1/swarms/{swarm['id']}/access/effective")
    assert effective.status_code == 200, effective.text
    people = {p["user_id"]: p for p in effective.json()["people"]}
    assert people["mia"]["level"] == "run"

    mia = as_user("mia")
    mine = (await api_client.get("/v1/access/me", headers=mia)).json()
    assert [s["swarm_id"] for s in mine["swarms"]] == [swarm["id"]]
    assert (await api_client.get("/v1/access/users/mia", headers=mia)).status_code == 403
    assert (await api_client.get("/v1/access/users/mia")).status_code == 200
    directory = (await api_client.get("/v1/access/swarms")).json()
    assert swarm["id"] in {d["swarm_id"] for d in directory}
