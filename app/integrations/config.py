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

from pydantic_settings import BaseSettings, SettingsConfigDict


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

    def redirect_uri(self, provider: str) -> str:
        return f"{self.public_base_url.rstrip('/')}/v1/integrations/{provider}/callback"


def get_integration_settings() -> IntegrationSettings:
    return IntegrationSettings()
