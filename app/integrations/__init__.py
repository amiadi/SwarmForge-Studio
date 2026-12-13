"""Personal connections to third-party services (Phase 8).

Every signed-in user — whether or not their account holds any role in an
organization — can link their *own* Slack, Confluence, ... account
through a standard OAuth "Connect to X" flow. From then on that service's
tools are available to swarm runs the user starts, acting as the user,
and updates from the service (inbound events, or a pull for services
that can't push) land in the user's own updates inbox.

This is deliberately separate from Phase 4's org-level `Connection`
(app/api/models.py): that one is an org's shared integration (a bot
token configured by an admin); this one belongs to one person and is
keyed by their Zitadel user id (`sub`), not by an org.

Adding a provider means writing one `IntegrationProvider` subclass (see
`app/integrations/base.py`) and listing it in
`app/integrations/registry.py` — the API, the token storage/refresh, the
tool resolution and the updates inbox are all provider-agnostic.
"""

from app.integrations.base import (
    ConnectedAccount,
    IncomingUpdate,
    IntegrationProvider,
    OAuthExchangeError,
    OAuthTokens,
)
from app.integrations.registry import all_providers, get_provider

__all__ = [
    "ConnectedAccount",
    "IncomingUpdate",
    "IntegrationProvider",
    "OAuthExchangeError",
    "OAuthTokens",
    "all_providers",
    "get_provider",
]
