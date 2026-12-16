from unittest.mock import MagicMock, patch

import pytest

from app.providers import (
    ApiKeyCredential,
    LLMMessage,
    LocalCredential,
    SubscriptionCredential,
    get_provider,
)
from app.providers.factory import get_provider as factory_get_provider
from app.providers.openai_subscription_provider import OpenAISubscriptionProvider


def test_get_provider_for_api_key_is_litellm():
    provider = get_provider(ApiKeyCredential(api_key="k"))
    assert provider.__class__.__name__ == "LiteLLMProvider"


def test_get_provider_for_local_credential_is_litellm():
    provider = get_provider(LocalCredential(api_base="http://localhost:11434"))
    assert provider.__class__.__name__ == "LiteLLMProvider"


@patch("litellm.completion")
def test_litellm_complete_local_credential_sends_api_base_and_placeholder_key(mock_completion):
    mock_message = MagicMock()
    mock_message.content = "hi from ollama"
    mock_message.tool_calls = None
    mock_choice = MagicMock()
    mock_choice.message = mock_message
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]
    mock_response.model_dump.return_value = {"ok": True}
    mock_completion.return_value = mock_response

    provider = get_provider(LocalCredential(api_base="http://localhost:11434"))
    result = provider.complete(
        model="ollama/llama3.1",
        messages=[LLMMessage(role="user", content="hi")],
        credential=LocalCredential(api_base="http://localhost:11434"),
    )

    assert result.content == "hi from ollama"
    _, call_kwargs = mock_completion.call_args
    assert call_kwargs["model"] == "ollama/llama3.1"
    assert call_kwargs["api_base"] == "http://localhost:11434"
    assert call_kwargs["api_key"] == "local-no-key-needed"


@patch("litellm.completion")
def test_litellm_complete_local_credential_uses_caller_api_key_when_given(mock_completion):
    mock_message = MagicMock()
    mock_message.content = "hi"
    mock_message.tool_calls = None
    mock_choice = MagicMock()
    mock_choice.message = mock_message
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]
    mock_response.model_dump.return_value = {"ok": True}
    mock_completion.return_value = mock_response

    provider = get_provider(LocalCredential(api_base="http://localhost:8000", api_key="sk-local"))
    provider.complete(
        model="openai/local-model",
        messages=[LLMMessage(role="user", content="hi")],
        credential=LocalCredential(api_base="http://localhost:8000", api_key="sk-local"),
    )

    _, call_kwargs = mock_completion.call_args
    # An OpenAI-compatible server answers under /v1, added when the saved
    # address is only the server.
    assert call_kwargs["api_base"] == "http://localhost:8000/v1"
    assert call_kwargs["api_key"] == "sk-local"


def test_litellm_rejects_unknown_credential_type():
    provider = get_provider(ApiKeyCredential(api_key="k"))
    with pytest.raises(TypeError):
        provider.complete(
            model="openai/gpt-5",
            messages=[LLMMessage(role="user", content="hi")],
            credential=object(),  # type: ignore[arg-type]
        )


def test_get_provider_for_openai_subscription():
    provider = get_provider(SubscriptionCredential(provider="openai", access_token="t"))
    assert isinstance(provider, OpenAISubscriptionProvider)


def test_get_provider_unsupported_subscription_vendor_raises():
    with pytest.raises(ValueError):
        factory_get_provider(SubscriptionCredential(provider="anthropic", access_token="t"))


def test_litellm_complete_requires_api_key():
    provider = get_provider(ApiKeyCredential(api_key=""))
    with pytest.raises(ValueError):
        provider.complete(
            model="anthropic/claude-sonnet-5-5",
            messages=[LLMMessage(role="user", content="hi")],
            credential=ApiKeyCredential(api_key=""),
        )


def test_litellm_rejects_subscription_credential():
    provider = get_provider(ApiKeyCredential(api_key="k"))
    with pytest.raises(TypeError):
        provider.complete(
            model="anthropic/claude-sonnet-5-5",
            messages=[LLMMessage(role="user", content="hi")],
            credential=SubscriptionCredential(provider="openai", access_token="t"),
        )


@patch("litellm.completion")
def test_litellm_complete_passes_caller_key_and_returns_response(mock_completion):
    mock_message = MagicMock()
    mock_message.content = "hello back"
    mock_message.tool_calls = None
    mock_choice = MagicMock()
    mock_choice.message = mock_message
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]
    mock_response.model_dump.return_value = {"ok": True}
    mock_completion.return_value = mock_response

    provider = get_provider(ApiKeyCredential(api_key="user-supplied-key"))
    result = provider.complete(
        model="anthropic/claude-sonnet-5-5",
        messages=[LLMMessage(role="user", content="hi")],
        credential=ApiKeyCredential(api_key="user-supplied-key"),
    )

    assert result.content == "hello back"
    assert result.model == "anthropic/claude-sonnet-5-5"
    mock_completion.assert_called_once()
    _, call_kwargs = mock_completion.call_args
    assert call_kwargs["api_key"] == "user-supplied-key"


