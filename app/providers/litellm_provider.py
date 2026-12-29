import json

from app.providers import local_models
from app.providers.auth import ApiKeyCredential, Credential, LocalCredential
from app.providers.base import LLMMessage, LLMProvider, LLMResponse, ToolCall

# Sent as the API key to a local server when the caller didn't give one.
# Most OpenAI-compatible local servers (vLLM, LM Studio, llama.cpp) don't
# check it; litellm requires some non-empty string be passed either way.
_NO_KEY_NEEDED = "local-no-key-needed"


class LiteLLMProvider(LLMProvider):
    """Routes completions through litellm, giving BYOK access to every
    frontier LLM provider litellm supports (Anthropic, OpenAI, Google, and
    more) through one interface, keyed by a `provider/model` string such as
    `anthropic/claude-sonnet-5-5` or `openai/gpt-5`. Also handles
    `LocalCredential`, for a self-hosted OpenAI-compatible server (Ollama,
    vLLM, LM Studio, ...) reached via `api_base` instead of a vendor.
    """

    def complete(
        self,
        model: str,
        messages: list[LLMMessage],
        credential: Credential,
        **kwargs: object,
    ) -> LLMResponse:
        if not isinstance(credential, ApiKeyCredential | LocalCredential):
            raise TypeError(
                "LiteLLMProvider accepts an ApiKeyCredential (BYOK) or a "
                "LocalCredential (self-hosted server)"
            )

        import litellm

        call_model = model
        if isinstance(credential, LocalCredential):
            # Fit the name and the address to each other: a bare name gets
            # `openai/`, and `/v1` is added or dropped to match the API the
            # name's prefix calls (app/providers/local_models.py).
            call_model, api_base = local_models.route(model, credential.api_base)
            kwargs.setdefault("api_base", api_base)
            api_key = credential.api_key or _NO_KEY_NEEDED
            # The OpenAI client sends a request that timed out twice more
            # on its own. A slow local server would then work on three
            # copies of it; Temporal retries what's worth retrying.
            kwargs.setdefault("max_retries", 0)
        else:
            if not credential.api_key:
                raise ValueError("api_key is required: SwarmForge never stores or reuses keys")
            api_key = credential.api_key

        response = litellm.completion(
            model=call_model,
            messages=[_to_litellm_message(m) for m in messages],
            api_key=api_key,
            **kwargs,
        )
        message = response.choices[0].message
        return LLMResponse(
            content=message.content or "",
            model=model,
            raw=response.model_dump() if hasattr(response, "model_dump") else dict(response),
            tool_calls=_parse_tool_calls(message),
        )


def _to_litellm_message(message: LLMMessage) -> dict:
    payload: dict = {"role": message.role, "content": message.content}
    if message.tool_call_id is not None:
        payload["tool_call_id"] = message.tool_call_id
    if message.name is not None:
        payload["name"] = message.name
    if message.tool_calls:
        payload["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
            }
            for call in message.tool_calls
        ]
    return payload


def _parse_tool_calls(message: object) -> tuple[ToolCall, ...]:
    raw_tool_calls = getattr(message, "tool_calls", None) or []
    tool_calls = []
    for call in raw_tool_calls:
        arguments = call.function.arguments
        if isinstance(arguments, str):
            arguments = json.loads(arguments) if arguments else {}
        tool_calls.append(ToolCall(id=call.id, name=call.function.name, arguments=arguments))
    return tuple(tool_calls)
