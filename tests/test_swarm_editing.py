"""Editing an existing swarm: `PUT /v1/swarms/{id}` (replace) and
`PATCH /v1/swarms/{id}` (only the fields sent), versions and If-Match,
the tool policy, the audit log, and the next run using the change.
"""

from unittest.mock import AsyncMock, MagicMock, patch

AGENT = {"name": "writer", "model": "m", "system_prompt": "write"}


def _swarm(name="s", agents=None, **extra) -> dict:
    return {"name": name, "agents": agents or [AGENT], **extra}


async def _create(api_client, **kwargs) -> dict:
    resp = await api_client.post("/v1/swarms", json=_swarm(**kwargs))
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_new_swarm_starts_at_version_1_with_an_etag(api_client):
    swarm = await _create(api_client)
    assert swarm["version"] == 1
    resp = await api_client.get(f"/v1/swarms/{swarm['id']}")
    assert resp.headers["ETag"] == '"1"'


async def test_put_replaces_every_field_and_bumps_the_version(api_client):
    swarm = await _create(api_client, description="old", max_steps=10)
    new_agents = [
        {"name": "planner", "model": "m2", "system_prompt": "plan", "tool_names": ["calc"]},
        {"name": "writer", "model": "m", "system_prompt": "write better"},
    ]

    resp = await api_client.put(
        f"/v1/swarms/{swarm['id']}", json={"name": "renamed", "agents": new_agents}
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["name"] == "renamed"
    assert body["description"] is None  # PUT replaces: not sent means cleared
    assert body["max_steps"] == 50
    assert [a["name"] for a in body["agents"]] == ["planner", "writer"]
    assert body["agents"][0]["tool_names"] == ["calc"]
    assert body["version"] == 2
    assert resp.headers["ETag"] == '"2"'
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}")).json() == body


async def test_patch_changes_only_what_is_sent(api_client):
    swarm = await _create(api_client, description="keep me", max_steps=7)

    resp = await api_client.patch(f"/v1/swarms/{swarm['id']}", json={"max_steps": 9})

    body = resp.json()
    assert resp.status_code == 200
    assert body["max_steps"] == 9
    assert body["description"] == "keep me"
    assert body["agents"] == swarm["agents"]
    assert body["version"] == 2


async def test_an_edit_that_changes_nothing_keeps_the_version(api_client):
    swarm = await _create(api_client)
    resp = await api_client.patch(f"/v1/swarms/{swarm['id']}", json={"name": "s"})
    assert resp.status_code == 200
    assert resp.json()["version"] == 1
    events = (await api_client.get("/v1/audit/events?action=swarm.update")).json()
    assert events == []


async def test_if_match_with_an_old_version_is_412(api_client):
    swarm = await _create(api_client)
    url = f"/v1/swarms/{swarm['id']}"
    assert (
        await api_client.patch(url, json={"max_steps": 2}, headers={"If-Match": '"1"'})
    ).status_code == 200

    resp = await api_client.patch(url, json={"max_steps": 3}, headers={"If-Match": '"1"'})

    assert resp.status_code == 412
    assert "version 2" in resp.json()["detail"]
    assert (await api_client.get(url)).json()["max_steps"] == 2
    assert (
        await api_client.patch(url, json={"max_steps": 3}, headers={"If-Match": "2"})
    ).status_code == 200


async def test_bad_if_match_is_400(api_client):
    swarm = await _create(api_client)
    resp = await api_client.patch(
        f"/v1/swarms/{swarm['id']}", json={"max_steps": 3}, headers={"If-Match": "abc"}
    )
    assert resp.status_code == 400


async def test_renaming_to_a_taken_name_is_409(api_client):
    await _create(api_client, name="taken")
    swarm = await _create(api_client, name="mine")
    resp = await api_client.patch(f"/v1/swarms/{swarm['id']}", json={"name": "taken"})
    assert resp.status_code == 409
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}")).json()["name"] == "mine"


async def test_creating_a_taken_name_is_409(api_client):
    await _create(api_client, name="taken")
    resp = await api_client.post("/v1/swarms", json=_swarm(name="taken"))
    assert resp.status_code == 409