@pytest.mark.parametrize(
    ("model", "expected_litellm_provider"),
    [
        ("openrouter/anthropic/claude-sonnet-5-5", "openrouter"),
        ("zai/glm-4.6", "zai"),
        ("qwencloud/qwen-max", "qwencloud"),
        ("dashscope/qwen-max", "dashscope"),
    ],
)
def test_litellm_resolves_openrouter_glm_qwen_model_strings(model, expected_litellm_provider):
    # No network call: this only checks litellm's own provider routing, which
    # our BYOK layer relies on for any vendor litellm supports.
    from litellm.utils import get_llm_provider

    _, provider, _, _ = get_llm_provider(model=model)
    assert provider == expected_litellm_provider


@patch("litellm.completion")
def test_litellm_complete_works_for_openrouter_model_string(mock_completion):
    mock_message = MagicMock()
    mock_message.content = "hi from openrouter"
    mock_message.tool_calls = None
    mock_choice = MagicMock()
    mock_choice.message = mock_message
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]
    mock_response.model_dump.return_value = {"ok": True}
    mock_completion.return_value = mock_response

    provider = get_provider(ApiKeyCredential(api_key="or-key"))
    result = provider.complete(
        model="openrouter/qwen/qwen3-max",
        messages=[LLMMessage(role="user", content="hi")],
        credential=ApiKeyCredential(api_key="or-key"),
    )

    assert result.content == "hi from openrouter"
    _, call_kwargs = mock_completion.call_args
    assert call_kwargs["model"] == "openrouter/qwen/qwen3-max"
    assert call_kwargs["api_key"] == "or-key"


@patch("litellm.completion")
def test_litellm_complete_parses_tool_calls(mock_completion):
    mock_function = MagicMock()
    mock_function.name = "get_weather"
    mock_function.arguments = '{"city": "Tel Aviv"}'
    mock_tool_call = MagicMock()
    mock_tool_call.id = "call_1"
    mock_tool_call.function = mock_function

    mock_message = MagicMock()
    mock_message.content = None
    mock_message.tool_calls = [mock_tool_call]
    mock_choice = MagicMock()
    mock_choice.message = mock_message
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]
    mock_response.model_dump.return_value = {"ok": True}
    mock_completion.return_value = mock_response

    provider = get_provider(ApiKeyCredential(api_key="k"))
    result = provider.complete(
        model="openai/gpt-5",
        messages=[LLMMessage(role="user", content="what's the weather in Tel Aviv?")],
        credential=ApiKeyCredential(api_key="k"),
        tools=[{"type": "function", "function": {"name": "get_weather"}}],
    )

    assert result.content == ""  # None content normalized to ""
    assert len(result.tool_calls) == 1
    assert result.tool_calls[0].id == "call_1"
    assert result.tool_calls[0].name == "get_weather"
    assert result.tool_calls[0].arguments == {"city": "Tel Aviv"}

    _, call_kwargs = mock_completion.call_args
    assert call_kwargs["tools"] == [{"type": "function", "function": {"name": "get_weather"}}]


@patch("litellm.completion")
def test_litellm_complete_sends_tool_result_and_assistant_tool_calls(mock_completion):
    from app.providers import ToolCall

    mock_message = MagicMock()
    mock_message.content = "done"
    mock_message.tool_calls = None
    mock_choice = MagicMock()
    mock_choice.message = mock_message
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]
    mock_response.model_dump.return_value = {"ok": True}
    mock_completion.return_value = mock_response

    provider = get_provider(ApiKeyCredential(api_key="k"))
    provider.complete(
        model="openai/gpt-5",
        messages=[
            LLMMessage(role="user", content="what's the weather?"),
            LLMMessage(
                role="assistant",
                content="",
                tool_calls=(ToolCall(id="call_1", name="get_weather", arguments={"city": "TLV"}),),
            ),
            LLMMessage(role="tool", content="sunny", tool_call_id="call_1", name="get_weather"),
        ],
        credential=ApiKeyCredential(api_key="k"),
    )

    _, call_kwargs = mock_completion.call_args
    sent_messages = call_kwargs["messages"]
    assert sent_messages[1]["tool_calls"] == [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "get_weather", "arguments": '{"city": "TLV"}'},
        }
    ]
    assert sent_messages[2] == {
        "role": "tool",
        "content": "sunny",
        "tool_call_id": "call_1",
        "name": "get_weather",
    }
