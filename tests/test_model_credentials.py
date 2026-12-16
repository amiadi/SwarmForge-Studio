"""Saved model credentials (`/v1/model-credentials`), runs that use them,
and how the worker reads them back (app/api/model_credentials.py,
app/durable/stored_credentials.py).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from sqlalchemy import select
from temporalio.exceptions import ApplicationError

from app.api import db, model_credentials
from app.api.models import ModelCredential, Run
from app.durable.activities import RunAgentStepInput
from app.durable.stored_credentials import load_stored_credential
from app.providers import ApiKeyCredential, LocalCredential
from app.security.models import AuditEvent

SECRET = "sk-test-0123456789abcdef"
VLLM = {"name": "lab vLLM", "kind": "local", "provider": "vllm", "api_base": "http://vllm:8010/v1"}


def _anthropic(**overrides):
    payload = {"name": "anthropic", "kind": "api_key", "provider": "anthropic", "api_key": SECRET}
    payload.update(overrides)
    return payload


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _swarm(api_client) -> str:
    resp = await api_client.post(
        "/v1/swarms",
        json={"name": "s", "agents": [{"name": "a", "model": "m", "system_prompt": "p"}]},
    )
    return resp.json()["id"]


async def _all_text_in_db(factory) -> str:
    """Every stored value of the tables a key could leak into, as text."""
    async with factory() as session:
        rows = [
            *(await session.scalars(select(ModelCredential))).all(),
            *(await session.scalars(select(AuditEvent))).all(),
            *(await session.scalars(select(Run))).all(),
        ]
    return " ".join(str(vars(row)) for row in rows)


# --- saving and reading ---------------------------------------------------------


async def test_save_api_key_returns_no_key_and_stores_it_encrypted(
    api_client, sqlite_session_factory
):
    resp = await api_client.post("/v1/model-credentials", json=_anthropic())
    assert resp.status_code == 201
    body = resp.json()
    assert body["has_api_key"] is True
    assert body["secret_hint"] == "…cdef"
    assert body["is_default"] is True  # the first one saved becomes the default
    assert SECRET not in resp.text

    listed = await api_client.get("/v1/model-credentials")
    assert [c["name"] for c in listed.json()] == ["anthropic"]
    assert SECRET not in listed.text

    async with sqlite_session_factory() as session:
        saved = await session.get(ModelCredential, body["id"])
        assert saved.encrypted_secret and SECRET not in saved.encrypted_secret
        assert model_credentials.decrypt_api_key(saved) == SECRET
    assert SECRET not in await _all_text_in_db(sqlite_session_factory)


async def test_save_vllm_server_with_and_without_key(api_client):
    no_key = await api_client.post("/v1/model-credentials", json=VLLM)
    assert no_key.status_code == 201
    assert no_key.json()["has_api_key"] is False
    assert no_key.json()["api_base"] == "http://vllm:8010/v1"

    with_key = await api_client.post(
        "/v1/model-credentials",
        json={
            **VLLM,
            "name": "vllm with key",
            "api_base": "http://10.0.0.5:8010/v1/",
            "api_key": SECRET,
        },
    )
    assert with_key.status_code == 201
    assert with_key.json()["has_api_key"] is True
    assert with_key.json()["api_base"] == "http://10.0.0.5:8010/v1"  # trailing slash dropped
    assert with_key.json()["is_default"] is False


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "x", "kind": "api_key"},  # no key
        {"name": "x", "kind": "local"},  # no address
        {"name": "x", "kind": "local", "api_base": "vllm:8010"},  # not a URL
        {"name": "x", "kind": "local", "api_base": "file:///etc/passwd"},
        {"name": "", "kind": "api_key", "api_key": "k"},
        {"name": "x", "kind": "subscription", "api_key": "k"},
    ],
)
async def test_save_rejects_incomplete_credentials(api_client, payload):
    resp = await api_client.post("/v1/model-credentials", json=payload)
    assert resp.status_code == 422


async def test_names_are_unique_per_org(api_client, make_token):
    assert (await api_client.post("/v1/model-credentials", json=_anthropic())).status_code == 201
    again = await api_client.post("/v1/model-credentials", json=_anthropic())
    assert again.status_code == 409
    other_org = await api_client.post(
        "/v1/model-credentials", json=_anthropic(), headers=_auth(make_token(org_id="org-other"))
    )
    assert other_org.status_code == 201


async def test_another_org_cant_see_use_or_delete_a_credential(api_client, make_token):
    created = (await api_client.post("/v1/model-credentials", json=_anthropic())).json()
    other = _auth(make_token(org_id="org-other"))

    assert (await api_client.get("/v1/model-credentials", headers=other)).json() == []
    for method, path in [
        ("GET", f"/v1/model-credentials/{created['id']}"),
        ("PATCH", f"/v1/model-credentials/{created['id']}"),
        ("DELETE", f"/v1/model-credentials/{created['id']}"),
        ("POST", f"/v1/model-credentials/{created['id']}/check"),
    ]:
        resp = await api_client.request(method, path, headers=other, json={})
        assert resp.status_code == 404, (method, path)


async def test_only_admins_change_credentials_but_members_can_list(api_client, make_token):
    await api_client.post("/v1/model-credentials", json=_anthropic())
    for role in ("viewer", "editor"):
        headers = _auth(make_token(roles=(role,)))
        assert (await api_client.get("/v1/model-credentials", headers=headers)).status_code == 200
        resp = await api_client.post(
            "/v1/model-credentials", json=_anthropic(name=f"by-{role}"), headers=headers
        )
        assert resp.status_code == 403


async def test_user_without_an_org_manages_their_own_personal_credentials(api_client, make_token):
    personal = _auth(make_token(org_id=None, roles=(), user_id="solo-user"))
    resp = await api_client.post("/v1/model-credentials", json=VLLM, headers=personal)
    assert resp.status_code == 201
    assert resp.json()["org_id"] == "personal:solo-user"

    # Not visible to an org, nor to another personal user.
    assert (await api_client.get("/v1/model-credentials")).json() == []
    stranger = _auth(make_token(org_id=None, roles=(), user_id="someone-else"))
    assert (await api_client.get("/v1/model-credentials", headers=stranger)).json() == []


async def test_setting_a_new_default_clears_the_old_one(api_client):
    first = (await api_client.post("/v1/model-credentials", json=_anthropic())).json()
    second = (
        await api_client.post("/v1/model-credentials", json={**VLLM, "is_default": True})
    ).json()
    assert second["is_default"] is True
    assert (await api_client.get(f"/v1/model-credentials/{first['id']}")).json()[
        "is_default"
    ] is False

    back = await api_client.patch(f"/v1/model-credentials/{first['id']}", json={"is_default": True})
    assert back.json()["is_default"] is True
    defaults = [
        c for c in (await api_client.get("/v1/model-credentials")).json() if c["is_default"]
    ]
    assert [c["id"] for c in defaults] == [first["id"]]


async def test_rotating_and_clearing_a_key(api_client, sqlite_session_factory):
    created = (await api_client.post("/v1/model-credentials", json=_anthropic())).json()
    new_key = "sk-new-key-ffffffff9999"
    resp = await api_client.patch(
        f"/v1/model-credentials/{created['id']}", json={"api_key": new_key}
    )
    assert resp.status_code == 200
    assert resp.json()["secret_hint"] == "…9999"
    async with sqlite_session_factory() as session:
        saved = await session.get(ModelCredential, created["id"])
        assert model_credentials.decrypt_api_key(saved) == new_key

    # A vendor key can't be left keyless; a local server can.
    cleared = await api_client.patch(
        f"/v1/model-credentials/{created['id']}", json={"clear_api_key": True}
    )
    assert cleared.status_code == 422
    local = (
        await api_client.post("/v1/model-credentials", json={**VLLM, "api_key": SECRET})
    ).json()
    cleared = await api_client.patch(
        f"/v1/model-credentials/{local['id']}", json={"clear_api_key": True}
    )
    assert cleared.status_code == 200
    assert cleared.json()["has_api_key"] is False


async def test_delete_and_audit_trail_never_holds_the_key(api_client, sqlite_session_factory):
    created = (await api_client.post("/v1/model-credentials", json=_anthropic())).json()
    await api_client.patch(f"/v1/model-credentials/{created['id']}", json={"name": "renamed"})
    assert (await api_client.delete(f"/v1/model-credentials/{created['id']}")).status_code == 204
    assert (await api_client.get(f"/v1/model-credentials/{created['id']}")).status_code == 404

    async with sqlite_session_factory() as session:
        actions = [
            e.action
            for e in (await session.scalars(select(AuditEvent).order_by(AuditEvent.seq))).all()
        ]
    assert actions == [
        "model_credential.create",
        "model_credential.update",
        "model_credential.delete",
    ]
    assert SECRET not in await _all_text_in_db(sqlite_session_factory)


async def test_saving_without_a_secrets_key_is_a_clear_503(api_client, monkeypatch):
    from app.api import secrets
    from app.api.config import Settings

    monkeypatch.setattr(secrets, "get_settings", lambda: Settings())
    secrets.reload_keys()
    resp = await api_client.post("/v1/model-credentials", json=_anthropic())
    assert resp.status_code == 503
    assert "SWARMFORGE_SECRETS_KEYS" in resp.json()["detail"]


# --- checking a self-hosted server -----------------------------------------------


def _fake_server(monkeypatch, handler):
    real = httpx.AsyncClient

    def _client(**kwargs):
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(model_credentials.httpx, "AsyncClient", _client)


async def test_check_lists_the_servers_models_with_the_saved_key(api_client, monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"data": [{"id": "Qwen3.8-27B"}]})

    _fake_server(monkeypatch, handler)
    created = (
        await api_client.post("/v1/model-credentials", json={**VLLM, "api_key": SECRET})
    ).json()
    resp = await api_client.post(f"/v1/model-credentials/{created['id']}/check")
    assert resp.json() == {"ok": True, "models": ["Qwen3.8-27B"], "error": None}
    assert seen == {"url": "http://vllm:8010/v1/models", "auth": f"Bearer {SECRET}"}
    assert SECRET not in resp.text


async def test_check_reports_a_refusal_without_echoing_it(api_client, monkeypatch):
    _fake_server(monkeypatch, lambda request: httpx.Response(401, text=f"bad key {SECRET}"))
    created = (await api_client.post("/v1/model-credentials", json=VLLM)).json()
    resp = await api_client.post(f"/v1/model-credentials/{created['id']}/check")
    assert resp.json() == {"ok": False, "models": [], "error": "the server answered HTTP 401"}


async def test_check_is_only_for_self_hosted_servers(api_client):
    created = (await api_client.post("/v1/model-credentials", json=_anthropic())).json()
    resp = await api_client.post(f"/v1/model-credentials/{created['id']}/check")
    assert resp.status_code == 422


# --- runs ------------------------------------------------------------------------


@patch("app.api.service.Client")
async def test_run_without_a_credential_uses_the_default_and_sends_only_its_id(
    mock_client_cls, api_client, sqlite_session_factory
):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)
    saved = (await api_client.post("/v1/model-credentials", json=_anthropic())).json()
    swarm_id = await _swarm(api_client)

    resp = await api_client.post(f"/v1/swarms/{swarm_id}/runs", json={"task": "do it"})
    assert resp.status_code == 201
    assert resp.json()["credential_id"] == saved["id"]

    workflow_input = mock_client.start_workflow.call_args.args[1]
    assert workflow_input.credential_kind == "stored"
    assert workflow_input.credential_id == saved["id"]
    assert workflow_input.org_id == "org-test"
    assert workflow_input.api_key is None
    assert SECRET not in repr(workflow_input)

    after = (await api_client.get(f"/v1/model-credentials/{saved['id']}")).json()
    assert after["last_used_at"] is not None
    assert SECRET not in await _all_text_in_db(sqlite_session_factory)


@patch("app.api.service.Client")
async def test_run_can_name_a_saved_credential(mock_client_cls, api_client):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)
    await api_client.post("/v1/model-credentials", json=_anthropic())
    vllm = (await api_client.post("/v1/model-credentials", json=VLLM)).json()
    swarm_id = await _swarm(api_client)

    resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs",
        json={"task": "t", "credential": {"kind": "stored", "credential_id": vllm["id"]}},
    )
    assert resp.status_code == 201
    assert mock_client.start_workflow.call_args.args[1].credential_id == vllm["id"]


async def test_run_without_a_credential_or_a_default_is_a_400(api_client):
    swarm_id = await _swarm(api_client)
    resp = await api_client.post(f"/v1/swarms/{swarm_id}/runs", json={"task": "t"})
    assert resp.status_code == 400
    assert "default" in resp.json()["detail"]


async def test_run_cant_use_another_orgs_credential(api_client, make_token):
    theirs = (
        await api_client.post(
            "/v1/model-credentials",
            json=_anthropic(),
            headers=_auth(make_token(org_id="org-other")),
        )
    ).json()
    swarm_id = await _swarm(api_client)
    resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs",
        json={"task": "t", "credential": {"kind": "stored", "credential_id": theirs["id"]}},
    )
    assert resp.status_code == 404


async def test_stored_credential_needs_an_id(api_client):
    swarm_id = await _swarm(api_client)
    resp = await api_client.post(
        f"/v1/swarms/{swarm_id}/runs", json={"task": "t", "credential": {"kind": "stored"}}
    )
    assert resp.status_code == 422


# --- the worker side ---------------------------------------------------------------


async def _save(factory, org_id: str, **payload) -> ModelCredential:
    from app.api.schemas import ModelCredentialCreate

    async with factory() as session:
        return await model_credentials.create(
            session, org_id, ModelCredentialCreate(**payload), created_by="u"
        )


async def test_worker_reads_and_decrypts_the_saved_key(sqlite_session_factory):
    saved = await _save(sqlite_session_factory, "org-a", **_anthropic())
    credential = await load_stored_credential("org-a", saved.id)
    assert credential == ApiKeyCredential(api_key=SECRET)

    step = RunAgentStepInput(
        agent_name="a",
        model="m",
        system_prompt="s",
        context="c",
        credential_kind="stored",
        credential_id=saved.id,
        org_id="org-a",
    )
    assert await step.resolve_credential() == ApiKeyCredential(api_key=SECRET)
    with pytest.raises(ValueError):
        step.to_credential()


async def test_worker_builds_a_local_credential_for_vllm(sqlite_session_factory):
    saved = await _save(sqlite_session_factory, "org-a", **VLLM)
    assert await load_stored_credential("org-a", saved.id) == LocalCredential(
        api_base="http://vllm:8010/v1", api_key=None
    )


async def test_worker_refuses_another_orgs_or_a_deleted_credential(sqlite_session_factory):
    saved = await _save(sqlite_session_factory, "org-a", **_anthropic())
    for org_id, credential_id in [("org-b", saved.id), ("org-a", "deleted-id"), (None, saved.id)]:
        with pytest.raises(ApplicationError) as info:
            await load_stored_credential(org_id, credential_id)
        assert info.value.non_retryable


async def test_secrets_cli_covers_saved_model_credentials(sqlite_session_factory):
    from app.security import secrets_cli

    await _save(sqlite_session_factory, "org-a", **_anthropic())
    reports = await secrets_cli.scan(db.get_session_factory())
    report = next(r for r in reports if r.table == "model_credentials")
    assert (report.current, report.old_key, report.unreadable) == (1, 0, 0)


async def test_check_adds_v1_to_an_address_saved_without_it(api_client, monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"data": [{"id": "llama3.2:latest"}]})

    _fake_server(monkeypatch, handler)
    body = {**VLLM, "name": "ollama", "api_base": "http://ollama:11434"}
    created = (await api_client.post("/v1/model-credentials", json=body)).json()
    resp = await api_client.post(f"/v1/model-credentials/{created['id']}/check")
    assert resp.json()["models"] == ["llama3.2:latest"]
    assert seen == ["http://ollama:11434/v1/models"]


async def test_check_falls_back_to_ollamas_own_list(api_client, monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}, {"x": 1}]})
        return httpx.Response(404, text="404 page not found")

    _fake_server(monkeypatch, handler)
    body = {**VLLM, "name": "old ollama", "api_base": "http://ollama:11434/v1"}
    created = (await api_client.post("/v1/model-credentials", json=body)).json()
    resp = await api_client.post(f"/v1/model-credentials/{created['id']}/check")
    assert resp.json() == {"ok": True, "models": ["qwen3:8b"], "error": None}
    assert seen == ["/v1/models", "/api/tags"]


async def test_editors_list_a_servers_models_but_cannot_check_it(
    api_client, make_token, monkeypatch
):
    _fake_server(monkeypatch, lambda r: httpx.Response(200, json={"data": [{"id": "m"}]}))
    created = (await api_client.post("/v1/model-credentials", json=VLLM)).json()
    editor = _auth(make_token(roles=("editor",)))
    listed = await api_client.get(f"/v1/model-credentials/{created['id']}/models", headers=editor)
    assert listed.json() == {"ok": True, "models": ["m"], "error": None}
    checked = await api_client.post(f"/v1/model-credentials/{created['id']}/check", headers=editor)
    assert checked.status_code == 403
    viewer = _auth(make_token(roles=("viewer",)))
    resp = await api_client.get(f"/v1/model-credentials/{created['id']}/models", headers=viewer)
    assert resp.status_code == 403
