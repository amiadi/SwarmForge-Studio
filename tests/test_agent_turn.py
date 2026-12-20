from unittest.mock import MagicMock

import pytest

from app.agents.spec import AgentSpec
from app.agents.turn import run_agent_turn
from app.providers import ApiKeyCredential, LLMResponse, ToolCall
from app.tools import ToolSpec


def test_run_agent_turn_without_tools_returns_first_response():
    provider = MagicMock()
    provider.complete.return_value = LLMResponse(content="final answer", model="m", raw={})

    agent = AgentSpec(name="a", model="m", system_prompt="s")
    output = run_agent_turn(provider, ApiKeyCredential(api_key="k"), agent, "context")

    assert output == "final answer"
    provider.complete.assert_called_once()
    _, kwargs = provider.complete.call_args
    assert "tools" not in kwargs


def test_run_agent_turn_executes_tool_call_then_returns_final_answer():
    tool = ToolSpec(
        name="get_weather",
        description="weather",
        parameters={"type": "object", "properties": {}},
        handler=lambda args: f"sunny in {args['city']}",
    )
    agent = AgentSpec(name="a", model="m", system_prompt="s", tools=(tool,))

    provider = MagicMock()
    provider.complete.side_effect = [
        LLMResponse(
            content="",
            model="m",
            raw={},
            tool_calls=(ToolCall(id="call_1", name="get_weather", arguments={"city": "TLV"}),),
        ),
        LLMResponse(content="It's sunny in TLV.", model="m", raw={}),
    ]

    output = run_agent_turn(provider, ApiKeyCredential(api_key="k"), agent, "what's the weather?")

    assert output == "It's sunny in TLV."
    assert provider.complete.call_count == 2

    second_call_messages = provider.complete.call_args_list[1].kwargs["messages"]
    tool_result_messages = [m for m in second_call_messages if m.role == "tool"]
    assert len(tool_result_messages) == 1
    assert tool_result_messages[0].content == "sunny in TLV"
    assert tool_result_messages[0].tool_call_id == "call_1"

    first_call_kwargs = provider.complete.call_args_list[0].kwargs
    assert first_call_kwargs["tools"][0]["function"]["name"] == "get_weather"


def test_run_agent_turn_unknown_tool_call_reports_error_to_model():
    agent = AgentSpec(name="a", model="m", system_prompt="s", tools=())
    provider = MagicMock()
    provider.complete.side_effect = [
        LLMResponse(
            content="",
            model="m",
            raw={},
            tool_calls=(ToolCall(id="call_1", name="nonexistent", arguments={}),),
        ),
        LLMResponse(content="ok anyway", model="m", raw={}),
    ]

    output = run_agent_turn(provider, ApiKeyCredential(api_key="k"), agent, "task")

    assert output == "ok anyway"
    second_messages = provider.complete.call_args_list[1].kwargs["messages"]
    tool_message = next(m for m in second_messages if m.role == "tool")
    assert "no such tool" in tool_message.content


def test_run_agent_turn_tool_handler_exception_reports_error_to_model():
    def boom(args):
        raise RuntimeError("tool blew up")

    tool = ToolSpec(name="boom", description="d", parameters={}, handler=boom)
    agent = AgentSpec(name="a", model="m", system_prompt="s", tools=(tool,))
    provider = MagicMock()
    provider.complete.side_effect = [
        LLMResponse(
            content="",
            model="m",
            raw={},
            tool_calls=(ToolCall(id="call_1", name="boom", arguments={}),),
        ),
        LLMResponse(content="recovered", model="m", raw={}),
    ]

    output = run_agent_turn(provider, ApiKeyCredential(api_key="k"), agent, "task")

    assert output == "recovered"
    second_messages = provider.complete.call_args_list[1].kwargs["messages"]
    tool_message = next(m for m in second_messages if m.role == "tool")
    assert "tool blew up" in tool_message.content


def test_run_agent_turn_raises_after_exceeding_max_tool_rounds():
    tool = ToolSpec(
        name="loop", description="d", parameters={}, handler=lambda args: "still going"
    )
    agent = AgentSpec(name="a", model="m", system_prompt="s", tools=(tool,), max_tool_rounds=2)
    provider = MagicMock()
    provider.complete.return_value = LLMResponse(
        content="",
        model="m",
        raw={},
        tool_calls=(ToolCall(id="call_1", name="loop", arguments={}),),
    )

    with pytest.raises(RuntimeError):
        run_agent_turn(provider, ApiKeyCredential(api_key="k"), agent, "task")

    assert provider.complete.call_count == 2
