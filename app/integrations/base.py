"""The provider abstraction every personal-connection service implements.

A provider knows four things about its service: how to send a user to
its consent screen (`authorize_url`), how to turn the code it sends back
into tokens plus "whose account is this" (`exchange_code`), how to keep
those tokens fresh (`refresh`), and which agent tools it offers once
connected (`build_tools`). Updates are optional and come in two shapes,
pick whichever the service supports: pushed events (`supports_events`,
handled by a provider-specific inbound endpoint) or a pull of recent
activity (`supports_sync`, `fetch_updates`).

Providers never touch the database or decide whose tokens to use — that
is `app/integrations/service.py`'s and `runtime.py`'s job — so a new
provider is pure HTTP against its own service.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar

from app.integrations.config import IntegrationSettings
from app.integrations.workspace import ActionResult, ItemDetail, Listing, WorkspaceSpec
from app.tools import ToolSpec

# Phase 5: what a connected-service tool declares it does (see
# app.security.tool_policy). Every one calls the service's API with the
# user's stored token; the write ones also change something there.
READ_PERMISSIONS = frozenset({"network", "credentials"})
WRITE_PERMISSIONS = READ_PERMISSIONS | {"external_write"}


class OAuthExchangeError(Exception):
    """The service refused a code exchange or token refresh, or answered
    with something we can't use."""


class ProviderNotConfiguredError(Exception):
    """The platform's OAuth client id/secret for this provider isn't set."""


@dataclass(frozen=True)
class OAuthTokens:
    access_token: str
    refresh_token: str | None = None
    expires_at: datetime | None = None
    scopes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConnectedAccount:
    """Who the user is on the service: `account_id` is the service's own
    stable id for them; `config` holds whatever non-secret detail the
    provider needs later (a Slack team id, an Atlassian cloud id)."""

    account_id: str
    account_name: str
    config: dict = field(default_factory=dict)


@dataclass(frozen=True)
class IncomingUpdate:
    """One item for a user's updates inbox. `external_id` must be stable
    for the same underlying event, so a redelivery or a repeated pull is
    stored once."""

    external_id: str
    event_type: str
    summary: str
    payload: dict = field(default_factory=dict)
    occurred_at: datetime | None = None


@dataclass(frozen=True)
class CollabTool:
    """One screen of the "Collaboration tools" area. Usually a provider
    is one tool (Slack); one connection can also serve several (one
    Atlassian sign-in gives Confluence and Jira). `connection` is the
    provider whose connection it uses; `adapter` answers the tool's
    list/read/act/home calls with that connection's token (the provider
    itself, or a helper such as app/integrations/jira.py's)."""

    id: str
    display_name: str
    provider: str
    vendor: str
    spec: WorkspaceSpec
    connection: "IntegrationProvider"
    adapter: Any


