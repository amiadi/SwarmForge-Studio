"""Request/response models for the personal-connections API. Tokens never
appear in any of them."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ProviderRead(BaseModel):
    name: str
    display_name: str
    configured: bool
    supports_events: bool
    supports_sync: bool
    tools: list[str]
    connected: bool = False
    # The person can connect with their own API token instead of OAuth.
    token_connect: bool = False


class ConnectStart(BaseModel):
    # Where to send the browser once the service redirects back; must be
    # on an origin in SWARMFORGE_INTEGRATION_REDIRECT_ALLOWLIST. Omit it
    # and the callback answers with JSON instead of redirecting.
    redirect_after: str | None = None


class ConnectConfirm(BaseModel):
    confirm_token: str


class TokenConnect(BaseModel):
    """A personal API token (Atlassian: id.atlassian.com), for the
    person's own account."""

    model_config = ConfigDict(extra="forbid")

    site: str = Field(min_length=1, max_length=300)
    email: str = Field(min_length=3, max_length=320)
    api_token: str = Field(min_length=1, max_length=1000, repr=False)


class ConnectStarted(BaseModel):
    provider: str
    authorize_url: str
    expires_at: datetime


class UserConnectionRead(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    provider: str
    account_id: str
    account_name: str
    scopes: list[str]
    config: dict
    expires_at: datetime | None
    last_synced_at: datetime | None
    created_at: datetime
    updated_at: datetime


class IntegrationUpdateRead(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    connection_id: str
    provider: str
    event_type: str
    summary: str
    payload: dict
    occurred_at: datetime | None
    received_at: datetime


class SyncResult(BaseModel):
    new_updates: int
