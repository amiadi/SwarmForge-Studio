"""Turns a swarm agent's `tool_names` into tools, including the tools of
services the run's owner has connected (Phase 8).

What an agent can ask for in `tool_names`, besides tools registered with
`app.tools.register_tool` (which always win on a name clash):

- a connected-service tool by name, e.g. `"slack_post_message"`;
- `"connected:<provider>"`, e.g. `"connected:confluence"` — every tool
  that service offers;
- `"connected:*"` — every tool of every service the owner has connected
  (no error if they've connected none);
- `"email_send"`, `"email_list"`, `"email_read"` — the email tools, built
  from the mail account saved for the run's scope (app/tools/mail.py).

The run's owner is the user who started it (`owner_user_id`, carried in
`SwarmWorkflowInput` as a plain id). Their tokens are never put in the
workflow input: they're read and, if needed, refreshed here, inside the
activity, straight from the encrypted store. A run with no owner — one
started by an inbound webhook — can't use personal tools.
"""

import asyncio
import logging
from collections.abc import Sequence

from temporalio.exceptions import ApplicationError

from app.integrations.base import OAuthExchangeError
from app.integrations.registry import PROVIDER_CLASSES, provider_for_tool
from app.tools import ToolSpec, get_tool, registered_tool_names
from app.tools.mail import EMAIL_TOOL_NAMES

logger = logging.getLogger(__name__)

# How long an email tool waits for its audit row to be written.
AUDIT_TIMEOUT_SECONDS = 10.0

CONNECTED_PREFIX = "connected:"
# Products that ride on another provider's connection: one Atlassian
# sign-in gives Confluence and Jira (app/integrations/confluence.py).
PROVIDER_ALIASES = {"jira": "confluence", "atlassian": "confluence"}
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
            provider = PROVIDER_ALIASES.get(provider, provider)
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
    tool_names: Sequence[str],
    owner_user_id: str | None,
    org_id: str | None = None,
    run_id: str | None = None,
    agent: str | None = None,
) -> tuple[ToolSpec, ...]:
    """`org_id` is the run's scope (`org_id`, or `personal:<user>` for a
    user without an org); the email tools need it, nothing else does."""
    static = set(registered_tool_names())
    wanted, wildcard = _wanted_providers(tool_names)
    connected_tools: dict[str, ToolSpec] = {}
    if wanted or wildcard:
        connected_tools = await _connected_tools(owner_user_id, wanted, wildcard)
    email_wanted = [n for n in tool_names if n in EMAIL_TOOL_NAMES and n not in static]
    if email_wanted:
        connected_tools.update(await _email_tools(org_id, run_id, agent, email_wanted))

    resolved: dict[str, ToolSpec] = {}
    for name in tool_names:
        if name in static:
            resolved[name] = get_tool(name)
        elif name == ALL_CONNECTED:
            resolved.update(connected_tools)
        elif name.startswith(CONNECTED_PREFIX):
            asked = name[len(CONNECTED_PREFIX) :]
            provider = PROVIDER_ALIASES.get(asked, asked)
            names = [n for n in PROVIDER_CLASSES[provider].tool_names if n in connected_tools]
            # One connection can serve several products (Atlassian):
            # "connected:jira" is Jira's tools, "connected:confluence"
            # Confluence's, "connected:atlassian" all of them.
            if asked != "atlassian" and any(n.startswith(f"{asked}_") for n in names):
                names = [n for n in names if n.startswith(f"{asked}_")]
            if not names:
                raise ApplicationError(
                    f"the {asked} connection of the user who started this run gives no tools "
                    "(for Atlassian: their site may not have that product)",
                    non_retryable=True,
                )
            for tool_name in names:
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
    from app.integrations.config import refresh_integration_apps
    from app.integrations.registry import get_provider

    await refresh_integration_apps()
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
            if get_provider(provider_name).is_disabled():
                if provider_name not in wanted:
                    continue  # only reached via connected:*
                raise ApplicationError(
                    f"{provider_name} is turned off on this server by a system admin",
                    non_retryable=True,
                )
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


async def _email_tools(
    org_id: str | None, run_id: str | None, agent: str | None, wanted: list[str]
) -> dict[str, ToolSpec]:
    if not org_id:
        raise ApplicationError(
            "the email tools need the run's org (or personal scope), and this run has none",
            non_retryable=True,
        )
    from app.api import mail_accounts
    from app.api.db import get_session_factory
    from app.api.secrets import SecretsNotConfiguredError
    from app.security.audit import ACTOR_SYSTEM, record_event
    from app.tools.mail import build_email_tools

    async with get_session_factory()() as session:
        account = await mail_accounts.find_for_scope(session, org_id)
        if account is None:
            raise ApplicationError(
                "this org has no mail account saved, so it can't use the email tools; "
                "an admin can add one on the Mail page (PUT /v1/mail-account)",
                non_retryable=True,
            )
        try:
            settings = mail_accounts.to_settings(account)
        except SecretsNotConfiguredError as exc:
            raise ApplicationError(
                "the worker has no secrets key (SWARMFORGE_SECRETS_KEYS), so it can't read "
                "the saved mail password",
                non_retryable=True,
            ) from exc

    # The tools run in a worker thread; their audit rows are written on this
    # loop, the activity's, and the thread waits for them.
    loop = asyncio.get_running_loop()
    actor_id = f"run:{run_id}" if run_id else None

    def audit(outcome: str, details: dict) -> None:
        event = record_event(
            org_id=settings.org_id,
            action="email.send",
            outcome=outcome,
            actor_type=ACTOR_SYSTEM,
            actor_id=actor_id,
            resource_type="mail_account",
            resource_id=settings.account_id,
            details={"run_id": run_id, "agent": agent, **details},
        )
        try:
            asyncio.run_coroutine_threadsafe(event, loop).result(timeout=AUDIT_TIMEOUT_SECONDS)
        except Exception:  # noqa: BLE001 - the mail went (or not) either way
            logger.exception("couldn't write the email.send audit row for run %s", run_id)

    return {tool.name: tool for tool in build_email_tools(settings, audit, wanted)}
