"""Tables added in Phase 5 (migration 0005).

`AuditEvent` is the audit log: one row per security-relevant action,
never updated or deleted by the app (and, on Postgres, refused by a
database trigger if anything tries). Each org's events form a numbered
hash chain — `seq` counts up from 1 per org and `hash` covers the event's
own fields plus the previous event's `hash` — so an edited, removed or
reordered row in the middle of the chain is detectable after the fact
(`app.security.audit.verify_chain`).

`OrgToolPolicy` holds one org's rules for which tools its swarms may use
(`app.security.tool_policy.ToolPolicy`, stored as JSON).
"""

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.api.db import Base

GENESIS_HASH = "0" * 64


def _uuid_str() -> str:
    return str(uuid.uuid4())


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        UniqueConstraint("org_id", "seq", name="uq_audit_events_org_seq"),
        Index("ix_audit_events_org_created", "org_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255))
    seq: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # "user" (a signed-in person), "webhook" (an external system using a
    # connection's credential), or "system" (the platform itself).
    actor_type: Mapped[str] = mapped_column(String(20))
    actor_id: Mapped[str | None] = mapped_column(String(255), index=True, default=None)
    action: Mapped[str] = mapped_column(String(100), index=True)
    # "success", "denied" (refused for lack of permission or a bad
    # signature), or "failure" (allowed but didn't work).
    outcome: Mapped[str] = mapped_column(String(20))
    resource_type: Mapped[str | None] = mapped_column(String(50), default=None)
    resource_id: Mapped[str | None] = mapped_column(String(255), default=None)
    ip_address: Mapped[str | None] = mapped_column(String(64), default=None)
    user_agent: Mapped[str | None] = mapped_column(String(300), default=None)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class OrgToolPolicy(Base):
    __tablename__ = "org_tool_policies"

    org_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    policy: Mapped[dict] = mapped_column(JSON)
    updated_by: Mapped[str | None] = mapped_column(Text, default=None)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
