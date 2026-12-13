"""A configurable multi-agent swarm pipeline built on LangGraph.

Phase 1b of the roadmap, deepened in Phase 1 follow-up work. A swarm is a
sequence of AgentSpecs. By default each runs in order, sees the task plus
every prior agent's output, and hands off to the next. An AgentSpec can
also set `router`, turning the pipeline into a dynamic/supervisor-style
graph: after that agent's turn, `router(state)` picks the next agent by
name (or falls through to the positional default), which allows jumps and
loops as well as strict sequences. Loops are bounded by `max_steps` so a
misbehaving router can't run forever. If any agent's call fails, or a
router names an unknown agent, the run stops with `error` set instead of
raising out of the graph and losing the steps already done.

Tool calls (Phase 1b) and Temporal-backed durable execution (1c) build on
this shape; dynamic routing here is LangGraph-only (see `AgentSpec.router`
docstring) and has no Temporal equivalent yet.
"""

import logging
from collections.abc import Callable, Sequence

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agents.context import render_context
from app.agents.spec import AgentSpec
from app.agents.state import StepResult, SwarmState
from app.agents.turn import run_agent_turn
from app.providers import Credential, LLMProvider, get_provider

logger = logging.getLogger(__name__)

DEFAULT_MAX_STEPS = 50


def build_swarm_graph(
    credential: Credential,
    agents: Sequence[AgentSpec],
    max_steps: int = DEFAULT_MAX_STEPS,
) -> CompiledStateGraph:
    """Builds and compiles a swarm graph for `agents`.

    All agents share one credential and provider instance (resolved once,
    from the credential's type/vendor), but each can use its own model, so
    e.g. a cheaper model can triage and a stronger one can do the real work.

    `max_steps` bounds the total number of agent turns in a single run,
    regardless of routing — without it, a router with a routing bug (or an
    intentionally cyclic graph with no real exit condition) could loop
    forever. Reaching it is reported as an error, the same way an agent
    failure is, so the run stops cleanly with whatever steps already ran.
    """
    if not agents:
        raise ValueError("at least one AgentSpec is required")
    if max_steps < 1:
        raise ValueError("max_steps must be at least 1")

    provider = get_provider(credential)
    names = [agent.name for agent in agents]
    name_set = set(names)
    if len(name_set) != len(names):
        raise ValueError(f"agent names must be unique, got: {names}")

    default_next = {
        name: (names[i + 1] if i + 1 < len(names) else None) for i, name in enumerate(names)
    }

    graph = StateGraph(SwarmState)
    for agent in agents:
        node = _make_node(
            provider, credential, agent, default_next[agent.name], name_set, max_steps
        )
        # mypy can't resolve add_node's overloads for a closure-returned
        # Callable even though it matches the `_Node[NodeInputT]` protocol
        # at runtime; see langgraph.graph._node.StateNode.
        graph.add_node(agent.name, node)  # type: ignore[call-overload]

    graph.add_edge(START, names[0])
    for name in names:
        graph.add_conditional_edges(name, _make_router())
    graph.add_edge(names[-1], END)

    return graph.compile()


def _make_node(
    provider: LLMProvider,
    credential: Credential,
    agent: AgentSpec,
    default_next: str | None,
    known_names: set[str],
    max_steps: int,
) -> Callable[[SwarmState], dict[str, object]]:
    def node(state: SwarmState) -> dict[str, object]:
        step_count = state["step_count"] + 1
        if step_count > max_steps:
            return {"error": f"exceeded max_steps ({max_steps})", "step_count": step_count}

        context = render_context(state["task"], state["steps"])
        try:
            output = run_agent_turn(provider, credential, agent, context)
        except Exception as exc:  # any vendor's provider, or a tool, can raise
            logger.exception("agent %r failed", agent.name)
            return {"error": f"{agent.name}: {exc}", "step_count": step_count}

        step: StepResult = {"agent": agent.name, "output": output}
        new_steps = [*state["steps"], step]
        update: dict[str, object] = {"steps": new_steps, "step_count": step_count}

        next_name = default_next
        if agent.router is not None:
            routed = agent.router({**state, "steps": new_steps, "step_count": step_count})
            if routed is not None:
                if routed not in known_names:
                    return {
                        "error": f"{agent.name}: router returned unknown agent {routed!r}",
                        "steps": new_steps,
                        "step_count": step_count,
                    }
                next_name = routed

        update["next_node"] = next_name if next_name is not None else END
        if next_name is None:
            update["result"] = output
        return update

    return node


def _make_router() -> Callable[[SwarmState], str]:
    def route(state: SwarmState) -> str:
        if state.get("error"):
            return END
        return state.get("next_node", END)  # type: ignore[return-value]

    return route
