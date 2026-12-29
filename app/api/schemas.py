"""Pydantic request/response models for the API.

`CredentialIn` mirrors `app.durable.activities.RunAgentStepInput`'s
credential fields (same three kinds: api_key, subscription, local) — it
exists only to be forwarded into a `SwarmWorkflowInput` for one run. The
API never stores an inline credential: it's accepted on `RunCreate`, not
on any `*Read` response model, and `app.api.service` never writes it to
the database. A key someone wants kept is saved separately, as a
`ModelCredential` (`ModelCredentialCreate` below), and a run then names
it with `kind="stored"` — or names nothing and gets its scope's default.
"""

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.api.models import ConnectionKind, ModelCredentialKind, RunStatus


class AgentConfigIn(BaseModel):
    name: str
    model: str
    system_prompt: str
    tool_names: list[str] = Field(default_factory=list)
    max_tool_rounds: int = 5
    router_name: str | None = None


DEFAULT_TURN_TIMEOUT_SECONDS = 300
MIN_TURN_TIMEOUT_SECONDS = 60


def _check_agent_names(agents: list[AgentConfigIn] | None) -> None:
    if agents is None:
        return
    names = [agent.name for agent in agents]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError(f"agent names must be unique; repeated: {', '.join(duplicates)}")


class SwarmDefinitionCreate(BaseModel):
    """A whole swarm definition: the body of `POST /v1/swarms` and of
    `PUT /v1/swarms/{id}` (which replaces every field)."""

    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    agents: list[AgentConfigIn] = Field(min_length=1)
    max_steps: int = Field(50, ge=1)
    # How long one agent turn, all its model and tool calls, may take. The
    # installation's own maximum (SWARMFORGE_MAX_TURN_TIMEOUT_SECONDS) is
    # checked in app/api/service.py.
    turn_timeout_seconds: int = Field(DEFAULT_TURN_TIMEOUT_SECONDS, ge=MIN_TURN_TIMEOUT_SECONDS)

    @model_validator(mode="after")
    def _unique_agents(self) -> "SwarmDefinitionCreate":
        _check_agent_names(self.agents)
        return self


class SwarmDefinitionUpdate(BaseModel):
    """`PATCH /v1/swarms/{id}`: only the fields sent change. `agents`,
    when sent, is the whole new list (add, remove, reorder or change
    agents by sending the list as it should be)."""

    name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = None
    agents: list[AgentConfigIn] | None = Field(None, min_length=1)
    max_steps: int | None = Field(None, ge=1)
    turn_timeout_seconds: int | None = Field(None, ge=MIN_TURN_TIMEOUT_SECONDS)

    @model_validator(mode="after")
    def _check(self) -> "SwarmDefinitionUpdate":
        if not self.model_fields_set:
            raise ValueError(
                "send at least one of name, description, agents, max_steps, turn_timeout_seconds"
            )
        for name in ("name", "agents", "max_steps", "turn_timeout_seconds"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} can't be null")
        _check_agent_names(self.agents)
        return self


SwarmLevel = Literal["view", "run", "edit", "own"]
Visibility = Literal["private", "org", "restricted"]
OrgLevel = Literal["view", "run", "edit", "by_role"]


class SwarmCreate(SwarmDefinitionCreate):
    """`POST /v1/swarms`: a definition and, optionally, who may use it.
    Without them the swarm is private, its creator is its sponsor and
    owner, and it has no owner team (app/api/access.py)."""

    visibility: Visibility = "private"
    org_level: OrgLevel = "view"
    owner_team_id: str | None = Field(None, max_length=36)


class SwarmDefinitionRead(BaseModel):
    id: str
    org_id: str
    name: str
    description: str | None
    agents: list[AgentConfigIn]
    max_steps: int
    turn_timeout_seconds: int = DEFAULT_TURN_TIMEOUT_SECONDS
    version: int = 1
    visibility: Visibility = "org"
    org_level: OrgLevel = "by_role"
    owner_team_id: str | None = None
    sponsor_id: str | None = None
    created_at: datetime
    updated_at: datetime
    # The caller's own level on this swarm.
    my_access: SwarmLevel | None = None

    model_config = {"from_attributes": True}


