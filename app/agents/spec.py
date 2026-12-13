from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from app.tools import ToolSpec

if TYPE_CHECKING:
    from app.agents.state import SwarmState


@dataclass(frozen=True)
class AgentSpec:
    """One agent's configuration in a swarm pipeline.

    `router`, when set, is called with the state *after* this agent's turn
    and must return either another agent's name (to jump/loop there next)
    or `None` to fall through to the positional default (the next agent in
    sequence, or END if this is the last one). It is LangGraph-only: like
    `tools[*].handler`, a Python callable can't cross the Temporal
    serialization boundary, so it has no equivalent on the Temporal side
    (`app.durable.workflows.SwarmAgentConfig`) and is dropped if an
    AgentSpec is ever converted to one.
    """

    name: str
    model: str
    system_prompt: str
    tools: tuple[ToolSpec, ...] = field(default_factory=tuple)
    max_tool_rounds: int = 5
    router: "Callable[[SwarmState], str | None] | None" = None
