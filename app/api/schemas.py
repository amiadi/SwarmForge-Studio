"""Pydantic request/response models for the API.

`CredentialIn` mirrors `app.durable.activities.RunAgentStepInput`'s
credential fields (same three kinds: api_key, subscription, local) — it
exists only to be forwarded into a `SwarmWorkflowInput` for one run. The
API never stores it: it's accepted on `RunCreate`, not on any `*Read`
response model, and `app.api.service` never writes it to the database.
"""

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.api.models import ConnectionKind, RunStatus


class AgentConfigIn(BaseModel):
    name: str
    model: str
    system_prompt: str
    tool_names: list[str] = Field(default_factory=list)
    max_tool_rounds: int = 5
    router_name: str | None = None


class SwarmDefinitionCreate(BaseModel):
    name: str
    description: str | None = None
    agents: list[AgentConfigIn] = Field(min_length=1)
    max_steps: int = 50


class SwarmDefinitionRead(BaseModel):
    id: str
    org_id: str
    name: str
    description: str | None
    agents: list[AgentConfigIn]
    max_steps: int
    created_at: datetime
    updated_at: datetime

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
    """

    kind: Literal["api_key", "subscription", "local", "platform"]
    api_key: str | None = None
    subscription_provider: str | None = None
    access_token: str | None = None
    api_base: str | None = None
    provider: str | None = None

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
    task: str
    credential: CredentialIn


class RunRead(BaseModel):
    id: str
    org_id: str
    swarm_id: str
    task: str
    status: RunStatus
    temporal_workflow_id: str | None
    result: str | None
    error: str | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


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
            raise ValueError(
                f"unknown permissions {unknown}; known: {sorted(KNOWN_PERMISSIONS)}"
            )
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


class DeploymentSettingsRead(BaseModel):
    trusted_issuers: list[str]
    api_base_urls: list[str]
    add_domain_command: str
    can_add_domain_live: bool


class DeploymentDomainCreate(BaseModel):
    domain: str


class DeploymentDomainCreated(BaseModel):
    domain: str
    trusted_issuers: list[str]