class CredentialIn(BaseModel):
    """One of the four credential kinds a run can use. `api_key`,
    `subscription`, and `local` map straight onto
    `RunAgentStepInput.to_credential`. `platform` is Phase 4: use the
    platform's own key for a free-tier provider (qwencloud/zai/
    openrouter) instead of the caller's own — only honored for the one
    org designated in `SWARMFORGE_UNLIMITED_ORG_ID`
    (`app.api.config.Settings.platform_api_key_for`); every other org
    gets a 403 and must bring its own key for that provider, the same as
    any other BYOK vendor.

    `stored` names a saved `ModelCredential` of the caller's own org (or
    personal scope) by `credential_id`; only that id travels with the run.
    """

    kind: Literal["api_key", "subscription", "local", "platform", "stored"]
    api_key: str | None = None
    subscription_provider: str | None = None
    access_token: str | None = None
    api_base: str | None = None
    provider: str | None = None
    credential_id: str | None = None

    @model_validator(mode="after")
    def _check_required_fields(self) -> "CredentialIn":
        if self.kind == "api_key" and not self.api_key:
            raise ValueError("api_key is required when kind='api_key'")
        if self.kind == "subscription" and not (self.subscription_provider and self.access_token):
            raise ValueError(
                "subscription_provider and access_token are required when kind='subscription'"
            )
        if self.kind == "local" and not self.api_base:
            raise ValueError("api_base is required when kind='local'")
        if self.kind == "platform" and not self.provider:
            raise ValueError("provider is required when kind='platform'")
        if self.kind == "stored" and not self.credential_id:
            raise ValueError("credential_id is required when kind='stored'")
        return self


class ConnectionCreate(BaseModel):
    """`secret` is whatever `kind` needs, held only long enough to
    encrypt it (`app.api.secrets.encrypt_secret`) — see
    `app.api.models.Connection`'s docstring for its shape per kind.
    Omitted for `webhook_outbound` (the callback URL isn't secret) and
    `webhook_inbound` (the trigger token is generated server-side, not
    supplied by the caller).
    """

    kind: ConnectionKind
    name: str
    config: dict = Field(default_factory=dict)
    secret: dict | None = None

    @model_validator(mode="after")
    def _check_required_fields(self) -> "ConnectionCreate":
        if self.kind == ConnectionKind.github and not (self.secret and self.secret.get("token")):
            raise ValueError("secret.token is required for kind='github'")
        if self.kind == ConnectionKind.slack and not (
            self.secret and self.secret.get("bot_token") and self.secret.get("signing_secret")
        ):
            raise ValueError(
                "secret.bot_token and secret.signing_secret are required for kind='slack'"
            )
        if self.kind == ConnectionKind.webhook_outbound and not self.config.get("callback_url"):
            raise ValueError("config.callback_url is required for kind='webhook_outbound'")
        if self.kind == ConnectionKind.webhook_inbound and not self.config.get("swarm_id"):
            raise ValueError("config.swarm_id is required for kind='webhook_inbound'")
        return self


class ConnectionRead(BaseModel):
    id: str
    org_id: str
    kind: ConnectionKind
    name: str
    config: dict
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ConnectionCreatedRead(ConnectionRead):
    """Returned only from the create endpoint: `webhook_token` is the
    one and only time a `webhook_inbound` connection's raw trigger token
    is shown — only its hash is stored, so it can't be retrieved again.
    """

    webhook_token: str | None = None


class RunCreate(BaseModel):
    """`credential` may be left out: the run then uses its org's (or
    personal scope's) default saved model credential.
    """

    task: str
    credential: CredentialIn | None = None


class RunUsageRead(BaseModel):
    """A run's model calls added up (table `run_usage`). `cost_usd` adds
    up the calls with a known price; `priced_calls` says how many of
    `model_calls` that was, so "$0.02 of 5 calls, 2 unpriced" can be
    told apart from a full total. An estimate from list prices
    (app/providers/costs.py)."""

    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    priced_calls: int = 0


class RunRead(BaseModel):
    id: str
    org_id: str
    swarm_id: str
    task: str
    status: RunStatus
    temporal_workflow_id: str | None
    result: str | None
    error: str | None
    credential_id: str | None = None
    swarm_version: int | None = None
    # Who started it (a Zitadel user id) and how ("api" or "webhook");
    # None for runs from before these were recorded.
    started_by: str | None = None
    trigger: str | None = None
    # The schedule that started it, for trigger "schedule".
    schedule_id: str | None = None
    # Filled in only by the org-wide list (GET /v1/runs).
    swarm_name: str | None = None
    # Whether the caller may see this run's full trace (every tool
    # call's input and output): editors and owners of the swarm, and
    # whoever started the run. Filled in by the run endpoints.
    trace_visible: bool | None = None
    # Its model calls added up: filled in by GET /v1/runs/{id} only.
    usage: RunUsageRead | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Five fields (minute hour day-of-month month day-of-week), each digits,
