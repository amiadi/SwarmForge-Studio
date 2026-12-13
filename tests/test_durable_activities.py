from unittest.mock import MagicMock, patch

import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from app.agents import register_router
from app.durable.activities import (
    ResolveRouteInput,
    RunAgentStepInput,
    resolve_route,
    run_agent_step,
)
from app.providers import (
    ApiKeyCredential,
    LLMResponse,
    LocalCredential,
    SubscriptionCredential,
    ToolCall,
)
from app.tools import ToolSpec, register_tool


def test_run_agent_step_input_to_credential_api_key():
    input = RunAgentStepInput(
        agent_name="a",
        model="m",
        system_prompt="s",
        context="c",
        credential_kind="api_key",
        api_key="k",
    )
    assert input.to_credential() == ApiKeyCredential(api_key="k")


def test_run_agent_step_input_to_credential_local():
    input = RunAgentStepInput(
        agent_name="a",
        model="m",
        system_prompt="s",
        context="c",
        credential_kind="local",
        api_base="http://localhost:11434",
    )
    assert input.to_credential() == LocalCredential(api_base="http://localhost:11434")


def test_run_agent_step_input_to_credential_local_with_api_key():
    input = RunAgentStepInput(
        agent_name="a",
        model="m",
        system_prompt="s",
        context="c",
        credential_kind="local",
        api_base="http://localhost:8000",
        api_key="sk-local",
    )
    assert input.to_credential() == LocalCredential(
        api_base="http://localhost:8000", api_key="sk-local"
    )


def test_run_agent_step_input_to_credential_local_missing_api_base_raises():
    input = RunAgentStepInput(
        agent_name="a", model="m", system_prompt="s", context="c", credential_kind="local"
    )
    with pytest.raises(ValueError):
        input.to_credential()


def test_run_agent_step_input_to_credential_subscription():
    input = RunAgentStepInput(
        agent_name="a",
        model="m",
        system_prompt="s",
        context="c",
        credential_kind="subscription",
        subscription_provider="openai",
        access_token="t",
    )
    assert input.to_credential() == SubscriptionCredential(provider="openai", access_token="t")


def test_run_agent_step_input_to_credential_missing_api_key_raises():
    input = RunAgentStepInput(
        agent_name="a", model="m", system_prompt="s", context="c", credential_kind="api_key"
    )
    with pytest.raises(ValueError):
        input.to_credential()


def test_run_agent_step_input_to_credential_unknown_kind_raises():
    input = RunAgentStepInput(
        agent_name="a", model="m", system_prompt="s", context="c", credential_kind="nonsense"
    )
    with pytest.raises(ValueError):
        input.to_credential()


@patch("app.durable.activities.get_provider")
async def test_run_agent_step_activity_calls_provider(mock_get_provider):
    provider = MagicMock()
    provider.complete.return_value = LLMResponse(content="the output", model="m", raw={})
    mock_get_provider.return_value = provider

    env = ActivityEnvironment()
    result = await env.run(
        run_agent_step,
        RunAgentStepInput(
            agent_name="a",
            model="m",
            system_prompt="be helpful",
            context="do the thing",
            credential_kind="api_key",
            api_key="k",
        ),
    )

    assert result == "the output"
    _, call_kwargs = provider.complete.call_args
    assert call_kwargs["model"] == "m"
    assert call_kwargs["messages"][0].content == "be helpful"
    assert call_kwargs["messages"][1].content == "do the thing"


