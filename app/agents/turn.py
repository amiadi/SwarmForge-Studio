"""Runs one agent's turn, including any tool calls, to a final text answer.

Shared by the LangGraph pipeline (app/agents/graph.py) and, eventually, the
Temporal activity (app/durable/activities.py) — one place that knows how to
drive the tool-calling loop for any provider.
"""

import logging

from app.agents.spec import AgentSpec
from app.providers import Credential, LLMMessage, LLMProvider
from app.security.sandbox import ExecutionLimits, execute_tool
from app.tools import to_openai_schema

logger = logging.getLogger(__name__)


class MaxToolRoundsExceeded(RuntimeError):
    """An agent's tool-calling loop hit `max_tool_rounds` without a final
    answer. A `RuntimeError` subclass, so existing callers that catch
    `RuntimeError` keep working; the Temporal activity treats it as
    permanent (see app/durable/errors.py) because a retry replays the
    whole turn, tool calls included, against the same limit.
    """


def run_agent_turn(
    provider: LLMProvider,
    credential: Credential,
    agent: AgentSpec,
    context: str,
    limits: ExecutionLimits | None = None,
) -> str:
    """Calls the model, running any tool calls it asks for, until it gives
    a final text answer or `agent.max_tool_rounds` is exhausted.

    Each tool call runs through `app.security.sandbox.execute_tool`
    under `limits` (the platform's defaults when None): a timeout, an
    output cap, redacted errors, and a separate process for tools marked
    `isolate`.
    """
    limits = limits or ExecutionLimits.from_settings()
    tools_by_name = {tool.name: tool for tool in agent.tools}
    tool_schemas = [to_openai_schema(tool) for tool in agent.tools] if agent.tools else None

    messages: list[LLMMessage] = [
        LLMMessage(role="system", content=agent.system_prompt),
        LLMMessage(role="user", content=context),
    ]

    for _ in range(agent.max_tool_rounds):
        kwargs = {"tools": tool_schemas} if tool_schemas else {}
        response = provider.complete(
            model=agent.model, messages=messages, credential=credential, **kwargs
        )
        if not response.tool_calls:
            return response.content

        messages.append(
            LLMMessage(
                role="assistant", content=response.content, tool_calls=response.tool_calls
            )
        )
        for call in response.tool_calls:
            tool = tools_by_name.get(call.name)
            if tool is None:
                result = f"Error: no such tool {call.name!r}"
            else:
                result = execute_tool(tool, call.arguments, limits)
            messages.append(
                LLMMessage(role="tool", content=result, tool_call_id=call.id, name=call.name)
            )

    raise MaxToolRoundsExceeded(
        f"agent {agent.name!r} exceeded max_tool_rounds={agent.max_tool_rounds} "
        "without a final answer"
    )
