import json
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from app.agents.spec import AgentSpec
from app.agents.turn import run_agent_turn
from app.providers.auth import ApiKeyCredential, SubscriptionCredential
from app.providers.base import LLMMessage, ToolCall
from app.providers.openai_subscription_provider import OpenAISubscriptionProvider
from app.tools import ToolSpec


def _sse_lines(events: list[dict]) -> list[str]:
    return [f"data: {json.dumps(e)}" for e in events]


@contextmanager
def _fake_stream(events: list[dict]):
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.iter_lines.return_value = _sse_lines(events)
    yield response


def test_requires_subscription_credential():
    provider = OpenAISubscriptionProvider()
    with pytest.raises(TypeError):
        provider.complete(
            model="gpt-6.1-sol",
            messages=[LLMMessage(role="user", content="hi")],
            credential=ApiKeyCredential(api_key="k"),
        )


def test_requires_access_token():
    provider = OpenAISubscriptionProvider()
    with pytest.raises(ValueError):
        provider.complete(
            model="gpt-6.1-sol",
            messages=[LLMMessage(role="user", content="hi")],
            credential=SubscriptionCredential(provider="openai", access_token=""),
        )


def test_complete_streams_text_and_folds_system_message():
    events = [
        {"type": "response.output_text.delta", "delta": "Hello, "},
        {"type": "response.output_text.delta", "delta": "world!"},
        {"type": "response.completed"},
    ]
    with patch("httpx.stream") as mock_stream:
        mock_stream.return_value = _fake_stream(events)

        provider = OpenAISubscriptionProvider()
        result = provider.complete(
            model="gpt-6.1-sol",
            messages=[
                LLMMessage(role="system", content="be terse"),
                LLMMessage(role="user", content="say hi"),
            ],
            credential=SubscriptionCredential(provider="openai", access_token="tok"),
        )

    assert result.content == "Hello, world!"
    assert result.model == "gpt-6.1-sol"

    _, call_kwargs = mock_stream.call_args
    assert call_kwargs["headers"]["Authorization"] == "Bearer tok"
    body = call_kwargs["json"]
    assert body["store"] is False
    assert body["stream"] is True
    assert body["input"][0]["content"].startswith("be terse")


def test_complete_raises_on_failed_event():
    events = [{"type": "response.failed", "error": "subscription_sharing_usage_limit_exceeded"}]
    with patch("httpx.stream") as mock_stream:
        mock_stream.return_value = _fake_stream(events)

        provider = OpenAISubscriptionProvider()
        with pytest.raises(RuntimeError):
            provider.complete(
                model="gpt-6.1-sol",
                messages=[LLMMessage(role="user", content="hi")],
                credential=SubscriptionCredential(provider="openai", access_token="tok"),
            )


_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Weather for a city",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
    },
}


def test_complete_sends_tools_in_responses_shape_and_parses_function_calls():
    events = [
        {
            "type": "response.output_item.done",
            "item": {
                "type": "function_call",
                "id": "fc_1",
                "call_id": "call_1",
                "name": "get_weather",
                "arguments": '{"city": "Haifa"}',
            },
        },
        {"type": "response.completed", "response": {"output": []}},
    ]
    with patch("httpx.stream") as mock_stream:
        mock_stream.return_value = _fake_stream(events)

        result = OpenAISubscriptionProvider().complete(
            model="gpt-6.1-sol",
            messages=[LLMMessage(role="user", content="weather in Haifa?")],
            credential=SubscriptionCredential(provider="openai", access_token="tok"),
            tools=[_TOOL_SCHEMA],
        )

    assert result.content == ""
    assert result.tool_calls == (
        ToolCall(id="call_1", name="get_weather", arguments={"city": "Haifa"}),
    )
    body = mock_stream.call_args.kwargs["json"]
    assert body["tools"] == [
        {
            "type": "function",
            "name": "get_weather",
            "description": "Weather for a city",
            "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
        }
    ]


