"""Tables for personal service connections (Phase 8, migration 0004).

All three are keyed by `user_id` — the Zitadel `sub` of the person who
connected — not by org: a personal connection follows its owner whatever
org (if any) they're working in. `org_id` on `UserConnection` only
records which org the user was signed in to when they connected.
"""

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.api.db import Base


def _uuid_str() -> str:
    return str(uuid.uuid4())


class UserConnection(Base):
    """One user's link to one service. Reconnecting the same service
    replaces the stored tokens rather than adding a second row.

    `encrypted_tokens` is `{"access_token", "refresh_token"}` as JSON,
    encrypted with `SWARMFORGE_SECRETS_KEY` (app/api/secrets.py) — the
    same at-rest rule as Phase 4's org connections, for the same reason:
    the platform uses it later, unattended, when the user's run calls a
    tool.
    """

    __tablename__ = "user_connections"
    __table_args__ = (UniqueConstraint("user_id", "provider", name="uq_user_connection_provider"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    org_id: Mapped[str | None] = mapped_column(String(255), default=None)
    provider: Mapped[str] = mapped_column(String(50))
    account_id: Mapped[str] = mapped_column(String(255), index=True)
    account_name: Mapped[str] = mapped_column(String(255))
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    encrypted_tokens: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OAuthState(Base):
    """A pending "Connect to X": the random `state` sent to the provider
    ties its redirect back to the user who started it. Only a sha256 of
    the state is stored; a row is single-use and short-lived.

    After the service redirects back, the exchanged tokens wait here
    (`pending_result`, encrypted) under a second one-time token
    (`confirm_hash`) until the starting user confirms — see
    `app.integrations.service.hold_for_confirmation` for why."""

    __tablename__ = "oauth_states"

    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(255))
    org_id: Mapped[str | None] = mapped_column(String(255), default=None)
    provider: Mapped[str] = mapped_column(String(50))
    redirect_after: Mapped[str | None] = mapped_column(Text, default=None)
    confirm_hash: Mapped[str | None] = mapped_column(String(64), index=True, default=None)
    pending_result: Mapped[str | None] = mapped_column(Text, default=None)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class IntegrationUpdate(Base):
    """One item in a user's updates inbox, from a pushed event or a pull."""

    __tablename__ = "integration_updates"
    __table_args__ = (
        UniqueConstraint("connection_id", "external_id", name="uq_integration_update_external"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    user_id: Mapped[str] = mapped_column(String(255), index=True)
    connection_id: Mapped[str] = mapped_column(
        ForeignKey("user_connections.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(50))
    external_id: Mapped[str] = mapped_column(String(255))
    event_type: Mapped[str] = mapped_column(String(100))
    summary: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class IntegrationApp(Base):
    """The platform's own OAuth app for one service, as a system admin set
    it in the admin area (migration 0018). It wins over the environment
    variables (app/integrations/config.py); with no row the environment
    is used. `enabled` False turns the service off for everyone: it
    can't be connected and its tools don't load, though people's saved
    connections stay.

    `encrypted_secrets` is `{"client_secret", "signing_secret"}` as JSON,
    encrypted with the secrets key like every other stored secret.
    """

    __tablename__ = "integration_apps"

    provider: Mapped[str] = mapped_column(String(50), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    client_id: Mapped[str | None] = mapped_column(String(255), default=None)
    # Choices beyond the id and secrets (migration 0021), e.g. which
    # Atlassian products the one Atlassian sign-in asks for.
    options: Mapped[dict | None] = mapped_column(JSON, default=None)
    encrypted_secrets: Mapped[str | None] = mapped_column(Text, default=None)
    updated_by: Mapped[str | None] = mapped_column(String(255), default=None)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class IntegrationSettingsRow(Base):
    """The system's own address for connecting services, as a system admin
    set it in the admin area (migration 0020): one row, id 1.

    `public_base_url` wins over SWARMFORGE_PUBLIC_BASE_URL: each service's
    redirect address is `{it}/v1/integrations/{provider}/callback`, and
    the browser may come back to it after a connect. `return_origins`
    adds other addresses the browser may come back to (a web interface
    served from another address) to SWARMFORGE_INTEGRATION_REDIRECT_ALLOWLIST.
    """

    __tablename__ = "integration_settings"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    public_base_url: Mapped[str | None] = mapped_column(String(500), default=None)
    return_origins: Mapped[list[str] | None] = mapped_column(JSON, default=None)
    updated_by: Mapped[str | None] = mapped_column(String(255), default=None)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OrgCollabSettings(Base):
    """An org admin's choices for the collaboration tools their members
    connect (migration 0021): `settings` is JSON, e.g.
    `{"disabled_tools": ["slack"], "atlassian_sites": ["https://acme.atlassian.net"]}`."""

    __tablename__ = "org_collab_settings"

    org_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_by: Mapped[str | None] = mapped_column(String(255), default=None)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
