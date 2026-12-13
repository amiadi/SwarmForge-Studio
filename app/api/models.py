"""ORM models for the API's metadata store (swarm definitions and runs).

A run's agents are stored as plain JSON (name/model/system_prompt/
tool_names/max_tool_rounds/router_name — the same shape as
`app.durable.workflows.SwarmAgentConfig`), not a foreign-keyed table: they
only exist to be replayed into a `SwarmWorkflowInput`, and there's no
query this app needs to run against individual agent fields.

`org_id` (Phase 3) is a Zitadel organization id, not a foreign key into
any table of ours — Zitadel is the source of truth for which
organizations and users exist. Every query in `app.api.service` filters
by it; that's this app's entire tenant-isolation mechanism; see
`app/api/auth.py`.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.api.db import Base


def _uuid_str() -> str:
    return str(uuid.uuid4())


class RunStatus(str, enum.Enum):
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"


class SwarmDefinition(Base):
    __tablename__ = "swarm_definitions"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_swarm_org_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255), index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, default=None)
    agents: Mapped[list[dict]] = mapped_column(JSON)
    max_steps: Mapped[int] = mapped_column(Integer, default=50)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    runs: Mapped[list["Run"]] = relationship(back_populates="swarm", cascade="all, delete-orphan")


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255), index=True)
    swarm_id: Mapped[str] = mapped_column(ForeignKey("swarm_definitions.id"))
    task: Mapped[str] = mapped_column(Text)
    status: Mapped[RunStatus] = mapped_column(Enum(RunStatus), default=RunStatus.pending)
    temporal_workflow_id: Mapped[str | None] = mapped_column(String(255), default=None)
    result: Mapped[str | None] = mapped_column(Text, default=None)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    swarm: Mapped[SwarmDefinition] = relationship(back_populates="runs")


class ConnectionKind(str, enum.Enum):
    github = "github"
    slack = "slack"
    webhook_outbound = "webhook_outbound"
    webhook_inbound = "webhook_inbound"


class Connection(Base):
    """One org's configuration for one external integration (Phase 4).

    Unlike an LLM run credential (see this module's docstring and
    app/providers), a connector credential — a GitHub token, a Slack bot
    token — has no per-request caller to supply it fresh: the platform
    itself uses it later, unattended, to react to a webhook or post a
    message. It has to be stored somewhere, so `encrypted_secret` holds
    it encrypted at rest (app/api/secrets.py) rather than in plaintext.

    `config` holds whatever about this connection isn't secret (which
    repo, which Slack channel, the outbound callback URL) and its shape
    depends on `kind`. `encrypted_secret`, once decrypted, is always a
    JSON object too — `{"token": ...}` for github, `{"bot_token": ...,
    "signing_secret": ...}` for slack — so callers decrypt-then-parse the
    same way regardless of kind.

    `token_hash` is only set for `kind="webhook_inbound"`: a sha256 of
    the bearer token an external system presents to trigger a run. It's
    a one-way hash, not `encrypted_secret`, because this needs to be
    *looked up* by the incoming token, not decrypted — the raw token is
    shown to the org once, at creation, and never again.
    """

    __tablename__ = "connections"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255), index=True)
    kind: Mapped[ConnectionKind] = mapped_column(Enum(ConnectionKind))
    name: Mapped[str] = mapped_column(String(200))
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    encrypted_secret: Mapped[str | None] = mapped_column(Text, default=None)
    token_hash: Mapped[str | None] = mapped_column(String(64), index=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
