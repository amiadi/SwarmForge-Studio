"""Settings for personal service connections (Phase 8).

Kept apart from `app/api/config.py`'s `Settings` on purpose (same
`SWARMFORGE_` env prefix, so it reads the same environment): it keeps
this feature's knobs in one place and out of the shared settings class.

The OAuth client id/secret pairs are the *platform's* own OAuth app
registrations (one Slack app, one Atlassian OAuth 2.0 (3LO) app), not a
user's credential: each user still authorizes their own account through
them. A provider whose client id/secret isn't set is listed as not
configured, and its "connect" endpoint answers 503.
"""

import json
import logging
import time
from typing import Any

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

# Which settings fields hold each service's app, for the values a system
# admin sets in the admin area (table `integration_apps`).
APP_FIELDS: dict[str, dict[str, str]] = {
    "slack": {
        "client_id": "slack_client_id",
        "client_secret": "slack_client_secret",
        "signing_secret": "slack_signing_secret",
    },
    "confluence": {
        "client_id": "atlassian_client_id",
        "client_secret": "atlassian_client_secret",
    },
    "bitbucket": {
        "client_id": "bitbucket_client_id",
        "client_secret": "bitbucket_client_secret",
    },
    "microsoft365": {
        "client_id": "microsoft_client_id",
        "client_secret": "microsoft_client_secret",
    },
}
# The Atlassian products one Atlassian sign-in can cover. Atlassian keeps
# one grant per app and person, and a new consent replaces the old one,
# so the sign-in asks for every chosen product's permissions at once.
ATLASSIAN_PRODUCTS = ("confluence", "jira", "jsm")
# How often a process reads the admin's values again, so a change made
# through another API replica takes effect without a restart.
APP_REFRESH_SECONDS = 30
# The API's address when nothing says otherwise: right for a developer's
# own machine only. The installer sets the real one
# (SWARMFORGE_PUBLIC_BASE_URL); a system admin can set it in the admin
# area too (table `integration_settings`).
DEFAULT_PUBLIC_BASE_URL = "http://localhost:8000"


class IntegrationSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SWARMFORGE_")

    # The API's externally reachable base URL. Each provider's OAuth
    # redirect URI is `{public_base_url}/v1/integrations/{provider}/callback`
    # and must be registered, exactly, in that provider's app settings.
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL

    # Where the browser may be sent back to after a connect finishes (a
    # frontend page). A `redirect_after` that doesn't start with one of
    # these origins is refused, so the callback can't be used as an open
    # redirect. JSON list in the environment, e.g.
    # SWARMFORGE_INTEGRATION_REDIRECT_ALLOWLIST='["https://app.example.com"]'.
    # The API's own origin (public_base_url, where the web interface
    # lives) is always allowed.
    integration_redirect_allowlist: list[str] = []

    oauth_state_ttl_seconds: int = 600

    slack_client_id: str | None = None
    slack_client_secret: str | None = None
    # The Slack app's signing secret, for its Events API endpoint
    # (`POST /v1/integrations/slack/events`) — where per-user updates
    # arrive from.
    slack_signing_secret: str | None = None

    atlassian_client_id: str | None = None
    atlassian_client_secret: str | None = None
    # Which Atlassian products the Atlassian sign-in asks for (the app in
    # Atlassian's developer console must have each one's permissions).
    # Confluence alone by default, as before Jira was added; a system
    # admin picks more on the Integrations page.
    atlassian_products: list[str] = ["confluence"]

    # Bitbucket Cloud: an OAuth consumer in a Bitbucket workspace's
    # settings (Bitbucket doesn't use Atlassian's developer console).
    bitbucket_client_id: str | None = None
    bitbucket_client_secret: str | None = None

    # Microsoft 365: the system's Entra app, for personal and work
    # accounts (an org can use its own app instead, from its settings).
    microsoft_client_id: str | None = None
    microsoft_client_secret: str | None = None

    # The "Collaboration tools" area's live stream (GET /v1/me/collab/stream):
    # how often it looks for new updates in the database, and how often it
    # asks services that can't push (Confluence) for recent activity.
    collab_stream_poll_seconds: float = 3.0
    collab_sync_seconds: float = 60.0
    collab_stream_heartbeat_seconds: float = 15.0

    # Services turned off for everyone. A system admin sets this in the
    # admin area; SWARMFORGE_DISABLED_PROVIDERS='["slack"]' also works.
    disabled_providers: list[str] = []

    @field_validator("atlassian_products")
    @classmethod
    def _products(cls, value: list[str]) -> list[str]:
        return [p for p in ATLASSIAN_PRODUCTS if p in value]

    @field_validator("public_base_url", mode="before")
    @classmethod
    def _base_url(cls, value: object) -> object:
        # An empty value (an env file that leaves it out) means "not set".
        if isinstance(value, str):
            value = value.strip().rstrip("/")
            return value or DEFAULT_PUBLIC_BASE_URL
        return value

    def redirect_uri(self, provider: str) -> str:
        return f"{self.public_base_url.rstrip('/')}/v1/integrations/{provider}/callback"