class IntegrationProvider(ABC):
    name: ClassVar[str]
    display_name: ClassVar[str]
    # Every tool name `build_tools` returns. Used to route a bare tool
    # name in a swarm's `tool_names` to the provider that offers it.
    tool_names: ClassVar[tuple[str, ...]]
    supports_events: ClassVar[bool] = False
    supports_sync: ClassVar[bool] = False
    # The service's screen in the "Collaboration tools" area
    # (app/integrations/workspace.py); None: it has none yet.
    workspace: ClassVar[WorkspaceSpec | None] = None
    # Who makes the service, for grouping on the admin and collab pages.
    vendor: ClassVar[str] = ""
    # The org a person works in changes how they sign in (Microsoft: the
    # org's tenant, or its own app): see `configured_for`.
    needs_org_settings: ClassVar[bool] = False

    def __init__(self, settings: IntegrationSettings) -> None:
        self.settings = settings

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def authorize_url(self, state: str, redirect_uri: str) -> str: ...

    @abstractmethod
    async def exchange_code(
        self, code: str, redirect_uri: str
    ) -> tuple[OAuthTokens, ConnectedAccount]: ...

    async def refresh(self, refresh_token: str) -> OAuthTokens:
        raise OAuthExchangeError(f"{self.display_name} tokens can't be refreshed")

    async def revoke(self, access_token: str) -> None:  # noqa: B027 - optional hook
        """Best-effort: tell the service the token is no longer wanted.
        Providers without a revoke endpoint leave this as a no-op."""

    @abstractmethod
    def build_tools(self, access_token: str, account: ConnectedAccount) -> list[ToolSpec]: ...

    async def fetch_updates(
        self, access_token: str, account: ConnectedAccount, since: datetime | None
    ) -> list[IncomingUpdate]:
        raise NotImplementedError(f"{self.display_name} has no pull-based updates")

    # --- the "Collaboration tools" area (only with a `workspace`) ----------

    def configured_for(
        self, org_id: str | None, org: dict, account: ConnectedAccount | None = None
    ) -> "IntegrationProvider":
        """This provider as a person of `org_id` uses it (`org`: that org's
        collaboration settings; `account`: their saved connection, for a
        refresh). Most providers are the same for everyone."""
        return self

    def collab_tools(self) -> list[CollabTool]:
        """The screens this provider's connection gives the user."""
        if self.workspace is None:
            return []
        return [
            CollabTool(
                self.name,
                self.display_name,
                self.name,
                self.vendor or self.display_name,
                self.workspace,
                self,
                self,
            )
        ]

    # A person may connect with their own API token instead of OAuth.
    supports_token = False

    async def connect_with_token(
        self, site: str, email: str, api_token: str
    ) -> tuple[OAuthTokens, ConnectedAccount]:
        raise NotImplementedError(f"{self.display_name} can't be connected with a token")

    def unavailable_reason(self, tool_id: str, account: ConnectedAccount) -> str | None:
        """Why a collaboration tool isn't on this connection, when it isn't."""
        return None

    def tool_available(self, tool_id: str, account: ConnectedAccount) -> bool:
        """Whether this connection reaches `tool_id` (an Atlassian account
        may have Confluence and no Jira)."""
        return True

    async def list_items(
        self,
        access_token: str,
        account: ConnectedAccount,
        collection: str,
        parent: str | None,
        query: str | None,
        cursor: str | None,
    ) -> Listing:
        raise NotImplementedError(f"{self.display_name} has no collaboration area")

    async def get_item(
        self, access_token: str, account: ConnectedAccount, kind: str, item_id: str
    ) -> ItemDetail:
        raise NotImplementedError(f"{self.display_name} has no collaboration area")

    async def run_action(
        self,
        access_token: str,
        account: ConnectedAccount,
        action: str,
        target: str | None,
        values: dict,
    ) -> ActionResult:
        raise NotImplementedError(f"{self.display_name} has no collaboration area")

    def update_target(self, event_type: str, payload: dict) -> tuple[str, str, str] | None:
        """Where an update in the inbox leads in the collab area:
        `(tool, item kind, item id)`, or None."""
        return None

    async def home_url(self, access_token: str, account: ConnectedAccount) -> str | None:
        """The user's own place in the service ("Open my personal area")."""
        return None

    def is_disabled(self) -> bool:
        """Turned off for everyone by a system admin."""
        return self.name in self.settings.disabled_providers

    def is_available(self) -> bool:
        return self.is_configured() and not self.is_disabled()

    def _require_configured(self) -> None:
        if self.is_disabled():
            raise ProviderNotConfiguredError(
                f"{self.display_name} is turned off on this server by a system admin"
            )
        if not self.is_configured():
            raise ProviderNotConfiguredError(
                f"{self.display_name} isn't configured on this server (its OAuth client "
                "id/secret are not set)"
            )


def truncate(text: str, limit: int = 8000) -> str:
    """Tool results go back into a model's context; keep them bounded."""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated, {len(text) - limit} more characters]"
