"""Settings for the API/SaaS layer (Phase 2), read from the environment.

Everything here is infrastructure config (where Postgres and Temporal
are) — never a credential for calling an LLM. BYOK/BYOS/local-model
credentials always come from the caller, per request (see
`app/providers/base.py`'s `LLMProvider` docstring); the API never reads
one from the environment or stores one.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SWARMFORGE_")

    database_url: str = "postgresql+asyncpg://swarmforge:swarmforge@localhost:5433/swarmforge"
    temporal_address: str = "localhost:7233"


def get_settings() -> Settings:
    return Settings()