async def test_invalid_edits_are_422(api_client):
    swarm = await _create(api_client)
    url = f"/v1/swarms/{swarm['id']}"
    assert (await api_client.patch(url, json={})).status_code == 422
    assert (await api_client.patch(url, json={"name": None})).status_code == 422
    assert (await api_client.patch(url, json={"agents": []})).status_code == 422
    assert (await api_client.patch(url, json={"agents": [AGENT, AGENT]})).status_code == 422
    assert (await api_client.patch(url, json={"max_steps": 0})).status_code == 422


async def test_viewer_cannot_edit(api_client, make_token):
    swarm = await _create(api_client)
    viewer = {"Authorization": f"Bearer {make_token(roles=('viewer',))}"}
    resp = await api_client.patch(
        f"/v1/swarms/{swarm['id']}", json={"max_steps": 3}, headers=viewer
    )
    assert resp.status_code == 403


async def test_editor_can_edit(api_client, make_token):
    swarm = await _create(api_client)
    editor = {"Authorization": f"Bearer {make_token(roles=('editor',))}"}
    resp = await api_client.patch(
        f"/v1/swarms/{swarm['id']}", json={"max_steps": 3}, headers=editor
    )
    assert resp.status_code == 200


async def test_another_org_cannot_edit_or_see_it(api_client, make_token):
    swarm = await _create(api_client)
    other = {"Authorization": f"Bearer {make_token(org_id='org-other')}"}
    resp = await api_client.put(f"/v1/swarms/{swarm['id']}", json=_swarm(), headers=other)
    assert resp.status_code == 404
    resp = await api_client.patch(f"/v1/swarms/{swarm['id']}", json={"max_steps": 1}, headers=other)
    assert resp.status_code == 404
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}")).json()["max_steps"] == 50


async def test_edit_adding_a_refused_tool_is_403_and_audited(api_client):
    swarm = await _create(api_client)
    await api_client.put("/v1/security/tool-policy", json={"denied_tools": ["shell_*"]})

    resp = await api_client.patch(
        f"/v1/swarms/{swarm['id']}",
        json={"agents": [{**AGENT, "tool_names": ["shell_exec"]}]},
    )

    assert resp.status_code == 403
    assert "shell_exec" in resp.json()["detail"]
    events = (await api_client.get("/v1/audit/events?action=swarm.update")).json()
    assert events[0]["outcome"] == "denied"
    assert (await api_client.get(f"/v1/swarms/{swarm['id']}")).json()["version"] == 1


async def test_a_successful_edit_is_audited_with_what_changed(api_client):
    swarm = await _create(api_client)
    await api_client.put(
        f"/v1/swarms/{swarm['id']}",
        json=_swarm(agents=[{"name": "reviewer", "model": "m", "system_prompt": "secret prompt"}]),
    )

    events = (await api_client.get("/v1/audit/events?action=swarm.update")).json()
    assert len(events) == 1
    event = events[0]
    assert event["outcome"] == "success"
    assert event["resource_id"] == swarm["id"]
    details = event["details"]
    assert details["changed"] == ["agents"]
    assert details["version"] == {"from": 1, "to": 2}
    assert details["agents_added"] == ["reviewer"]
    assert details["agents_removed"] == ["writer"]
    assert "secret prompt" not in str(details)


@patch("app.api.service.Client")
async def test_the_next_run_uses_the_edit_and_records_the_version(mock_client_cls, api_client):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)
    swarm = await _create(api_client)
    run_body = {"task": "t", "credential": {"kind": "api_key", "api_key": "k"}}

    first = await api_client.post(f"/v1/swarms/{swarm['id']}/runs", json=run_body)
    await api_client.patch(
        f"/v1/swarms/{swarm['id']}",
        json={"agents": [{**AGENT, "system_prompt": "write in Hebrew"}], "max_steps": 4},
    )
    second = await api_client.post(f"/v1/swarms/{swarm['id']}/runs", json=run_body)

    assert first.json()["swarm_version"] == 1
    assert second.json()["swarm_version"] == 2
    first_input = mock_client.start_workflow.call_args_list[0].args[1]
    second_input = mock_client.start_workflow.call_args_list[1].args[1]
    assert first_input.agents[0].system_prompt == "write"
    assert second_input.agents[0].system_prompt == "write in Hebrew"
    assert second_input.max_steps == 4
