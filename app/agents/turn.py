"""Runs one agent's turn, including any tool calls, to a final text answer.

Shared by the LangGraph pipeline (app/agents/graph.py) and, eventually, the
Temporal activity (app/durable/activities.py) — one place that knows how to
drive the tool-calling loop for any provider.
"""

import logging
import time
from collections.abc import Callable
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from app.agents.spec import AgentSpec
from app.observability import metrics as m
from app.providers import Credential, LLMMessage, LLMProvider, LLMResponse
from app.security.sandbox import ExecutionLimits, execute_tool
from app.tools import to_openai_schema

logger = logging.getLogger(__name__)
# Spans and metrics here describe the work, never its content: no prompt,
# model output, tool argument or result is recorded.
tracer = trace.get_tracer("swarmforge.agents")


class MaxToolRoundsExceeded(RuntimeError):
    """An agent's tool-calling loop hit `max_tool_rounds` without a final
    answer. A `RuntimeError` subclass, so existing callers that catch
    `RuntimeError` keep working; the Temporal activity treats it as
    permanent (see app/durable/errors.py) because a retry replays the
    whole turn, tool calls included, against the same limit.
    """


# Receives (event type, data) as the turn goes: see
# app/durable/run_events.py for the types. Only ever told what the model
# said and what the tools were given and returned — never the credential,
# the system prompt or the context.
EventSink = Callable[[str, dict[str, Any]], None]


def run_agent_turn(
    provider: LLMProvider,
    credential: Credential,
    agent: AgentSpec,
    context: str,
    limits: ExecutionLimits | None = None,
    on_event: EventSink | None = None,
) -> str:
    """Calls the model, running any tool calls it asks for, until it gives
    a final text answer or `agent.max_tool_rounds` is exhausted.

    Each tool call runs through `app.security.sandbox.execute_tool`
    under `limits` (the platform's defaults when None): a timeout, an
    output cap, redacted errors, and a separate process for tools marked
    `isolate`.

    `on_event`, when given, hears about each model reply, tool call and
    tool result as it happens (the live run view). A sink that raises is
    ignored: watching a run must never break it.
    """
    started = time.perf_counter()
    labels = {"model": m.model_label(agent.model)}
    with tracer.start_as_current_span(
        f"agent.turn {agent.name}",
        record_exception=False,
        set_status_on_exception=False,
        attributes={
            "swarmforge.agent.name": agent.name,
            "gen_ai.request.model": agent.model,
            "swarmforge.agent.tools": len(agent.tools),
        },
    ) as span:
        try:
            answer, rounds = _run_turn(
                provider, credential, agent, context, limits, _safe_sink(on_event)
            )
        except MaxToolRoundsExceeded:
            m.AGENT_TURN_DURATION.record(
                time.perf_counter() - started, {**labels, "outcome": "max_tool_rounds"}
            )
            span.set_status(Status(StatusCode.ERROR, "max_tool_rounds"))
            raise
        except Exception as exc:
            m.AGENT_TURN_DURATION.record(
                time.perf_counter() - started, {**labels, "outcome": "error"}
            )
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            span.set_attribute("error.type", type(exc).__name__)
            raise
        span.set_attribute("swarmforge.agent.rounds", rounds)
        m.AGENT_TURN_DURATION.record(time.perf_counter() - started, {**labels, "outcome": "ok"})
        return answer


def _safe_sink(on_event: EventSink | None) -> EventSink:
    def emit(type: str, data: dict[str, Any]) -> None:
        if on_event is None:
            return
        try:
            on_event(type, data)
        except Exception:
            logger.warning("run event sink failed for %s", type, exc_info=True)

    return emit