@patch("app.durable.activities.get_provider")
async def test_run_agent_step_resolves_tool_names_from_registry(mock_get_provider):
    register_tool(
        ToolSpec(
            name="durable_test_tool",
            description="d",
            parameters={"type": "object", "properties": {}},
            handler=lambda args: "tool ran durably",
        )
    )
    provider = MagicMock()
    provider.complete.side_effect = [
        LLMResponse(
            content="",
            model="m",
            raw={},
            tool_calls=(ToolCall(id="call_1", name="durable_test_tool", arguments={}),),
        ),
        LLMResponse(content="final", model="m", raw={}),
    ]
    mock_get_provider.return_value = provider

    env = ActivityEnvironment()
    result = await env.run(
        run_agent_step,
        RunAgentStepInput(
            agent_name="a",
            model="m",
            system_prompt="s",
            context="c",
            credential_kind="api_key",
            api_key="k",
            tool_names=["durable_test_tool"],
        ),
    )

    assert result == "final"
    assert provider.complete.call_count == 2
    second_messages = provider.complete.call_args_list[1].kwargs["messages"]
    tool_message = next(m for m in second_messages if m.role == "tool")
    assert tool_message.content == "tool ran durably"


@patch("app.durable.activities.get_provider")
async def test_run_agent_step_unregistered_tool_name_raises(mock_get_provider):
    mock_get_provider.return_value = MagicMock()

    env = ActivityEnvironment()
    with pytest.raises(ApplicationError) as exc_info:
        await env.run(
            run_agent_step,
            RunAgentStepInput(
                agent_name="a",
                model="m",
                system_prompt="s",
                context="c",
                credential_kind="api_key",
                api_key="k",
                tool_names=["no-such-tool"],
            ),
        )
    # An unregistered tool fails the same way on every attempt, so it's
    # raised as non-retryable instead of spending Temporal's retry budget.
    assert exc_info.value.non_retryable is True
    assert isinstance(exc_info.value.__cause__, KeyError)


async def test_resolve_route_calls_registered_router_with_swarm_state_shape():
    seen_state = {}

    def router(state):
        seen_state.update(state)
        return "next-agent" if state["step_count"] < 2 else None

    register_router("durable_test_router", router)

    env = ActivityEnvironment()
    result = await env.run(
        resolve_route,
        ResolveRouteInput(
            router_name="durable_test_router",
            task="ship it",
            steps=[{"agent": "a", "output": "out"}],
            step_count=1,
        ),
    )

    assert result == "next-agent"
    assert seen_state["task"] == "ship it"
    assert seen_state["steps"] == [{"agent": "a", "output": "out"}]
    assert seen_state["step_count"] == 1


async def test_resolve_route_unregistered_router_name_raises():
    env = ActivityEnvironment()
    with pytest.raises(ApplicationError) as exc_info:
        await env.run(
            resolve_route,
            ResolveRouteInput(router_name="no-such-router", task="t", steps=[], step_count=1),
        )
    assert exc_info.value.non_retryable is True
    assert isinstance(exc_info.value.__cause__, KeyError)


@patch("app.durable.activities.get_provider")
async def test_run_agent_step_lets_transient_errors_retry(mock_get_provider):
    class RateLimited(Exception):
        status_code = 429

    provider = MagicMock()
    provider.complete.side_effect = RateLimited("slow down")
    mock_get_provider.return_value = provider

    env = ActivityEnvironment()
    with pytest.raises(RateLimited):
        await env.run(
            run_agent_step,
            RunAgentStepInput(
                agent_name="a",
                model="m",
                system_prompt="s",
                context="c",
                credential_kind="api_key",
                api_key="k",
            ),
        )


@patch("app.durable.activities.get_provider")
async def test_run_agent_step_marks_auth_failure_non_retryable(mock_get_provider):
    class Unauthorized(Exception):
        status_code = 401

    provider = MagicMock()
    provider.complete.side_effect = Unauthorized("invalid api key")
    mock_get_provider.return_value = provider

    env = ActivityEnvironment()
    with pytest.raises(ApplicationError) as exc_info:
        await env.run(
            run_agent_step,
            RunAgentStepInput(
                agent_name="a",
                model="m",
                system_prompt="s",
                context="c",
                credential_kind="api_key",
                api_key="k",
            ),
        )
    assert exc_info.value.non_retryable is True
    assert "invalid api key" in str(exc_info.value)
