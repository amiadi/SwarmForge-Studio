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

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.api.db import Base


def _uuid_str() -> str:
    return str(uuid.uuid4())


class RunStatus(str, enum.Enum):
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    # Stopped by a person (POST /v1/runs/{id}/cancel), or its workflow was
    # cancelled in Temporal (migration 0009).
    cancelled = "cancelled"


class Team(Base):
    """A named group of people in an org (migration 0013): a way to give
    many people access at once. A team adds no power of its own; what
    its members may do with a swarm comes from grants and from owning
    it. See app/api/teams.py and app/api/access.py.
    """

    __tablename__ = "teams"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_team_org_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255), index=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text, default=None)
    created_by: Mapped[str | None] = mapped_column(String(255), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    members: Mapped[list["TeamMember"]] = relationship(
        back_populates="team", cascade="all, delete-orphan"
    )


class TeamMember(Base):
    """One person in a team. A maintainer manages the team's members and
    owns the swarms the team owns (within their org role)."""

    __tablename__ = "team_members"

    team_id: Mapped[str] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(String(255), primary_key=True, index=True)
    maintainer: Mapped[bool] = mapped_column(Boolean, default=False)
    added_by: Mapped[str | None] = mapped_column(String(255), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    team: Mapped[Team] = relationship(back_populates="members")


class ResourceGrant(Base):
    """Access to one resource given to a person, a team or the whole org
    (migration 0013). Only swarms for now (`resource_type` "swarm"); the
    same table will hold "use" grants for keys and connections later.

    `level` is view < run < edit < own (app/api/access.py). A grant
    never lifts anyone above their org role's ceiling. `expires_at`,
    when set, ends it by itself. One grant per resource and principal.
    """

    __tablename__ = "resource_grants"
    __table_args__ = (
        UniqueConstraint(
            "resource_type",
            "resource_id",
            "principal_type",
            "principal_id",
            name="uq_resource_grant_principal",
        ),
        Index("ix_resource_grants_resource", "resource_type", "resource_id"),
        Index("ix_resource_grants_principal", "org_id", "principal_type", "principal_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255))
    resource_type: Mapped[str] = mapped_column(String(32))
    resource_id: Mapped[str] = mapped_column(String(36))
    # "user" (a Zitadel user id), "team" (a team id) or "org" (the org
    # id itself: everyone in it).
    principal_type: Mapped[str] = mapped_column(String(16))
    principal_id: Mapped[str] = mapped_column(String(255))
    level: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    reason: Mapped[str | None] = mapped_column(Text, default=None)
    granted_by: Mapped[str | None] = mapped_column(String(255), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SwarmDefinition(Base):
    __tablename__ = "swarm_definitions"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_swarm_org_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255), index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, default=None)
    agents: Mapped[list[dict]] = mapped_column(JSON)
    max_steps: Mapped[int] = mapped_column(Integer, default=50)
    # How long one agent turn, all its model and tool calls, may take
    # (migration 0022). At most Settings.max_turn_timeout_seconds.
    turn_timeout_seconds: Mapped[int] = mapped_column(Integer, default=300)
    # Goes up by one on every edit (migration 0008), so a client can make
    # an edit conditional on the version it last read (If-Match), and a
    # run records which version of the swarm it ran (`Run.swarm_version`).
    version: Mapped[int] = mapped_column(Integer, default=1)
    # Who may use it (migration 0013, app/api/access.py). `visibility`
    # is "private" (the owner team and explicit grants), "org" (everyone
    # in the org at `org_level`, plus grants) or "restricted" (explicit
    # grants only, even for org admins). `org_level` is a swarm level
    # (view, run, edit) or "by_role", which is how every swarm worked
    # before teams: viewers see it, editors change and run it.
    # `sponsor_id` is the person accountable for it (a Zitadel user id);
    # `owner_team_id` the team that looks after it.
    visibility: Mapped[str] = mapped_column(String(16), default="private")
    org_level: Mapped[str] = mapped_column(String(16), default="view")
    owner_team_id: Mapped[str | None] = mapped_column(
        ForeignKey("teams.id", ondelete="SET NULL"), default=None
    )
    sponsor_id: Mapped[str | None] = mapped_column(String(255), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    runs: Mapped[list["Run"]] = relationship(back_populates="swarm", cascade="all, delete-orphan")
    schedules: Mapped[list["Schedule"]] = relationship(
        back_populates="swarm", cascade="all, delete-orphan"
    )


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (Index("ix_runs_org_id_created_at", "org_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255), index=True)
    swarm_id: Mapped[str] = mapped_column(ForeignKey("swarm_definitions.id"))
    task: Mapped[str] = mapped_column(Text)
    status: Mapped[RunStatus] = mapped_column(Enum(RunStatus), default=RunStatus.pending)
    temporal_workflow_id: Mapped[str | None] = mapped_column(String(255), default=None)
    result: Mapped[str | None] = mapped_column(Text, default=None)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    # Which saved model credential the run used (migration 0006), when it
    # used one — an id, never the key. Not a foreign key: deleting a
    # saved credential mustn't delete or block the history of runs.
    credential_id: Mapped[str | None] = mapped_column(String(36), default=None)
    # The swarm's version when the run started (migration 0008). A run
    # keeps the agents it started with even if the swarm is edited while
    # it runs; the next run uses the edit.
    swarm_version: Mapped[int | None] = mapped_column(Integer, default=None)
    # Who started it (migration 0009): a Zitadel user id, or None for a
    # run started by an inbound webhook or before this column existed.
    started_by: Mapped[str | None] = mapped_column(String(255), default=None)
    # "api" (a person, in the web interface or with a token), "webhook",
    # "github", "slack", or "schedule" (migration 0010).
    trigger: Mapped[str | None] = mapped_column(String(40), default=None)
    # The schedule that started it (migration 0010), when one did. Not a
    # foreign key: deleting a schedule keeps the runs it started.
    schedule_id: Mapped[str | None] = mapped_column(String(36), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    swarm: Mapped[SwarmDefinition] = relationship(back_populates="runs")


class Schedule(Base):
    """When a swarm runs by itself (migration 0010): a task, which saved
    model credential to use, and when.

    The schedule itself lives in Temporal (a Temporal Schedule with the
    id `swarmforge-schedule-<id>`, app/api/schedules.py); this row is
    the source of truth Temporal's copy is rebuilt from, and what the
    worker reads each time the schedule fires
    (app/durable/scheduled_activity.py), so an edit here takes effect
    on the next firing without touching anything already running.

    `spec` is what the person chose, as JSON: `{"kind": "once", "date":
    "2027-01-05", "time": "09:00"}`, `{"kind": "daily", "time": ...}`,
    `{"kind": "weekly", "days": [0, 4], "time": ...}` (0 is Sunday),
    `{"kind": "monthly", "day": 1, "time": ...}`, or `{"kind": "cron",
    "cron": "*/30 8-18 * * 0-4"}`; all read in `timezone`.

    `credential_id` is a saved model credential of the same scope, or
    None for the scope's default one at the time it fires. A schedule
    never holds a key. `created_by` is who the runs are started as.
    """

    __tablename__ = "schedules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255), index=True)
    swarm_id: Mapped[str] = mapped_column(
        ForeignKey("swarm_definitions.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    task: Mapped[str] = mapped_column(Text)
    credential_id: Mapped[str | None] = mapped_column(String(36), default=None)
    spec: Mapped[dict] = mapped_column(JSON)
    timezone: Mapped[str] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str | None] = mapped_column(String(255), default=None)
    last_run_id: Mapped[str | None] = mapped_column(String(36), default=None)
    last_fired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # Why the last firing started no run (no saved key, the tool policy
    # refused it, the previous run was still going), or None.
    last_error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    swarm: Mapped[SwarmDefinition] = relationship(back_populates="schedules")


class RunEvent(Base):
    """One thing that happened inside a run while it ran (migration
    0007): an agent starting or finishing its turn, a model reply, a tool
    call and its result, a router's hand-off. Written by the worker as it
    goes (app/durable/run_events.py) and streamed live by
    `GET /v1/runs/{id}/events`.

    `id` is a database-wide sequence, so it orders one run's events and
    doubles as the SSE event id a reconnecting client resumes from.
    `org_id` is the run's scope, copied here so every read filters by it
    like every other table. `encrypted_payload` is the event's content
    (model text, tool arguments and results) as JSON, redacted and
    truncated first, then encrypted with the key ring like any stored
    secret — it can quote what a tool read, so it isn't kept in plain
    text. Who may read it: exactly who may read the run itself.
    """

    __tablename__ = "run_events"
    __table_args__ = (Index("ix_run_events_run_id_id", "run_id", "id"),)

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    run_id: Mapped[str] = mapped_column(String(36), ForeignKey("runs.id", ondelete="CASCADE"))
    org_id: Mapped[str] = mapped_column(String(255))
    type: Mapped[str] = mapped_column(String(40))
    agent: Mapped[str | None] = mapped_column(String(200), default=None)
    step: Mapped[int | None] = mapped_column(Integer, default=None)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    encrypted_payload: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SignupAttempt(Base):
    """One sign-up sent to POST /v1/signup (migration 0016), for its
    limits and for removing accounts nobody finished (app/api/
    signup_guard.py). Not the address itself: an HMAC of it (same address,
    same value) and its domain, and an HMAC of the caller's address.

    `outcome`: "created", "existing" (the address had an account; nothing
    was made) or "failed" (Zitadel). Refused attempts are only counted in
    the `swarmforge_signups_total` metric. For "created", `user_id`/`org_id` are what was made,
    `verified_at` when the person opened the invitation and `removed_at`
    when an unfinished sign-up was removed.
    """

    __tablename__ = "signup_attempts"
    __table_args__ = (
        Index("ix_signup_attempts_created_at", "created_at"),
        Index("ix_signup_attempts_email_hash", "email_hash"),
        Index("ix_signup_attempts_domain", "domain"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    kind: Mapped[str] = mapped_column(String(20))
    email_hash: Mapped[str] = mapped_column(String(64))
    domain: Mapped[str] = mapped_column(String(255))
    ip_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    outcome: Mapped[str] = mapped_column(String(20))
    user_id: Mapped[str | None] = mapped_column(String(255), default=None)
    org_id: Mapped[str | None] = mapped_column(String(255), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class UsedSignupChallenge(Base):
    """A proof-of-work challenge already spent on a sign-up (migration
    0016), so one solution can't be sent twice. Kept until it expires."""

    __tablename__ = "used_signup_challenges"

    challenge: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AttentionDismissal(Base):
    """An item a person cleared from their "needs you" list on the home
    page (migration 0017, app/api/attention.py), by its key, in one space.
    Only that person stops seeing it; a new failure has a new key."""

    __tablename__ = "attention_dismissals"
    __table_args__ = (
        UniqueConstraint("org_id", "user_id", "item_key", name="uq_attention_dismissal"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255))
    user_id: Mapped[str] = mapped_column(String(255))
    item_key: Mapped[str] = mapped_column(String(200))
    dismissed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RunUsage(Base):
    """One model call of a run: which model, its tokens and its estimated
    cost (migration 0015). Written next to the call's `model_response`
    event by the worker (app/durable/run_events.py), so the run page can
    show a run's totals and an org's use can be counted later without
    decrypting every event. No content: only numbers and names.

    `cost_usd` is an estimate from list prices (app/providers/costs.py):
    0 for a local server, None for a subscription or a model with no
    known price.
    """

    __tablename__ = "run_usage"
    __table_args__ = (
        Index("ix_run_usage_run_id", "run_id"),
        Index("ix_run_usage_org_id_created_at", "org_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    run_id: Mapped[str] = mapped_column(String(36), ForeignKey("runs.id", ondelete="CASCADE"))
    org_id: Mapped[str] = mapped_column(String(255))
    agent: Mapped[str | None] = mapped_column(String(200), default=None)
    step: Mapped[int | None] = mapped_column(Integer, default=None)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    model: Mapped[str | None] = mapped_column(String(200), default=None)
    input_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    output_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    cost_usd: Mapped[float | None] = mapped_column(Float, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TurnCheckpoint(Base):
    """Where an agent's turn stood after its last write to another
    service (migration 0014), so a retry carries on from there instead of
    sending the same mail or message again (app/durable/turn_journal.py).

    One row per turn: a run's step number names the turn. `in_doubt`
    holds the name of a write tool that started and was never confirmed
    finished; a retry that finds it stops rather than call it again.
    `encrypted_state` is the turn's messages after the system prompt and
    the task, encrypted with the key ring like run events, since a tool
    result can quote whatever it read. The row goes when the turn
    finishes, and with its run.
    """

    __tablename__ = "turn_checkpoints"

    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True
    )
    step: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[str] = mapped_column(String(255))
    agent: Mapped[str | None] = mapped_column(String(200), default=None)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    round: Mapped[int] = mapped_column(Integer)
    in_doubt: Mapped[str | None] = mapped_column(String(200), default=None)
    encrypted_state: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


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


class ModelCredentialKind(str, enum.Enum):
    # A vendor key, used through litellm (Anthropic, OpenAI, Google, ...).
    api_key = "api_key"
    # A self-hosted OpenAI-compatible server (vLLM, Ollama, LM Studio,
    # ...): `api_base` is required, the key is optional.
    local = "local"


class ModelCredential(Base):
    """A model credential saved once for an org (or, for a user who
    belongs to no org, their `personal:<user id>` scope) so runs don't
    have to send a key every time (migration 0006).

    `org_id` is the scope, exactly like every other table here: every
    query filters by it, so one org's saved keys are invisible to every
    other org and personal user.

    `encrypted_secret` is `{"api_key": ...}` as JSON, encrypted with the
    key ring (app/api/secrets.py); it's None for a local server that
    takes no key. The secret is never returned by the API: `secret_hint`
    (its last four characters) is what lets someone tell two keys apart.
    `api_base` and `provider` aren't secret. A run references the
    credential by `id` only; the worker reads and decrypts it inside the
    activity (app/durable/stored_credentials.py), so the key never enters
    the workflow's input or Temporal's history.

    At most one row per scope has `is_default` set: the credential a run
    uses when it names none (enforced in app/api/model_credentials.py).
    """

    __tablename__ = "model_credentials"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_model_credential_org_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255), index=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[ModelCredentialKind] = mapped_column(Enum(ModelCredentialKind))
    provider: Mapped[str | None] = mapped_column(String(100), default=None)
    api_base: Mapped[str | None] = mapped_column(Text, default=None)
    encrypted_secret: Mapped[str | None] = mapped_column(Text, default=None)
    secret_hint: Mapped[str | None] = mapped_column(String(16), default=None)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str | None] = mapped_column(String(255), default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MailAccount(Base):
    """The mailbox an org's (or personal user's) agents send and read mail
    with: the `email_send`, `email_list` and `email_read` tools (migration
    0011). One per scope: `org_id` is unique.

    `encrypted_secret` is `{"password": ...}` as JSON, encrypted with the
    key ring (app/api/secrets.py); the API never returns it, only
    `secret_hint`. A run carries no part of it: the worker reads the row
    inside the activity (app/tools/email.py).

    `allowed_recipients` is the only place mail may go: exact addresses
    and `@domain` entries, compared without case. An empty list means the
    agents can't send at all. Reading (IMAP) is read-only: the folder is
    opened read-only and messages are fetched without marking them read.
    """

    __tablename__ = "mail_accounts"
    __table_args__ = (UniqueConstraint("org_id", name="uq_mail_account_org"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255))
    from_address: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str | None] = mapped_column(String(200), default=None)
    username: Mapped[str] = mapped_column(String(320))
    encrypted_secret: Mapped[str | None] = mapped_column(Text, default=None)
    secret_hint: Mapped[str | None] = mapped_column(String(16), default=None)
    smtp_host: Mapped[str] = mapped_column(String(255))
    smtp_port: Mapped[int] = mapped_column(Integer)
    smtp_security: Mapped[str] = mapped_column(String(16))
    send_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    allowed_recipients: Mapped[list[str]] = mapped_column(JSON, default=list)
    imap_host: Mapped[str | None] = mapped_column(String(255), default=None)
    imap_port: Mapped[int] = mapped_column(Integer, default=993)
    imap_security: Mapped[str] = mapped_column(String(16), default="tls")
    imap_folder: Mapped[str] = mapped_column(String(200), default="INBOX")
    read_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str | None] = mapped_column(String(255), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ToolCatalogEntry(Base):
    """A tool some worker can run (migration 0009), so the web interface
    can offer it when an agent is edited. Tools are registered in the
    worker process only (app/tools/registry.py), never in the API, so
    each worker writes the tools it has here when it starts
    (`app.tools.catalog.publish`). Holds only what a tool says about
    itself: no handler, no code. A row stays after a worker stops having
    the tool; `seen_at` says when a worker last reported it.
    """

    __tablename__ = "tool_catalog"

    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    description: Mapped[str] = mapped_column(Text, default="")
    permissions: Mapped[list] = mapped_column(JSON, default=list)
    # The JSON Schema of the tool's arguments, for showing what it takes.
    parameters: Mapped[dict] = mapped_column(JSON, default=dict)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ApiKey(Base):
    """A personal API key (migration 0012): a long-lived bearer token a
    user makes for scripts, acting as them in one scope with at most the
    role they held when they made it. See app/api/api_keys.py.

    The key itself is never stored: only `prefix` (its short public id,
    shown in the interface) and `key_hash`, the SHA-256 of the whole key.
    """

    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint("prefix", name="uq_api_key_prefix"),
        Index("ix_api_keys_org_user", "org_id", "user_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid_str)
    org_id: Mapped[str] = mapped_column(String(255))
    user_id: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AlertMail(Base):
    """Alert email that SwarmForge sends itself (migration 0019,
    app/api/alert_mail.py): Grafana hands each alert to this API, which
    emails it through the system mail server. One row (id 1).

    `encrypted_smtp` is the system mail server with its password, as JSON,
    encrypted like every stored secret: Zitadel keeps its own copy but
    never gives the password back. `encrypted_token` is what Grafana
    sends to prove an alert is from it. `recipients` are the addresses;
    alerts never choose them. `integration_uid` is the Grafana contact
    point integration that calls this API."""

    __tablename__ = "alert_mail"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    encrypted_smtp: Mapped[str | None] = mapped_column(Text, default=None)
    encrypted_token: Mapped[str | None] = mapped_column(Text, default=None)
    recipients: Mapped[list[str]] = mapped_column(JSON, default=list)
    integration_uid: Mapped[str | None] = mapped_column(String(100), default=None)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_error: Mapped[str | None] = mapped_column(Text, default=None)
    updated_by: Mapped[str | None] = mapped_column(String(255), default=None)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
