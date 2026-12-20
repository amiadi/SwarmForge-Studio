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
}
# How often a process reads the admin's values again, so a change made
# through another API replica takes effect without a restart.
APP_REFRESH_SECONDS = 30


class IntegrationSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SWARMFORGE_")

    # The API's externally reachable base URL. Each provider's OAuth
    # redirect URI is `{public_base_url}/v1/integrations/{provider}/callback`
    # and must be registered, exactly, in that provider's app settings.
    public_base_url: str = "http://localhost:8000"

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

    # Services turned off for everyone. A system admin sets this in the
    # admin area; SWARMFORGE_DISABLED_PROVIDERS='["slack"]' also works.
    disabled_providers: list[str] = []

    def redirect_uri(self, provider: str) -> str:
        return f"{self.public_base_url.rstrip('/')}/v1/integrations/{provider}/callback"


_app_values: dict[str, Any] = {}
_app_disabled: list[str] = []
_app_loaded_at: float | None = None


def get_integration_settings() -> IntegrationSettings:
    """The environment's settings, with what a system admin set in the
    admin area on top (as last read by `refresh_integration_apps`)."""
    settings = IntegrationSettings()
    if _app_values or _app_disabled:
        disabled = sorted({*settings.disabled_providers, *_app_disabled})
        settings = settings.model_copy(update={**_app_values, "disabled_providers": disabled})
    return settings


def environment_settings() -> IntegrationSettings:
    """The environment's settings alone, without the admin's values."""
    return IntegrationSettings()


async def refresh_integration_apps(force: bool = False) -> None:
    """Reads the admin's values from the database, at most every
    APP_REFRESH_SECONDS unless `force`. If the database can't be read,
    the last values read stay in use."""
    global _app_values, _app_disabled, _app_loaded_at
    now = time.monotonic()
    if not force and _app_loaded_at is not None and now - _app_loaded_at < APP_REFRESH_SECONDS:
        return
    from sqlalchemy import select

    from app.api.db import get_session_factory
    from app.api.secrets import decrypt_secret
    from app.integrations.models import IntegrationApp

    try:
        async with get_session_factory()() as session:
            rows = (await session.scalars(select(IntegrationApp))).all()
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
        if row.encrypted_secrets:
            try:
                stored = json.loads(decrypt_secret(row.encrypted_secrets))
            except ValueError:
                logger.error("the %s app's stored secrets can't be decrypted", row.provider)
                continue
            for name in ("client_secret", "signing_secret"):
                if stored.get(name) and name in fields:
                    values[fields[name]] = stored[name]
    _app_values, _app_disabled, _app_loaded_at = values, disabled, now


def forget_integration_apps() -> None:
    """For tests: drop the values read, as if no admin had set any."""
    global _app_values, _app_disabled, _app_loaded_at
    _app_values, _app_disabled, _app_loaded_at = {}, [], None