# names, ranges, lists, steps or `*`; Temporal checks the rest.
_CRON_FIELD_RE = re.compile(r"^[0-9A-Za-z*/,\-?LW#]+$")


class ScheduleSpecIn(BaseModel):
    """When a schedule fires, read in its time zone. `days` are 0
    (Sunday) to 6 (Saturday); `day` is a day of the month, and a month
    without it (the 31st in April) is skipped."""

    kind: Literal["once", "daily", "weekly", "monthly", "cron"]
    time: str | None = None
    date: str | None = None
    days: list[int] | None = None
    day: int | None = None
    cron: str | None = None

    @model_validator(mode="after")
    def _fields_for_kind(self) -> "ScheduleSpecIn":
        if self.kind == "cron":
            fields = (self.cron or "").split()
            if len(fields) != 5 or not all(_CRON_FIELD_RE.match(f) for f in fields):
                raise ValueError(
                    "cron needs five fields: minute hour day-of-month month day-of-week"
                )
            self.cron = " ".join(fields)
            self.time = self.date = self.days = self.day = None
            return self
        if not self.time or not _TIME_RE.match(self.time):
            raise ValueError("time must be HH:MM, 00:00 to 23:59")
        if self.kind == "once":
            if not self.date or not _DATE_RE.match(self.date):
                raise ValueError("a one-time schedule needs date as YYYY-MM-DD")
            try:
                datetime.strptime(self.date, "%Y-%m-%d")
            except ValueError as exc:
                raise ValueError(f"no such date: {self.date}") from exc
        else:
            self.date = None
        if self.kind == "weekly":
            days = sorted(set(self.days or []))
            if not days or any(d < 0 or d > 6 for d in days):
                raise ValueError("a weekly schedule needs days, each 0 (Sunday) to 6 (Saturday)")
            self.days = days
        else:
            self.days = None
        if self.kind == "monthly":
            if self.day is None or not 1 <= self.day <= 31:
                raise ValueError("a monthly schedule needs day, 1 to 31")
        else:
            self.day = None
        self.cron = None
        return self


class ScheduleCreate(BaseModel):
    """`credential_id` names a saved model credential of this scope;
    left out, each firing uses the scope's default one at that time."""

    name: str = Field(min_length=1, max_length=200)
    task: str = Field(min_length=1)
    spec: ScheduleSpecIn
    timezone: str = "UTC"
    credential_id: str | None = None
    enabled: bool = True


