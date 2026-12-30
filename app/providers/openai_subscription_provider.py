"""Inference using an OpenAI ChatGPT plan-usage access token (BYOS).

Documented at
https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference:
calls go to the public Responses API, `store` must be `false`, `stream` must
be `true`, and the model must be one the signed-in account can use (fetch
from GET /v1/models and keep entries with visibility "list").

Tool calls use the Responses API's own function-calling shapes, which
differ from Chat Completions': a tool definition is flat
(`{"type": "function", "name", "description", "parameters"}`, not nested
under `"function"`), the model's call arrives as a `function_call` output
item carrying a `call_id`, and its result goes back as a
`function_call_output` input item with that same `call_id`. Because
`store` is `false`, the server keeps nothing between requests, so every
follow-up request replays the whole conversation — earlier calls
included — in `input`, exactly as `run_agent_turn` already builds it.
"""

import json

import httpx

from app.providers.auth import Credential, SubscriptionCredential
from app.providers.base import LLMMessage, LLMProvider, LLMResponse, ToolCall

RESPONSES_ENDPOINT = "https://api.openai.com/v1/responses"


class OpenAISubscriptionProvider(LLMProvider):
    """BYOS: spends the user's own ChatGPT Plus/Pro plan usage, never ours."""

    def complete(
        self,
        model: str,
        messages: list[LLMMessage],
        credential: Credential,
        **kwargs: object,
    ) -> LLMResponse:
        if not isinstance(credential, SubscriptionCredential) or credential.provider != "openai":
            raise TypeError("OpenAISubscriptionProvider requires an OpenAI SubscriptionCredential")
        if not credential.access_token:
            raise ValueError("access_token is required")

        body: dict = {
            "model": model,
            "input": _to_responses_input(messages),
            "store": False,
            "stream": True,
        }
        tools = kwargs.get("tools")
        if isinstance(tools, list) and tools:
            body["tools"] = [_to_responses_tool(tool) for tool in tools]
        headers = {
            "Authorization": f"Bearer {credential.access_token}",
            "Content-Type": "application/json",
        }

        text_parts: list[str] = []
        function_calls: list[dict] = []
        completed_output: list[dict] = []
        completed = False
        # httpx gives up after 5 silent seconds by default, and a model can
        # think for longer than that between two events.
        limit = kwargs.get("timeout")
        timeout = httpx.Timeout(limit if isinstance(limit, int | float) else 600.0, connect=10.0)
        with httpx.stream(
            "POST", RESPONSES_ENDPOINT, headers=headers, json=body, timeout=timeout
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line or not line.startswith("data:"):
                    continue
                event = json.loads(line[len("data:") :].strip())
                event_type = event.get("type")
                if event_type == "response.output_text.delta":
                    text_parts.append(event.get("delta", ""))
                elif event_type == "response.output_item.done":
                    item = event.get("item") or {}
                    if item.get("type") == "function_call":
                        function_calls.append(item)
                elif event_type == "response.completed":
                    completed = True
                    completed_output = (event.get("response") or {}).get("output") or []
                elif event_type in ("response.failed", "response.incomplete", "error"):
                    raise RuntimeError(f"ChatGPT plan-usage request did not complete: {event}")

        if not completed:
            raise RuntimeError("ChatGPT plan-usage stream ended without response.completed")

        if not function_calls:
            # Fallback: a stream that lists the finished items only on the
            # final response.completed event, not as output_item.done events.
            function_calls = [i for i in completed_output if i.get("type") == "function_call"]

        return LLMResponse(
            content="".join(text_parts),
            model=model,
            raw=body,
            tool_calls=tuple(_to_tool_call(item) for item in function_calls),
        )


def _to_responses_tool(tool: dict) -> dict:
    """Flattens an OpenAI Chat Completions tool schema (what
    `app.tools.to_openai_schema` produces) into the Responses API's shape.
    A tool that's already flat is passed through unchanged.
    """
    function = tool.get("function")
    if tool.get("type") != "function" or not isinstance(function, dict):
        return tool
    flat = {"type": "function", "name": function["name"]}
    if "description" in function:
        flat["description"] = function["description"]
    flat["parameters"] = function.get("parameters") or {"type": "object", "properties": {}}
    return flat


def _to_tool_call(item: dict) -> ToolCall:
    arguments = item.get("arguments") or "{}"
    if isinstance(arguments, str):
        arguments = json.loads(arguments)
    return ToolCall(id=item.get("call_id") or item["id"], name=item["name"], arguments=arguments)


def _to_responses_input(messages: list[LLMMessage]) -> list[dict]:
    """Maps our messages onto the Responses API `input` shape.

    The documented flow doesn't address system-role messages for plan
    usage, so to stay honest about an unconfirmed behavior we fold any
    system message into the start of the first user message rather than
    send a role the API may reject.
    """
    system_parts = [m.content for m in messages if m.role == "system"]
    rest = [m for m in messages if m.role != "system"]
    if system_parts and rest:
        first = rest[0]
        prefix = "\n\n".join(system_parts)
        rest[0] = LLMMessage(role=first.role, content=f"{prefix}\n\n{first.content}")
    items: list[dict] = []
    for m in rest:
        if m.role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": m.tool_call_id,
                    "output": m.content,
                }
            )
            continue
        if m.content or not m.tool_calls:
            items.append({"role": m.role, "content": m.content})
        for call in m.tool_calls:
            items.append(
                {
                    "type": "function_call",
                    "call_id": call.id,
                    "name": call.name,
                    "arguments": json.dumps(call.arguments),
                }
            )
    return items
