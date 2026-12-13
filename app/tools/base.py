from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ToolSpec:
    """One tool an agent can call.

    `parameters` is a JSON Schema object (as the OpenAI/litellm function-
    calling format expects), and `handler` runs synchronously, taking the
    model-supplied arguments and returning the tool's result as text.

    Phase 5 (least privilege, see app/security/):
    - `permissions` declares what the tool does that an org might want to
      forbid — any of `app.security.tool_policy.KNOWN_PERMISSIONS`, e.g.
      `{"network", "external_write"}` for a tool that posts to another
      service. It's a declaration an org's tool policy is checked
      against, not a technical restriction.
    - `isolate` runs the handler in a separate, resource-limited process
      instead of inside the worker (app/security/sandbox.py). Only works
      for a handler importable by name — a module-level function, not a
      lambda or closure. Tools from pip-installed plugins get this by
      default.
    """

    name: str
    description: str
    parameters: dict
    handler: Callable[[dict], str]
    permissions: frozenset[str] = field(default_factory=frozenset)
    isolate: bool = False


def to_openai_schema(tool: ToolSpec) -> dict:
    """Converts a ToolSpec to the OpenAI/litellm function-calling schema."""
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
    }