class ScheduleUpdate(BaseModel):
    """Only the fields sent change. `credential_id: null` switches to
    the scope's default credential."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    task: str | None = Field(default=None, min_length=1)
    spec: ScheduleSpecIn | None = None
    timezone: str | None = None
    credential_id: str | None = None
    enabled: bool | None = None
    # `true` makes the schedule run as the caller from now on: for taking
    # over a schedule whose maker left or lost access to the swarm.
    run_as_me: bool | None = None


class ScheduleRead(BaseModel):
    id: str
    org_id: str
    swarm_id: str
    name: str
    task: str
    spec: dict[str, Any]
    timezone: str
    credential_id: str | None
    enabled: bool
    created_by: str | None
    last_run_id: str | None
    last_fired_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime
    # From Temporal when it was reached: the next times it fires (none
    # for a paused or finished one), and whether Temporal has it at all.
    # "ok", "missing" (saving the schedule again recreates it) or
    # "unreachable".
    next_runs: list[datetime] = Field(default_factory=list)
    scheduler: Literal["ok", "missing", "unreachable"] = "ok"
    # Filled in when last_run_id is set and the run still exists.
    last_run_status: RunStatus | None = None

    model_config = {"from_attributes": True}


class RunEventRead(BaseModel):
    """One live event of a run (app/durable/run_events.py has the types
    and what `data` holds for each). `id` orders a run's events and is
    the SSE event id to resume from."""

    id: int
    run_id: str
    type: str
    agent: str | None = None
    step: int | None = None
    attempt: int = 1
    created_at: datetime
    data: dict[str, Any] = {}


# --- Saved model credentials ---------------------------------------------------


def _check_api_base(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip().rstrip("/")
    if not re.fullmatch(r"https?://[^\s/?#]+(/[^\s?#]*)?", value):
        raise ValueError("api_base must be an http:// or https:// URL, e.g. http://vllm:8010/v1")
    return value


class ModelCredentialCreate(BaseModel):
    """A model credential to save for the caller's org (or personal scope).

    - `kind="api_key"`: a vendor key (`api_key` required), used through
      litellm, so the swarm's agents name models like
      `anthropic/claude-sonnet-5-5` or `openai/gpt-5`.
    - `kind="local"`: a self-hosted OpenAI-compatible server such as vLLM
      or Ollama (`api_base` required, `api_key` only if the server checks
      one). Agents then name models like `openai/<served model name>` (or
      `hosted_vllm/<name>`, `ollama/<name>`); a name with no prefix is
      sent as `openai/<name>`, and `/v1` is added to or dropped from the
      address to fit the prefix (app/providers/local_models.py).

    `provider` is a free label shown back in lists ("anthropic", "vllm").
    `is_default` makes this the credential runs use when they name none.
    """

    name: str = Field(min_length=1, max_length=200)
    kind: ModelCredentialKind
    provider: str | None = Field(default=None, max_length=100)
    api_key: str | None = Field(default=None, max_length=10_000)
    api_base: str | None = None
    is_default: bool = False

    @model_validator(mode="after")
    def _check_required_fields(self) -> "ModelCredentialCreate":
        self.api_base = _check_api_base(self.api_base)
        if self.kind == ModelCredentialKind.api_key and not self.api_key:
            raise ValueError("api_key is required when kind='api_key'")
        if self.kind == ModelCredentialKind.local and not self.api_base:
            raise ValueError("api_base is required when kind='local'")
        return self


class ModelCredentialUpdate(BaseModel):
    """Changes to a saved credential; fields left out stay as they are.
    `api_key` replaces the stored key (rotating it); `clear_api_key` drops
    it (only for `kind="local"`, whose servers may need none).
    """

    name: str | None = Field(default=None, min_length=1, max_length=200)
    provider: str | None = Field(default=None, max_length=100)
    api_key: str | None = Field(default=None, min_length=1, max_length=10_000)
    clear_api_key: bool = False
    api_base: str | None = None
    is_default: bool | None = None

    @model_validator(mode="after")
    def _check_values(self) -> "ModelCredentialUpdate":
        self.api_base = _check_api_base(self.api_base)
        if self.api_key and self.clear_api_key:
            raise ValueError("give either api_key or clear_api_key, not both")
        return self


class ModelCredentialRead(BaseModel):
    """Never carries the key itself — only whether there is one, and its
    last four characters so two saved keys can be told apart."""

    id: str
    org_id: str
    name: str
    kind: ModelCredentialKind
    provider: str | None
    api_base: str | None
    has_api_key: bool
    secret_hint: str | None
    is_default: bool
    created_by: str | None
    last_used_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ModelCredentialCheck(BaseModel):
    """What the server at a saved `local` credential's `api_base`
    answered on `GET /models`."""

    ok: bool
    models: list[str] = Field(default_factory=list)
    error: str | None = None


# --- Phase 5: security -------------------------------------------------------


_HOST_PATTERN = re.compile(
    r"\*|(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?",
    re.IGNORECASE,
)


class ToolPolicyIn(BaseModel):
    """An org's tool policy — see app/security/tool_policy.py for what
    each rule means. Patterns are shell-style (`slack_*`).
    """

    allowed_tools: list[str] | None = Field(default=None, max_length=500)
    denied_tools: list[str] = Field(default_factory=list, max_length=500)
    denied_permissions: list[str] = Field(default_factory=list)
    max_timeout_seconds: float | None = Field(default=None, gt=0, le=3600)
    max_output_chars: int | None = Field(default=None, ge=100, le=1_000_000)
    allowed_hosts: list[str] | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _check_values(self) -> "ToolPolicyIn":
        from app.security.tool_policy import KNOWN_PERMISSIONS

        for pattern in [*(self.allowed_tools or []), *self.denied_tools]:
            if not pattern.strip() or len(pattern) > 200:
                raise ValueError("tool patterns must be non-empty and at most 200 characters")
        for host in self.allowed_hosts or []:
            if not _HOST_PATTERN.fullmatch(host):
                raise ValueError(
                    f"invalid host pattern {host!r}: use a name such as api.example.com, "
                    "*.example.com for its subdomains, or * for any public host"
                )
        unknown = sorted(set(self.denied_permissions) - KNOWN_PERMISSIONS)
        if unknown:
            raise ValueError(f"unknown permissions {unknown}; known: {sorted(KNOWN_PERMISSIONS)}")
        return self


class ToolPolicyRead(ToolPolicyIn):
    org_id: str
    updated_at: datetime | None = None
    updated_by: str | None = None


class AuditEventRead(BaseModel):
    id: str
    org_id: str
    seq: int
    created_at: datetime
    actor_type: str
    actor_id: str | None
    action: str
    outcome: str
    resource_type: str | None
    resource_id: str | None
    ip_address: str | None
    user_agent: str | None
    details: dict
    prev_hash: str
    hash: str

    model_config = {"from_attributes": True}


class AuditChainRead(BaseModel):
    ok: bool
    events_checked: int
    head_seq: int
    head_hash: str
    first_invalid_seq: int | None = None
    reason: str | None = None


class DeploymentTools(BaseModel):
    # The operations tools a system admin opens with the same login
    # (docs/deployment/sso.md). Null: not set up on this deployment.
    grafana_url: str | None = None
    temporal_ui_url: str | None = None


class DeploymentSettingsRead(BaseModel):
    trusted_issuers: list[str]
    api_base_urls: list[str]
    add_domain_command: str
    can_add_domain_live: bool
    tools: DeploymentTools = DeploymentTools()


class DeploymentDomainCreate(BaseModel):
    domain: str


class DeploymentDomainCreated(BaseModel):
    domain: str
    trusted_issuers: list[str]


# --- Org members (/v1/members, backed by Zitadel) ---------------------------

MemberRole = Literal["admin", "editor", "viewer"]
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class MemberInvite(BaseModel):
    email: str = Field(max_length=254)
    role: MemberRole = "viewer"
    given_name: str | None = Field(default=None, max_length=200)
    family_name: str | None = Field(default=None, max_length=200)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str) -> str:
        value = value.strip()
        if not _EMAIL.match(value):
            raise ValueError("not an email address")
        return value


class MemberRoleUpdate(BaseModel):
    role: MemberRole


class MemberHandover(BaseModel):
    # The role the admin handing over keeps for themselves.
    your_role: Literal["editor", "viewer"] = "editor"


class MemberRead(BaseModel):
    user_id: str
    grant_id: str
    role: str
    roles: list[str]
    email: str | None
    username: str | None
    display_name: str | None
    state: str
    is_you: bool = False
    # Also a system administrator of this deployment (role system_admin).
    # Only a system admin can change or remove such a member.
    system_admin: bool = False


class MemberInvited(MemberRead):
    # Whether a new Zitadel user was created for this email (False: an
    # existing user of this org was given access).
    created: bool
    # Link mode only (SWARMFORGE_MEMBER_INVITES=link): the invitation
    # link to pass on. Null when Zitadel emailed it, or for an existing
    # user, who just signs in.
    invite_link: str | None = None


class MemberHandedOver(BaseModel):
    new_admin: MemberRead
    you: MemberRead


class MemberInvitationSent(BaseModel):
    user_id: str
    invite_link: str | None = None


# -- mail account (email tools) ------------------------------------------------
_HOST_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,253}[A-Za-z0-9])?")
_ADDRESS_RE = re.compile(r"[^@\s<>,;]+@[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?")
_DOMAIN_ENTRY_RE = re.compile(r"@[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}")

MailSecurity = Literal["starttls", "tls", "none"]
MAX_ALLOWED_RECIPIENTS = 200


def _check_host(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    value = value.strip().lower()
    if not value:
        return None
    if not _HOST_RE.fullmatch(value):
        raise ValueError(f"{field} must be a host name or address, e.g. smtp.example.com")
    return value


def _check_address(value: str, field: str) -> str:
    value = value.strip()
    if not _ADDRESS_RE.fullmatch(value):
        raise ValueError(f"{field} must be an email address, e.g. agents@example.com")
    return value


def normalize_allowed_recipients(values: list[str]) -> list[str]:
    """Exact addresses and `@domain` entries, lower-cased, without
    duplicates, in the order given."""
    seen: list[str] = []
    for raw in values:
        entry = raw.strip().lower()
        if not entry:
            continue
        if entry.startswith("@"):
            if not _DOMAIN_ENTRY_RE.fullmatch(entry):
                raise ValueError(f"{raw!r} isn't a domain entry; write it as @example.com")
        elif not _ADDRESS_RE.fullmatch(entry):
            raise ValueError(f"{raw!r} isn't an email address or an @domain entry")
        if entry not in seen:
            seen.append(entry)
    if len(seen) > MAX_ALLOWED_RECIPIENTS:
        raise ValueError(f"at most {MAX_ALLOWED_RECIPIENTS} allowed recipients")
    return seen


class MailAccountWrite(BaseModel):
    """The scope's mailbox for the email tools (PUT /v1/mail-account).
    `password` is write-only: leave it out to keep the saved one."""

    from_address: str = Field(max_length=320)
    display_name: str | None = Field(default=None, max_length=200)
    username: str | None = Field(default=None, max_length=320)
    password: str | None = Field(default=None, min_length=1, max_length=1000)
    smtp_host: str = Field(max_length=255)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: MailSecurity = "starttls"
    send_enabled: bool = True
    allowed_recipients: list[str] = Field(default_factory=list)
    imap_host: str | None = Field(default=None, max_length=255)
    imap_port: int = Field(default=993, ge=1, le=65535)
    imap_security: MailSecurity = "tls"
    imap_folder: str = Field(default="INBOX", min_length=1, max_length=200)
    read_enabled: bool = False

    @model_validator(mode="after")
    def _check_values(self) -> "MailAccountWrite":
        self.from_address = _check_address(self.from_address, "from_address")
        self.display_name = (self.display_name or "").strip() or None
        self.username = (self.username or "").strip() or self.from_address
        host = _check_host(self.smtp_host, "smtp_host")
        if not host:
            raise ValueError("smtp_host is required")
        self.smtp_host = host
        self.imap_host = _check_host(self.imap_host, "imap_host")
        self.imap_folder = self.imap_folder.strip() or "INBOX"
        self.allowed_recipients = normalize_allowed_recipients(self.allowed_recipients)
        if self.read_enabled and not self.imap_host:
            raise ValueError("imap_host is required to read mail")
        return self


class MailAccountRead(BaseModel):
    """Never carries the password: only whether there is one and a hint."""

    id: str
    org_id: str
    from_address: str
    display_name: str | None
    username: str
    has_password: bool
    secret_hint: str | None
    smtp_host: str
    smtp_port: int
    smtp_security: str
    send_enabled: bool
    allowed_recipients: list[str]
    imap_host: str | None
    imap_port: int
    imap_security: str
    imap_folder: str
    read_enabled: bool
    created_by: str | None
    created_at: datetime
    updated_at: datetime


class MailCheckSide(BaseModel):
    ok: bool
    error: str | None = None


class MailAccountCheck(BaseModel):
    """POST /v1/mail-account/check: SMTP (sign-in only, nothing is sent)
    and IMAP (sign-in and opening the folder read-only). A side that
    isn't set up is None."""

    smtp: MailCheckSide
    imap: MailCheckSide | None = None


