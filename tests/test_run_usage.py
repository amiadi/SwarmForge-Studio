"""Tokens and estimated cost of each model call (app/providers/costs.py,
`run_usage`), and a run's totals on GET /v1/runs/{id}."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select
from temporalio.client import WorkflowExecutionStatus
from temporalio.testing import ActivityEnvironment

from app.api.models import RunEvent, RunUsage
from app.durable import run_events
from app.durable.activities import RunAgentStepInput, run_agent_step
from app.providers import (
    ApiKeyCredential,
    LLMResponse,
    LocalCredential,
    SubscriptionCredential,
)
from app.providers.costs import estimate_cost_usd


def test_a_local_server_costs_nothing_and_a_subscription_has_no_per_call_price():
    assert estimate_cost_usd("ollama/llama3.2", LocalCredential(api_base="http://x"), 10, 5) == 0.0
    sub = SubscriptionCredential(provider="openai", access_token="t")
    assert estimate_cost_usd("openai/gpt-5", sub, 10, 5) is None


def test_a_key_of_their_own_is_priced_from_litellm(monkeypatch):
    import litellm

    calls = []

    def fake_cost_per_token(model, prompt_tokens, completion_tokens):
        calls.append((model, prompt_tokens, completion_tokens))
        return 0.001, 0.002

    monkeypatch.setattr(litellm, "cost_per_token", fake_cost_per_token)
    assert estimate_cost_usd("openai/gpt-5", ApiKeyCredential(api_key="k"), 100, 20) == 0.003
    assert calls == [("openai/gpt-5", 100, 20)]


def test_no_price_and_no_counts_mean_unknown_not_zero(monkeypatch):
    import litellm

    def unknown(**kwargs):
        raise Exception("This model isn't mapped yet")

    monkeypatch.setattr(litellm, "cost_per_token", unknown)
    key = ApiKeyCredential(api_key="k")
    assert estimate_cost_usd("acme/mystery", key, 100, 20) is None
    assert estimate_cost_usd("openai/gpt-5", key, None, None) is None


def _step_input() -> RunAgentStepInput:
    return RunAgentStepInput(
        agent_name="writer",
        model="ollama/llama3.2",
        system_prompt="s",
        context="Task: t",
        credential_kind="local",
        api_base="http://ollama:11434",
        org_id="org-a",
        run_id="run-1",
        step=2,
    )


@patch("app.durable.activities.get_provider")
async def test_each_model_call_writes_its_usage(mock_get_provider, sqlite_session_factory):
    provider = MagicMock()
    provider.complete.return_value = LLMResponse(
        content="done",
        model="ollama/llama3.2",
        raw={"usage": {"prompt_tokens": 120, "completion_tokens": 30}},
    )
    mock_get_provider.return_value = provider

    await ActivityEnvironment().run(run_agent_step, _step_input())

    async with sqlite_session_factory() as session:
        rows = (await session.scalars(select(RunUsage))).all()
        events = (await session.scalars(select(RunEvent))).all()
    assert [
        (r.run_id, r.org_id, r.agent, r.step, r.model, r.input_tokens, r.output_tokens, r.cost_usd)
        for r in rows
    ] == [("run-1", "org-a", "writer", 2, "ollama/llama3.2", 120, 30, 0.0)]
    response = next(e for e in events if e.type == "model_response")
    data = run_events.decode_payload(response.encrypted_payload)
    assert data["usage"] == {"input": 120, "output": 30, "cost_usd": 0.0}
    assert data["model"] == "ollama/llama3.2"


async def _start_run(api_client, mock_client_cls) -> tuple[str, AsyncMock]:
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)
    swarm = await api_client.post(
        "/v1/swarms",
        json={"name": "s", "agents": [{"name": "a", "model": "m", "system_prompt": "s"}]},
    )
    run = await api_client.post(
        f"/v1/swarms/{swarm.json()['id']}/runs",
        json={"task": "t", "credential": {"kind": "api_key", "api_key": "k"}},
    )
    return run.json()["id"], mock_client


async def _add_usage(factory, run_id, org_id, tokens_in, tokens_out, cost):
    async with factory() as session:
        session.add(
            RunUsage(
                run_id=run_id,
                org_id=org_id,
                agent="a",
                step=1,
                attempt=1,
                model="m",
                input_tokens=tokens_in,
                output_tokens=tokens_out,
                cost_usd=cost,
                created_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()


@patch("app.api.service.Client")
async def test_get_run_adds_up_its_model_calls(mock_client_cls, api_client, sqlite_session_factory):
    run_id, mock_client = await _start_run(api_client, mock_client_cls)
    handle = AsyncMock()
    handle.describe = AsyncMock(return_value=MagicMock(status=WorkflowExecutionStatus.RUNNING))
    mock_client.get_workflow_handle = MagicMock(return_value=handle)

    resp = await api_client.get(f"/v1/runs/{run_id}")
    assert resp.json()["usage"] == {
        "model_calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cost_usd": 0.0,
        "priced_calls": 0,
    }

    await _add_usage(sqlite_session_factory, run_id, "org-test", 100, 20, 0.003)
    await _add_usage(sqlite_session_factory, run_id, "org-test", 50, None, None)
    # Another org's row with the same run id is never counted.
    await _add_usage(sqlite_session_factory, run_id, "org-x", 9999, 9999, 9.0)

    usage = (await api_client.get(f"/v1/runs/{run_id}")).json()["usage"]
    assert usage == {
        "model_calls": 2,
        "input_tokens": 150,
        "output_tokens": 20,
        "cost_usd": 0.003,
        "priced_calls": 1,
    }