_app_values: dict[str, Any] = {}
_app_disabled: list[str] = []
# The system's address and extra return addresses, as a system admin set
# them (table `integration_settings`).
_address: dict[str, Any] = {}
_app_loaded_at: float | None = None


def get_integration_settings() -> IntegrationSettings:
    """The environment's settings, with what a system admin set in the
    admin area on top (as last read by `refresh_integration_apps`)."""
    settings = IntegrationSettings()
    update: dict[str, Any] = {}
    if _app_values or _app_disabled:
        disabled = sorted({*settings.disabled_providers, *_app_disabled})
        update = {**_app_values, "disabled_providers": disabled}
    if _address.get("public_base_url"):
        update["public_base_url"] = _address["public_base_url"]
    if _address.get("return_origins"):
        # Added to the environment's list, never instead of it.
        update["integration_redirect_allowlist"] = [
            *settings.integration_redirect_allowlist,
            *(
                origin
                for origin in _address["return_origins"]
                if origin not in settings.integration_redirect_allowlist
            ),
        ]
    if update:
        settings = settings.model_copy(update=update)
    return settings


def admin_address() -> dict[str, Any]:
    """What a system admin set for the system's address (as last read)."""
    return dict(_address)


def environment_settings() -> IntegrationSettings:
    """The environment's settings alone, without the admin's values."""
    return IntegrationSettings()


async def refresh_integration_apps(force: bool = False) -> None:
    """Reads the admin's values from the database, at most every
    APP_REFRESH_SECONDS unless `force`. If the database can't be read,
    the last values read stay in use."""
    global _app_values, _app_disabled, _address, _app_loaded_at
    now = time.monotonic()
    if not force and _app_loaded_at is not None and now - _app_loaded_at < APP_REFRESH_SECONDS:
        return
    from sqlalchemy import select

    from app.api.db import get_session_factory
    from app.api.secrets import decrypt_secret
    from app.integrations.models import IntegrationApp, IntegrationSettingsRow

    try:
        async with get_session_factory()() as session:
            rows = (await session.scalars(select(IntegrationApp))).all()
            address_row = await session.get(IntegrationSettingsRow, 1)
    except Exception:  # noqa: BLE001 - keep serving with what we had
        logger.warning("couldn't read the integration apps; keeping the last values read")
        _app_loaded_at = now
        return
    values: dict[str, Any] = {}
    disabled: list[str] = []
    for row in rows:
        fields = APP_FIELDS.get(row.provider)
        if fields is None:
            continue
        if not row.enabled:
            disabled.append(row.provider)
        if row.client_id:
            values[fields["client_id"]] = row.client_id
        products = (row.options or {}).get("products") if row.provider == "confluence" else None
        if isinstance(products, list):
            values["atlassian_products"] = [p for p in products if p in ATLASSIAN_PRODUCTS]
        if row.encrypted_secrets:
            try:
                stored = json.loads(decrypt_secret(row.encrypted_secrets))
            except ValueError:
                logger.error("the %s app's stored secrets can't be decrypted", row.provider)
                continue
            for name in ("client_secret", "signing_secret"):
                if stored.get(name) and name in fields:
                    values[fields[name]] = stored[name]
    address: dict[str, Any] = {}
    if address_row is not None:
        address = {
            "public_base_url": address_row.public_base_url,
            "return_origins": list(address_row.return_origins or []),
            "updated_by": address_row.updated_by,
            "updated_at": address_row.updated_at,
        }
    _app_values, _app_disabled, _address, _app_loaded_at = values, disabled, address, now


def forget_integration_apps() -> None:
    """For tests: drop the values read, as if no admin had set any."""
    global _app_values, _app_disabled, _address, _app_loaded_at
    _app_values, _app_disabled, _address, _app_loaded_at = {}, [], {}, None