# --- personal API keys (`/v1/api-keys`, app/api/api_keys.py) ----------------


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    # At most the creator's own role in this scope; lower is fine.
    role: MemberRole = "viewer"
    expires_in_days: int = Field(default=90, ge=1, le=365)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


class ApiKeyRead(BaseModel):
    """Never carries the key: only its public `prefix`."""

    id: str
    org_id: str
    user_id: str
    name: str
    prefix: str
    role: str
    expires_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime
    # Neither revoked nor past `expires_at`.
    active: bool


class ApiKeyCreated(ApiKeyRead):
    # The whole key, shown this once; the server keeps only its hash.
    key: str


# --- teams and swarm access (`/v1/teams`, `/v1/swarms/{id}/access`) ---------


class TeamCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(None, max_length=2000)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


class TeamUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=2000)

    @model_validator(mode="after")
    def _check(self) -> "TeamUpdate":
        if not self.model_fields_set:
            raise ValueError("send name, description or both")
        if "name" in self.model_fields_set and (self.name is None or not self.name.strip()):
            raise ValueError("name can't be blank")
        if self.name is not None:
            self.name = self.name.strip()
        return self


class TeamMemberAdd(BaseModel):
    user_id: str = Field(min_length=1, max_length=255)
    maintainer: bool = False


