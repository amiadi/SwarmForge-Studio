"""An org's rules for which tools its swarms may use (least privilege).

`ToolPolicy` is plain data (lists and numbers) on purpose: a snapshot of
it travels inside the Temporal workflow input when a run starts, so the
worker enforces exactly the policy that was in force at that moment,
without needing database access. It contains nothing secret.

The rules, all optional:
- `allowed_tools`: shell-style patterns (`"slack_*"`, `"web_search"`);
  when set, only matching tools may be used. `None` allows any tool.
- `denied_tools`: patterns that are never allowed; wins over
  `allowed_tools`.
- `denied_permissions`: capabilities no tool may have — a tool that
  declares one of them (`ToolSpec.permissions`, e.g. `"external_write"`
  for anything that posts or edits in another service) is refused.
  Permissions are what the tool's author *declares*; they describe the
  tool, they don't technically restrict it (see app/security/sandbox.py
  for what is actually enforced at execution time).
- `max_timeout_seconds` / `max_output_chars`: lower the platform's
  per-call limits for this org's runs. They can't raise them.
- `allowed_hosts`: for sandboxed tools that declare `network`, the only
  hosts they may reach (`"api.example.com"`, `"*.example.com"`), on top
  of the platform's own list (app/security/egress.py). `None` adds no
  limit of its own; `[]` blocks all of them.

Checked twice: when a swarm is created (`check_requested_names`, so a
swarm that can never run is refused up front) and in the worker when a
run resolves its tools (`enforce`), which is the check that counts.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.tools.base import ToolSpec

CONNECTED_PREFIX = "connected:"

# Capabilities a tool can declare. Kept as a closed list so a typo in a
# policy ("extenal_write") is rejected instead of silently matching nothing.
KNOWN_PERMISSIONS = frozenset(
    {
        "network",  # makes outbound network calls
        "external_write",  # creates or changes something in another service
        "filesystem_read",
        "filesystem_write",
        "subprocess",  # starts other programs
        "credentials",  # uses a stored credential on someone's behalf
    }
)


class ToolPolicyViolation(Exception):
    """A tool a swarm explicitly asked for isn't allowed by its org's policy."""


@dataclass
class ToolPolicy:
    allowed_tools: list[str] | None = None
    denied_tools: list[str] = field(default_factory=list)
    denied_permissions: list[str] = field(default_factory=list)
    max_timeout_seconds: float | None = None
    max_output_chars: int | None = None
    allowed_hosts: list[str] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ToolPolicy":
        data = data or {}
        return cls(
            allowed_tools=data.get("allowed_tools"),
            denied_tools=list(data.get("denied_tools") or []),
            denied_permissions=list(data.get("denied_permissions") or []),
            max_timeout_seconds=data.get("max_timeout_seconds"),
            max_output_chars=data.get("max_output_chars"),
            allowed_hosts=(
                list(data["allowed_hosts"]) if data.get("allowed_hosts") is not None else None
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def is_unrestricted(self) -> bool:
        return (
            self.allowed_tools is None
            and not self.denied_tools
            and not self.denied_permissions
        )

    def name_refusal(self, name: str) -> str | None:
        """Why the tool called `name` isn't allowed, or None if it is."""
        for pattern in self.denied_tools:
            if fnmatchcase(name, pattern):
                return f"tool {name!r} is denied by this org's tool policy ({pattern!r})"
        if self.allowed_tools is not None and not any(
            fnmatchcase(name, pattern) for pattern in self.allowed_tools
        ):
            return f"tool {name!r} isn't in this org's allowed tools"
        return None

    def tool_refusal(self, tool: "ToolSpec") -> str | None:
        """`name_refusal`, plus a check of the tool's declared permissions."""
        reason = self.name_refusal(tool.name)
        if reason:
            return reason
        blocked = sorted(set(tool.permissions) & set(self.denied_permissions))
        if blocked:
            return (
                f"tool {tool.name!r} needs {', '.join(blocked)}, which this org's tool "
                "policy doesn't allow"
            )
        return None


def check_requested_names(
    policy: ToolPolicy, tool_names: Iterable[str], provider_tools: Mapping[str, Sequence[str]]
) -> list[str]:
    """Refusals for a swarm definition's `tool_names`, checked when the
    swarm is created. `provider_tools` maps each connected-service
    provider to the tool names it offers, so `connected:slack` is refused
    only if none of Slack's tools would be allowed. `connected:*` can't be
    judged until a run knows what its owner has connected, so it passes
    here and is filtered in the worker.
    """
    refusals = []
    for name in tool_names:
        if name == f"{CONNECTED_PREFIX}*":
            continue
        if name.startswith(CONNECTED_PREFIX):
            provider = name[len(CONNECTED_PREFIX) :]
            offered = provider_tools.get(provider, ())
            if offered and all(policy.name_refusal(tool) for tool in offered):
                refusals.append(f"none of {provider}'s tools are allowed by this org's policy")
            continue
        reason = policy.name_refusal(name)
        if reason:
            refusals.append(reason)
    return refusals


def enforce(
    policy: ToolPolicy | None,
    requested_names: Sequence[str],
    tools: Sequence["ToolSpec"],
) -> tuple["ToolSpec", ...]:
    """The worker-side check, after a run's tool names are resolved.

    A tool the swarm asked for by its own name and isn't allowed fails the
    run (`ToolPolicyViolation`) — the swarm can't do what it was built to
    do. A tool that only came in through a `connected:` expansion and isn't
    allowed is quietly left out, so `connected:*` means "every connected
    tool this org allows".
    """
    if policy is None or policy.is_unrestricted():
        return tuple(tools)
    explicit = {name for name in requested_names if not name.startswith(CONNECTED_PREFIX)}
    kept = []
    for tool in tools:
        reason = policy.tool_refusal(tool)
        if reason is None:
            kept.append(tool)
        elif tool.name in explicit:
            raise ToolPolicyViolation(reason)
    return tuple(kept)
