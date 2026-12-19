"""Whether a swarm can run, and what's missing (`GET /v1/swarms/{id}/readiness`,
app/api/readiness.py)."""

AGENT = {"name": "a", "model": "m", "system_prompt": "p", "tool_names": ["calc"]}
KEY = {"name": "lab", "kind": "local", "provider": "vllm", "api_base": "http://v:8010/v1"}


async def _swarm(client, **extra) -> str:
    resp = await client.post("/v1/swarms", json={"name": "s", "agents": [AGENT], **extra})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _ready(client, swarm_id, **kwargs):
    resp = await client.get(f"/v1/swarms/{swarm_id}/readiness", **kwargs)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _codes(body) -> list[str]:
    return [m["code"] for m in body["missing"]]


async def test_no_model_key_then_ready(api_client):
    swarm_id = await _swarm(api_client)
    body = await _ready(api_client, swarm_id)
    assert body["ready"] is False
    assert body["missing"] == [
        {"code": "no_model_key", "detail": None, "fix": "/keys", "can_fix": True}
    ]
    assert (await api_client.post("/v1/model-credentials", json=KEY)).status_code == 201
    body = await _ready(api_client, swarm_id)
    assert body == {"ready": True, "level": "own", "missing": []}


async def test_a_chosen_key_must_be_this_spaces(api_client):
    swarm_id = await _swarm(api_client)
    await api_client.post("/v1/model-credentials", json=KEY)
    body = await _ready(api_client, swarm_id, params={"credential_id": "not-a-key"})
    assert _codes(body) == ["key_not_found"]


async def test_keys_but_no_default(api_client, sqlite_session_factory):
    from sqlalchemy import update

    from app.api.models import ModelCredential

    swarm_id = await _swarm(api_client)
    key_id = (await api_client.post("/v1/model-credentials", json=KEY)).json()["id"]
    async with sqlite_session_factory() as session:
        await session.execute(update(ModelCredential).values(is_default=False))
        await session.commit()
    assert _codes(await _ready(api_client, swarm_id)) == ["no_default_key"]
    # Choosing the key in the form is enough.
    assert (await _ready(api_client, swarm_id, params={"credential_id": key_id}))["ready"]


async def test_a_tool_the_policy_refuses(api_client):
    swarm_id = await _swarm(api_client)
    await api_client.post("/v1/model-credentials", json=KEY)
    await api_client.put("/v1/security/tool-policy", json={"denied_tools": ["calc"]})
    body = await _ready(api_client, swarm_id)
    [item] = body["missing"]
    assert item["code"] == "tool_refused" and "calc" in item["detail"]
    assert item["fix"] == "/policy" and item["can_fix"] is True  # an admin


async def test_a_viewer_who_may_only_look(api_client, make_token):
    swarm_id = await _swarm(api_client, visibility="org", org_level="view")
    await api_client.post("/v1/model-credentials", json=KEY)
    viewer = {"Authorization": f"Bearer {make_token(roles=('viewer',), user_id='v-1')}"}
    body = await _ready(api_client, swarm_id, headers=viewer)
    assert body["level"] == "view"
    assert body["missing"] == [
        {"code": "no_access", "detail": "view", "fix": f"/swarms/{swarm_id}", "can_fix": False}
    ]


async def test_someone_without_access_gets_404(api_client, make_token):
    swarm_id = await _swarm(api_client)  # private
    other = {"Authorization": f"Bearer {make_token(roles=('editor',), user_id='e-1')}"}
    resp = await api_client.get(f"/v1/swarms/{swarm_id}/readiness", headers=other)
    assert resp.status_code == 404