class TeamMemberUpdate(BaseModel):
    maintainer: bool


class TeamMemberRead(BaseModel):
    user_id: str
    maintainer: bool
    added_by: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class TeamRead(BaseModel):
    id: str
    org_id: str
    name: str
    description: str | None
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    member_count: int = 0
    # The caller's place in it: "maintainer", "member" or None.
    my_membership: Literal["maintainer", "member"] | None = None
    # Filled in by `GET /v1/teams/{id}`.
    members: list[TeamMemberRead] | None = None
    # How many swarms it owns.
    swarm_count: int = 0


class SwarmAccessUpdate(BaseModel):
    """`PATCH /v1/swarms/{id}/access`: only the fields sent change.
    `owner_team_id` and `sponsor_id` may be null to clear them."""

    visibility: Visibility | None = None
    org_level: OrgLevel | None = None
    owner_team_id: str | None = Field(None, max_length=36)
    sponsor_id: str | None = Field(None, max_length=255)

    @model_validator(mode="after")
    def _check(self) -> "SwarmAccessUpdate":
        if not self.model_fields_set:
            raise ValueError(
                "send at least one of visibility, org_level, owner_team_id, sponsor_id"
            )
        for name in ("visibility", "org_level"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} can't be null")
        return self


class GrantCreate(BaseModel):
    """A grant on a swarm. Giving a principal a second grant replaces
    the first."""

    principal_type: Literal["user", "team", "org"]
    # A user id, a team id, or for "org" the org's id (may be left out).
    principal_id: str | None = Field(None, max_length=255)
    level: SwarmLevel
    expires_at: datetime | None = None
    reason: str | None = Field(None, max_length=500)


