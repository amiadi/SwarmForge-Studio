"""Settings for the API/SaaS layer (Phase 2), read from the environment.

Everything here is infrastructure config (where Postgres and Temporal
are) — never a credential for calling an LLM. BYOK/BYOS/local-model
credentials always come from the caller, per request (see
`app/providers/base.py`'s `LLMProvider` docstring); the API never reads
one from the environment or stores one.
"""

from urllib.parse import urlsplit

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SWARMFORGE_")

    database_url: str = "postgresql+asyncpg://swarmforge:swarmforge@localhost:5433/swarmforge"
    temporal_address: str = "localhost:7233"

    # Phase 3: self-hosted Zitadel is the OIDC issuer. `zitadel_issuer` is
    # its base URL (e.g. http://localhost:8081) and must match the `iss`
    # claim on Zitadel's tokens exactly — Zitadel is multi-tenant and
    # resolves which instance is being asked for from the request's own
    # Host header, not the URL, so the issuer is also the Host header
    # every request (including the JWKS fetch below) must carry.
    #
    # `zitadel_jwks_url` overrides *where* the JWKS is fetched from
    # without changing that required Host header — needed in Docker
    # Compose, where "localhost" (the issuer seen by browsers/API
    # clients) means something different from inside the api container
    # than it does on the host, so the JWKS has to be fetched from the
    # zitadel service's own docker-network address instead. Tests set
    # this too, to serve their own fake JWKS.
    zitadel_issuer: str = "http://localhost:8081"
    zitadel_jwks_url: str | None = None
    zitadel_audience: str | None = None

    # Phase 4: connector credentials (a GitHub token, a Slack bot token,
    # ...) are different from an LLM run credential — nothing calls them
    # per-request on a caller's behalf; the platform holds them to act as
    # that org's integration in the background (reacting to a webhook,
    # posting to Slack later). They're genuinely stored, encrypted at
    # rest with this key, unlike LLM credentials (see this file's
    # docstring) which are never stored at all. Generate with
    # `Fernet.generate_key()`; losing it makes every stored connector
    # credential unrecoverable, so back it up like any other secret.
    secrets_key: str | None = None

    # The one org — created once via deploy/seed_admin_org.py for the
    # person named in SWARMFORGE_UNLIMITED_ORG_USER_EMAIL below — that
    # gets the platform's own keys for the free-tier connectors
    # (Qwen/GLM/OpenRouter) instead of needing to bring its own. Every
    # other org must BYOK for those providers the same as any other
    # vendor (see app/providers). Unset means no org gets platform keys.
    unlimited_org_id: str | None = None
    platform_api_keys: dict[str, str] = {}

    # Requests per minute (token bucket, so short bursts up to this many
    # are fine) per org for authenticated /v1/* calls, and per endpoint
    # for inbound webhooks — see app/api/ratelimit.py. 0 turns one off.
    api_rate_limit_per_minute: int = 300
    webhook_rate_limit_per_minute: int = 60

    # GET /v1/runs/{id}/events (Server-Sent Events): how often an open
    # stream re-checks the run against Temporal, and how long it can go
    # without an event before sending a keep-alive comment so proxies
    # and load balancers don't close an idle connection.
    run_events_poll_seconds: float = 2.0
    run_events_heartbeat_seconds: float = 15.0

    def jwks_url(self) -> str:
        return self.zitadel_jwks_url or f"{self.zitadel_issuer}/oauth/v2/keys"

    def jwks_host_header(self) -> str | None:
        """The Host header to send when fetching the JWKS — only needed
        (non-None) when `zitadel_jwks_url` points somewhere other than
        `zitadel_issuer` itself, e.g. an internal docker-network address.
        """
        if self.zitadel_jwks_url is None:
            return None
        return urlsplit(self.zitadel_issuer).netloc

    def platform_api_key_for(self, org_id: str, provider: str) -> str | None:
        """Returns the platform's own key for `provider` (e.g.
        "qwencloud", "zai", "openrouter") if `org_id` is the designated
        unlimited org and a key for that provider is configured — else
        None, meaning the caller must bring their own.
        """
        if not self.unlimited_org_id or org_id != self.unlimited_org_id:
            return None
        return self.platform_api_keys.get(provider)


def get_settings() -> Settings:
    return Settings()