def _run_turn(
    provider: LLMProvider,
    credential: Credential,
    agent: AgentSpec,
    context: str,
    limits: ExecutionLimits | None,
    emit: EventSink,
) -> tuple[str, int]:
    limits = limits or ExecutionLimits.from_settings()
    tools_by_name = {tool.name: tool for tool in agent.tools}
    tool_schemas = [to_openai_schema(tool) for tool in agent.tools] if agent.tools else None

    messages: list[LLMMessage] = [
        LLMMessage(role="system", content=agent.system_prompt),
        LLMMessage(role="user", content=context),
    ]

    for round_number in range(1, agent.max_tool_rounds + 1):
        kwargs = {"tools": tool_schemas} if tool_schemas else {}
        response = _complete(provider, credential, agent.model, messages, kwargs)
        emit(
            "model_response",
            {
                "round": round_number,
                "content": response.content,
                "tool_calls": [
                    {"id": call.id, "name": call.name, "arguments": call.arguments}
                    for call in response.tool_calls
                ],
            },
        )
        if not response.tool_calls:
            return response.content, round_number

        messages.append(
            LLMMessage(role="assistant", content=response.content, tool_calls=response.tool_calls)
        )
        for call in response.tool_calls:
            emit(
                "tool_call",
                {
                    "round": round_number,
                    "call_id": call.id,
                    "tool": call.name,
                    "arguments": call.arguments,
                },
            )
            started = time.perf_counter()
            result, outcome = _call_tool(
                tools_by_name.get(call.name), call.name, call.arguments, limits
            )
            emit(
                "tool_result",
                {
                    "round": round_number,
                    "call_id": call.id,
                    "tool": call.name,
                    "outcome": outcome,
                    "result": result,
                    "duration_ms": round((time.perf_counter() - started) * 1000),
                },
            )
            messages.append(
                LLMMessage(role="tool", content=result, tool_call_id=call.id, name=call.name)
            )

    raise MaxToolRoundsExceeded(
        f"agent {agent.name!r} exceeded max_tool_rounds={agent.max_tool_rounds} "
        "without a final answer"
    )


def _usage(raw: dict) -> tuple[int | None, int | None]:
    """(input, output) tokens from a chat-completions or Responses-API
    response body, when the provider reported them."""
    usage = raw.get("usage") if isinstance(raw, dict) else None
    if not isinstance(usage, dict):
        return None, None
    tokens_in = usage.get("prompt_tokens", usage.get("input_tokens"))
    tokens_out = usage.get("completion_tokens", usage.get("output_tokens"))
    return (
        tokens_in if isinstance(tokens_in, int) else None,
        tokens_out if isinstance(tokens_out, int) else None,
    )


def _complete(
    provider: LLMProvider,
    credential: Credential,
    model: str,
    messages: list[LLMMessage],
    kwargs: dict[str, Any],
) -> LLMResponse:
    labels = {"gen_ai.operation.name": "chat", "gen_ai.request.model": m.model_label(model)}
    started = time.perf_counter()
    with tracer.start_as_current_span(
        f"chat {model}",
        record_exception=False,
        set_status_on_exception=False,
        kind=trace.SpanKind.CLIENT,
        attributes={
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": model,
            "gen_ai.provider.name": m.provider_label(model),
            "swarmforge.llm.messages": len(messages),
        },
    ) as span:
        try:
            response = provider.complete(
                model=model, messages=messages, credential=credential, **kwargs
            )
        except Exception as exc:
            error = type(exc).__name__
            m.LLM_DURATION.record(time.perf_counter() - started, {**labels, "error.type": error})
            span.set_status(Status(StatusCode.ERROR, error))
            span.set_attribute("error.type", error)
            raise
        m.LLM_DURATION.record(time.perf_counter() - started, labels)
        tokens_in, tokens_out = _usage(response.raw)
        model_label = labels["gen_ai.request.model"]
        if tokens_in is not None:
            span.set_attribute("gen_ai.usage.input_tokens", tokens_in)
            m.LLM_TOKENS.add(tokens_in, {"model": model_label, "type": "input"})
        if tokens_out is not None:
            span.set_attribute("gen_ai.usage.output_tokens", tokens_out)
            m.LLM_TOKENS.add(tokens_out, {"model": model_label, "type": "output"})
        span.set_attribute("swarmforge.llm.tool_calls", len(response.tool_calls))
        return response


def _call_tool(
    tool: Any, name: str, arguments: dict, limits: ExecutionLimits
) -> tuple[str, str]:
    """Runs one tool call; returns (what to tell the model, outcome)."""
    started = time.perf_counter()
    tool_label = m.bounded("tool", name) if tool is not None else "unknown"
    with tracer.start_as_current_span(
        f"tool {name}",
        record_exception=False,
        set_status_on_exception=False,
        attributes={
            "swarmforge.tool.name": name,
            "swarmforge.tool.isolated": bool(getattr(tool, "isolate", False)),
        },
    ) as span:
        if tool is None:
            result = f"Error: no such tool {name!r}"
            outcome = "unknown_tool"
        else:
            result = execute_tool(tool, arguments, limits)
            if not result.startswith("Error:"):
                outcome = "ok"
            elif "timed out" in result:
                outcome = "timeout"
            else:
                outcome = "error"
        if outcome != "ok":
            # Only the kind of failure: the message can quote tool output.
            span.set_status(Status(StatusCode.ERROR, outcome))
        span.set_attribute("swarmforge.tool.outcome", outcome)
        m.TOOL_CALL_DURATION.record(
            time.perf_counter() - started, {"tool": tool_label, "outcome": outcome}
        )
        return result, outcome