class GrantRead(BaseModel):
    id: str
    resource_type: str
    resource_id: str
    principal_type: str
    principal_id: str
    level: str
    expires_at: datetime | None
    reason: str | None
    granted_by: str | None
    created_at: datetime
    # False once `expires_at` has passed.
    active: bool = True

    model_config = {"from_attributes": True}


class AccessSourceRead(BaseModel):
    """One reason for a level: "grant", "sponsor", "owner_team",
    "maintainer", "org_default", "admin" or "personal"."""

    kind: str
    level: str
    detail: dict[str, Any] = Field(default_factory=dict)


class AccessJoin(BaseModel):
    """An org admin adding themselves to a restricted swarm."""

    reason: str = Field(min_length=3, max_length=500)


class SwarmAccessRead(BaseModel):
    swarm_id: str
    visibility: Visibility
    org_level: OrgLevel
    owner_team_id: str | None
    sponsor_id: str | None
    my_access: SwarmLevel | None
    # Why the caller has it; the level before the role ceiling, when
    # the ceiling lowered it.
    my_sources: list[AccessSourceRead]
    my_uncapped: SwarmLevel | None = None
    # Only an owner sees the grants and may change them.
    can_manage: bool
    grants: list[GrantRead] = Field(default_factory=list)


class PersonAccessRead(BaseModel):
    """One person's access to one swarm, and why."""

    user_id: str
    role: str | None
    level: SwarmLevel | None
    sources: list[AccessSourceRead]


class SwarmEffectiveRead(BaseModel):
    """`GET /v1/swarms/{id}/access/effective`: everyone named on the
    swarm (grantees, sponsor, owner team), and what everybody else in
    the org gets by role."""

    swarm_id: str
    people: list[PersonAccessRead]
    # role -> level for members named nowhere on the swarm.
    everyone_else: dict[str, SwarmLevel | None]


class SwarmLevelRead(BaseModel):
    swarm_id: str
    name: str
    level: SwarmLevel
    sources: list[AccessSourceRead]


class MyAccessRead(BaseModel):
    """`GET /v1/access/users/{id}` and `/v1/access/me`: every swarm one
    person can use in this org, and why."""

    user_id: str
    role: str | None
    teams: list[str]
    swarms: list[SwarmLevelRead]


class SwarmDirectoryEntry(BaseModel):
    """`GET /v1/access/swarms` (org admins): every swarm in the org,
    without its agents, so a restricted one can be found and joined."""

    swarm_id: str
    name: str
    visibility: Visibility
    owner_team_id: str | None
    sponsor_id: str | None
    my_access: SwarmLevel | None


