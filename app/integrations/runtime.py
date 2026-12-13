"""Turns a swarm agent's `tool_names` into tools, including the tools of
services the run's owner has connected (Phase 8).

What an agent can ask for in `tool_names`, besides tools registered with
`app.tools.register_tool` (which always win on a name clash):

- a connected-service tool by name, e.g. `"slack_post_message"`;
- `"connected:<provider>"`, e.g. `"connected:confluence"` — every tool
  that service offers;
- `"connected:*"` — every tool of every service the owner has connected
  (no error if they've connected none).

The run's owner is the user who started it (`owner_user_id`, carried in
`SwarmWorkflowInput` as a plain id). Their tokens are never put in the
workflow input: they're read and, if needed, refreshed here, inside the
activity, straight from the encrypted store. A run with no owner — one
started by an inbound webhook — can't use personal tools.
"""

from collections.abc import Sequence

from temporalio.exceptions import ApplicationError

from app.integrations.base import OAuthExchangeError
from app.integrations.registry import PROVIDER_CLASSES, provider_for_tool
from app.tools import ToolSpec, get_tool, registered_tool_names

CONNECTED_PREFIX = "connected:"
ALL_CONNECTED = f"{CONNECTED_PREFIX}*"


def _wanted_providers(tool_names: Sequence[str]) -> tuple[set[str], bool]:
    """Which providers the names ask for, and whether `connected:*` was
    among them. Names that are registered static tools don't count."""
    static = set(registered_tool_names())
    wanted: set[str] = set()
    wildcard = False
    for name in tool_names:
        if name in static:
            continue
        if name == ALL_CONNECTED:
            wildcard = True
        elif name.startswith(CONNECTED_PREFIX):
            provider = name[len(CONNECTED_PREFIX) :]
            if provider not in PROVIDER_CLASSES:
                raise ApplicationError(
                    f"unknown connected service {provider!r} in tool_names", non_retryable=True
                )
            wanted.add(provider)
        else:
            owner = provider_for_tool(name)
            if owner:
                wanted.add(owner)
    return wanted, wildcard


async def resolve_agent_tools(
    tool_names: Sequence[str], owner_user_id: str | None
) -> tuple[ToolSpec, ...]:
    wanted, wildcard = _wanted_providers(tool_names)
    connected_tools: dict[str, ToolSpec] = {}
    if wanted or wildcard:
        connected_tools = await _connected_tools(owner_user_id, wanted, wildcard)

    static = set(registered_tool_names())
    resolved: dict[str, ToolSpec] = {}
    for name in tool_names:
        if name in static:
            resolved[name] = get_tool(name)
        elif name == ALL_CONNECTED:
            resolved.update(connected_tools)
        elif name.startswith(CONNECTED_PREFIX):
            provider = name[len(CONNECTED_PREFIX) :]
            for tool_name in PROVIDER_CLASSES[provider].tool_names:
                resolved[tool_name] = connected_tools[tool_name]
        elif name in connected_tools:
            resolved[name] = connected_tools[name]
        else:
            resolved[name] = get_tool(name)  # raises the registry's usual KeyError
    return tuple(resolved.values())


async def _connected_tools(
    owner_user_id: str | None, wanted: set[str], wildcard: bool
) -> dict[str, ToolSpec]:
    if owner_user_id is None:
        raise ApplicationError(
            "this run has no owning user (it wasn't started by a signed-in user), so it "
            "can't use personal connected-service tools",
            non_retryable=True,
        )
    # Imported here so a worker whose swarms use no connected tools never
    # needs the database configured.
    from app.api.db import get_session_factory
    from app.integrations import service
    from app.integrations.registry import get_provider

    tools: dict[str, ToolSpec] = {}
    async with get_session_factory()() as session:
        connections = {
            c.provider: c for c in await service.list_connections(session, owner_user_id)
        }
        missing = sorted(wanted - connections.keys())
        if missing:
            raise ApplicationError(
                f"the user who started this run hasn't connected: {', '.join(missing)}",
                non_retryable=True,
            )
        for provider_name, connection in connections.items():
            if not wildcard and provider_name not in wanted:
                continue
            try:
                access_token = await service.fresh_access_token(session, connection)
            except (service.ConnectionExpiredError, OAuthExchangeError) as exc:
                if provider_name not in wanted:
                    continue  # only reached via connected:*; use what still works
                raise ApplicationError(
                    f"{provider_name}: {exc}; the user needs to reconnect it",
                    non_retryable=True,
                ) from exc
            provider = get_provider(provider_name)
            for tool in provider.build_tools(access_token, service.account_of(connection)):
                tools[tool.name] = tool
    return tools