def test_complete_reads_function_calls_from_completed_event_as_fallback():
    events = [
        {
            "type": "response.completed",
            "response": {
                "output": [
                    {"type": "message", "content": []},
                    {
                        "type": "function_call",
                        "call_id": "call_9",
                        "name": "get_weather",
                        "arguments": "",
                    },
                ]
            },
        },
    ]
    with patch("httpx.stream") as mock_stream:
        mock_stream.return_value = _fake_stream(events)
        result = OpenAISubscriptionProvider().complete(
            model="gpt-6.1-sol",
            messages=[LLMMessage(role="user", content="hi")],
            credential=SubscriptionCredential(provider="openai", access_token="tok"),
            tools=[_TOOL_SCHEMA],
        )

    assert result.tool_calls == (ToolCall(id="call_9", name="get_weather", arguments={}),)


def test_follow_up_request_replays_calls_and_results_as_responses_items():
    events = [
        {"type": "response.output_text.delta", "delta": "Sunny."},
        {"type": "response.completed"},
    ]
    call = ToolCall(id="call_1", name="get_weather", arguments={"city": "Haifa"})
    with patch("httpx.stream") as mock_stream:
        mock_stream.return_value = _fake_stream(events)
        OpenAISubscriptionProvider().complete(
            model="gpt-6.1-sol",
            messages=[
                LLMMessage(role="system", content="be terse"),
                LLMMessage(role="user", content="weather in Haifa?"),
                LLMMessage(role="assistant", content="", tool_calls=(call,)),
                LLMMessage(
                    role="tool", content="sunny, 24C", tool_call_id="call_1", name="get_weather"
                ),
            ],
            credential=SubscriptionCredential(provider="openai", access_token="tok"),
            tools=[_TOOL_SCHEMA],
        )

    assert mock_stream.call_args.kwargs["json"]["input"] == [
        {"role": "user", "content": "be terse\n\nweather in Haifa?"},
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "get_weather",
            "arguments": '{"city": "Haifa"}',
        },
        {"type": "function_call_output", "call_id": "call_1", "output": "sunny, 24C"},
    ]


def test_agent_turn_with_tools_runs_end_to_end_over_subscription():
    """The whole point of this change: `run_agent_turn` (the loop both
    executors share) now works with a ChatGPT subscription credential
    when the agent has tools, not only with an API key.
    """
    first = [
        {
            "type": "response.output_item.done",
            "item": {
                "type": "function_call",
                "call_id": "call_1",
                "name": "get_weather",
                "arguments": '{"city": "Haifa"}',
            },
        },
        {"type": "response.completed"},
    ]
    second = [
        {"type": "response.output_text.delta", "delta": "It's sunny in Haifa."},
        {"type": "response.completed"},
    ]
    seen_args = []

    def handler(args: dict) -> str:
        seen_args.append(args)
        return "sunny, 24C"

    agent = AgentSpec(
        name="weather",
        model="gpt-6.1-sol",
        system_prompt="answer with the tool",
        tools=(
            ToolSpec(
                name="get_weather",
                description="Weather for a city",
                parameters=_TOOL_SCHEMA["function"]["parameters"],
                handler=handler,
            ),
        ),
    )
    with patch("httpx.stream") as mock_stream:
        mock_stream.side_effect = [_fake_stream(first), _fake_stream(second)]
        answer = run_agent_turn(
            OpenAISubscriptionProvider(),
            SubscriptionCredential(provider="openai", access_token="tok"),
            agent,
            "weather in Haifa?",
        )

    assert answer == "It's sunny in Haifa."
    assert seen_args == [{"city": "Haifa"}]
    second_input = mock_stream.call_args_list[1].kwargs["json"]["input"]
    assert second_input[-1] == {
        "type": "function_call_output",
        "call_id": "call_1",
        "output": "sunny, 24C",
    }