# --- Sign-up (/v1/signup, app/api/signup.py) ------------------------------------

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class SignupCaptchaRead(BaseModel):
    """An outside check the page shows (when the system admin turned one
    on): which one, and its public site key."""

    provider: Literal["turnstile", "recaptcha"]
    site_key: str


class SignupInfoRead(BaseModel):
    """What the sign-up page offers: no kinds means sign-up is closed."""

    open: bool
    kinds: list[Literal["individual", "org"]]
    terms_url: str | None = None
    privacy_url: str | None = None
    terms_version: str
    captcha: SignupCaptchaRead | None = None


class SignupChallengeRead(BaseModel):
    """A proof-of-work puzzle for the page: find the number from 0 to
    `maxnumber` whose SHA-256(salt + number) is `challenge`, and send it
    back with the rest as the sign-up's `proof`."""

    algorithm: Literal["SHA-256"]
    challenge: str
    salt: str
    signature: str
    maxnumber: int


class SignupProof(BaseModel):
    algorithm: str = Field(max_length=20)
    challenge: str = Field(max_length=128)
    salt: str = Field(max_length=200)
    signature: str = Field(max_length=128)
    number: int = Field(ge=0, le=100_000_000)


class SignupCreate(BaseModel):
    kind: Literal["individual", "org"]
    email: str = Field(max_length=254)
    given_name: str = Field(min_length=1, max_length=200)
    family_name: str = Field(min_length=1, max_length=200)
    # Required for kind "org": the new organization's name.
    org_name: str | None = Field(default=None, max_length=100)
    # Both must be true, for the version the page showed.
    accept_terms: bool
    accept_privacy: bool
    terms_version: str = Field(min_length=1, max_length=40)
    # The solved puzzle from GET /v1/signup/challenge.
    proof: SignupProof | None = None
    # The outside check's token, when one is on.
    captcha_token: str | None = Field(default=None, max_length=4096)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str) -> str:
        value = value.strip()
        if not _EMAIL.match(value):
            raise ValueError("not an email address")
        return value

    @field_validator("given_name", "family_name", "org_name")
    @classmethod
    def _plain_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if _CONTROL.search(value):
            raise ValueError("must be plain text on one line")
        return value

    @model_validator(mode="after")
    def _accepted_and_complete(self) -> "SignupCreate":
        if not (self.accept_terms and self.accept_privacy):
            raise ValueError("the terms and the privacy notice must both be accepted")
        if not self.given_name or not self.family_name:
            raise ValueError("first and last name are required")
        if self.kind == "org" and (not self.org_name or len(self.org_name) < 2):
            raise ValueError("an organization needs a name of at least 2 characters")
        return self


class SignupAccepted(BaseModel):
    """Always the same, whether the address was new or already had an
    account: the page tells them to look in their mailbox."""

    status: Literal["check_email"] = "check_email"


class AttentionItemRead(BaseModel):
    """One thing on the home page's "needs you" list (app/api/attention.py)."""

    key: str
    kind: Literal[
        "run_failed", "schedule_paused", "schedule_failing", "api_key_expiring", "swarm_no_sponsor"
    ]
    severity: Literal["high", "medium", "low"]
    at: datetime
    target_id: str
    name: str | None = None
    swarm_id: str | None = None
    swarm_name: str | None = None
    detail: str | None = None
    extra: dict[str, str] = Field(default_factory=dict)


class AttentionRead(BaseModel):
    items: list[AttentionItemRead]
    # How many the person cleared in this space (they can bring them back).
    dismissed: int


class AttentionDismiss(BaseModel):
    key: str = Field(min_length=3, max_length=200, pattern=r"^[a-z_]+:[A-Za-z0-9:_.-]+$")


class ReadinessMissing(BaseModel):
    """Something that keeps a swarm from running (app/api/readiness.py)."""

    code: Literal[
        "no_access", "no_agents", "no_model_key", "no_default_key", "key_not_found", "tool_refused"
    ]
    # For `tool_refused` the policy's reason; for `no_access` the
    # caller's level.
    detail: str | None = None
    # The interface page where it's fixed, and whether the caller can.
    fix: str
    can_fix: bool


class ReadinessRead(BaseModel):
    ready: bool
    level: str | None
    missing: list[ReadinessMissing]
