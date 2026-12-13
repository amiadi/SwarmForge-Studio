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


def get_settings() -> Settings:
    return Settings()
