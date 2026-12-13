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
