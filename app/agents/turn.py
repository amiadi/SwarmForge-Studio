"""Runs one agent's turn, including any tool calls, to a final text answer.

Shared by the LangGraph pipeline (app/agents/graph.py) and, eventually, the
Temporal activity (app/durable/activities.py) — one place that knows how to
drive the tool-calling loop for any provider.
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from app.agents.spec import AgentSpec
from app.observability import metrics as m
from app.providers import Credential, LLMMessage, LLMProvider, LLMResponse, ToolCall
from app.providers.costs import estimate_cost_usd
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


class WriteOutcomeUnknown(RuntimeError):
    """A write to another service (a tool with the `external_write`
    permission, such as sending a mail) started on an earlier attempt of
    this turn and was never confirmed finished: the worker stopped or lost
    its database in between. Calling it again could send the same thing
    twice, so the turn stops here instead. Permanent (app/durable/
    errors.py): a person has to check whether it went out.
    """

    def __init__(self, tool: str) -> None:
        super().__init__(
            f"{tool!r} started on an earlier attempt of this turn and it isn't known "
            "whether it finished. The turn stopped instead of calling it again, so "
            "nothing is sent twice. Check whether it went out before running again."
        )
        self.tool = tool


class TurnTimedOut(RuntimeError):
    """A turn took longer than its swarm allows. Permanent
    (app/durable/errors.py): the same model with the same work would take
    about as long again, and a retry would only double the load on it."""

    def __init__(self, seconds: float, writing: str | None = None) -> None:
        message = (
            f"the turn took longer than the {seconds / 60:g} minutes this swarm allows. "
            "Allow more time in the swarm's settings, or give the agent less to do."
        )
        if writing:
            message += (
                f" It was in the middle of {writing!r}, and it isn't known whether that "
                "finished. Check whether it went out before running again."
            )
        super().__init__(message)


class TurnStopped(RuntimeError):
    """Nobody waits for this turn any more (its activity timed out or was
    cancelled), so its thread must not start another call."""


class TurnLimit:
    """How long a turn may take, and whether somebody still waits for it.

    Shared by the thread running the turn, which checks it before each
    model and tool call, and the activity waiting for that thread. A
    thread can't be killed, so this is what ends one: at the latest when
    the call it's in returns, and a model call gets only the time that is
    left. The clock starts with the turn, not while it waits for a thread.
    `seconds=None` sets no limit; `stop()` works either way.
    """

    def __init__(self, seconds: float | None = None) -> None:
        self.seconds = seconds
        self._deadline: float | None = None
        self._stopped = threading.Event()

    def start(self) -> None:
        if self.seconds is not None and self._deadline is None:
            self._deadline = time.monotonic() + self.seconds

    def stop(self) -> None:
        self._stopped.set()

    def remaining(self) -> float | None:
        """Seconds left, or None when there's no limit or it hasn't started."""
        return None if self._deadline is None else self._deadline - time.monotonic()

    def expired(self) -> bool:
        remaining = self.remaining()
        return remaining is not None and remaining <= 0

    def check(self) -> None:
        if self._stopped.is_set():
            raise TurnStopped("the activity this turn belonged to has ended")
        if self.seconds is not None and self.expired():
            raise TurnTimedOut(self.seconds)


@dataclass(frozen=True)
class SavedTurn:
    """Where a turn stood after its last write, as a journal kept it.

    `messages` are those after the system prompt and the task (both come
    from the activity's own input again on a retry, so they're never
    saved). `round` is the round the last write happened in. `in_doubt`
    names a write tool that started and was never confirmed finished.
    """

    round: int
    messages: tuple[LLMMessage, ...]
    in_doubt: str | None = None


class TurnJournal(Protocol):
    """Keeps a turn's progress across retries of the same turn
    (app/durable/turn_journal.py does it in the database).

    `before_write` runs right before a write tool is called and
    `after_write` right after it returns; both save the turn as it stands
    and raise if they can't, so a write never happens without a record
    of it. `saved` is what an earlier attempt left, if anything.
    """

    saved: SavedTurn | None

    def before_write(self, round: int, messages: list[LLMMessage], call: ToolCall) -> None: ...

    def after_write(self, round: int, messages: list[LLMMessage]) -> None: ...


def is_write_tool(tool: Any) -> bool:
    """Whether calling `tool` changes something in another service, as the
    tool itself declares (`ToolSpec.permissions`)."""
    return tool is not None and "external_write" in getattr(tool, "permissions", ())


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
    journal: TurnJournal | None = None,
    limit: TurnLimit | None = None,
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

    `journal`, when given, is told before and after each write to another
    service, and a turn it holds saved progress for carries on from there
    instead of starting over: model calls and writes that already
    happened aren't repeated. A write that started and was never
    confirmed raises `WriteOutcomeUnknown` instead of running again.

    `limit`, when given, bounds the turn: `TurnTimedOut` once its time is
    up, checked before each model and tool call.
    """
    limit = limit or TurnLimit()
    limit.start()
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
                provider, credential, agent, context, limits, _safe_sink(on_event), limit, journal
            )
        except MaxToolRoundsExceeded:
            m.AGENT_TURN_DURATION.record(
                time.perf_counter() - started, {**labels, "outcome": "max_tool_rounds"}
            )
            span.set_status(Status(StatusCode.ERROR, "max_tool_rounds"))
            raise
        except WriteOutcomeUnknown:
            m.AGENT_TURN_DURATION.record(
                time.perf_counter() - started, {**labels, "outcome": "write_in_doubt"}
            )
            span.set_status(Status(StatusCode.ERROR, "write_in_doubt"))
            raise
        except TurnTimedOut:
            m.AGENT_TURN_DURATION.record(
                time.perf_counter() - started, {**labels, "outcome": "timed_out"}
            )
            span.set_status(Status(StatusCode.ERROR, "timed_out"))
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
    limit: TurnLimit,
    journal: TurnJournal | None = None,
) -> tuple[str, int]:
    limits = limits or ExecutionLimits.from_settings()
    tools_by_name = {tool.name: tool for tool in agent.tools}
    tool_schemas = [to_openai_schema(tool) for tool in agent.tools] if agent.tools else None

    messages: list[LLMMessage] = [
        LLMMessage(role="system", content=agent.system_prompt),
        LLMMessage(role="user", content=context),
    ]
    first_round = 1
    # Tool calls the model already asked for that have no result yet:
    # only ever set when carrying on from a saved turn.
    pending: tuple[ToolCall, ...] = ()
    saved = journal.saved if journal is not None else None
    if saved is not None:
        if saved.in_doubt:
            raise WriteOutcomeUnknown(saved.in_doubt)
        messages.extend(saved.messages)
        pending = unanswered_calls(messages)
        # The saved round's model call already happened: carry on with
        # its remaining tool calls, or else with the next round's call.
        first_round = saved.round if pending else saved.round + 1
        emit("turn_resumed", {"round": first_round, "pending_tool_calls": len(pending)})

    for round_number in range(first_round, agent.max_tool_rounds + 1):
        if pending:
            calls, pending = pending, ()
        else:
            limit.check()
            kwargs: dict[str, Any] = {"tools": tool_schemas} if tool_schemas else {}
            remaining = limit.remaining()
            if remaining is not None:
                kwargs["timeout"] = remaining
            response = _complete(provider, credential, agent.model, messages, kwargs)
            emit(
                "model_response",
                {
                    "round": round_number,
                    "model": agent.model,
                    "content": response.content,
                    "tool_calls": [
                        {"id": call.id, "name": call.name, "arguments": call.arguments}
                        for call in response.tool_calls
                    ],
                    "usage": call_usage(agent.model, credential, response),
                },
            )
            if not response.tool_calls:
                return response.content, round_number

            messages.append(
                LLMMessage(
                    role="assistant", content=response.content, tool_calls=response.tool_calls
                )
            )
            calls = response.tool_calls
        for call in calls:
            limit.check()
            tool = tools_by_name.get(call.name)
            writes = is_write_tool(tool)
            if journal is not None and writes:
                journal.before_write(round_number, messages, call)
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
            result, outcome = _call_tool(tool, call.name, call.arguments, limits)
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
            if journal is not None and writes:
                journal.after_write(round_number, messages)

    raise MaxToolRoundsExceeded(
        f"agent {agent.name!r} exceeded max_tool_rounds={agent.max_tool_rounds} "
        "without a final answer"
    )


def unanswered_calls(messages: list[LLMMessage]) -> tuple[ToolCall, ...]:
    """The tool calls of the last assistant message that have no tool
    result after it yet."""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.role != "assistant":
            continue
        answered = {
            m.tool_call_id for m in messages[index + 1 :] if m.role == "tool" and m.tool_call_id
        }
        return tuple(call for call in message.tool_calls if call.id not in answered)
    return ()


def call_usage(model: str, credential: Credential, response: LLMResponse) -> dict[str, Any]:
    """One model call's tokens in (`input`) and out (`output`) and its
    estimated cost (app/providers/costs.py), each None when the provider
    didn't report it or it has no price. The key names hold no "token",
    which the run events' redaction (app/security/redaction.py) would
    take for a secret."""
    tokens_in, tokens_out = _usage(response.raw)
    return {
        "input": tokens_in,
        "output": tokens_out,
        "cost_usd": estimate_cost_usd(model, credential, tokens_in, tokens_out),
    }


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


def _call_tool(tool: Any, name: str, arguments: dict, limits: ExecutionLimits) -> tuple[str, str]:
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
