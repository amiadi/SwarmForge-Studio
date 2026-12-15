"""Request and response bodies of the system admin API
(app/api/routers/admin.py)."""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _email(value: str) -> str:
    value = value.strip()
    if len(value) > 254 or not _EMAIL.match(value):
        raise ValueError("not an email address")
    return value


EmailStr = Annotated[str, AfterValidator(_email)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- overview -----------------------------------------------------------------


class ServiceStatus(BaseModel):
    name: str
    # ok, degraded, unavailable, not_configured
    status: str
    detail: str | None = None


class AttentionItem(BaseModel):
    code: str
    message: str


class AdminConsoles(BaseModel):
    """Each tool's own console, for what this API doesn't cover."""

    zitadel: str | None
    grafana: str | None
    temporal_ui: str | None


class AdminOverview(BaseModel):
    services: list[ServiceStatus]
    attention: list[AttentionItem]
    consoles: AdminConsoles


# --- identity -----------------------------------------------------------------


class LoginSettings(BaseModel):
    password_login: bool
    self_registration: bool
    external_login: bool
    mfa_required: bool
    hide_password_reset: bool
    passkeys: bool


class LoginSettingsUpdate(_Strict):
    password_login: bool | None = None
    self_registration: bool | None = None
    external_login: bool | None = None
    mfa_required: bool | None = None
    hide_password_reset: bool | None = None
    passkeys: bool | None = None


class IdentityProvider(BaseModel):
    id: str
    name: str
    kind: str
    state: str
    on_login_page: bool


class IdentityProviderCreate(_Strict):
    kind: Literal["google", "microsoft"]
    name: str | None = Field(default=None, max_length=200)
    client_id: str = Field(min_length=1, max_length=500)
    client_secret: str = Field(min_length=1, max_length=2000)
    # Microsoft only: organizations, common, consumers, or a tenant id.
    tenant: str = Field(default="organizations", max_length=100)
    # Make a SwarmForge user on someone's first sign-in with it. Off:
    # they must already exist (invited), and then link the account.
    auto_create_users: bool = False


class IdentityRead(BaseModel):
    # False when the Zitadel admin token isn't set up; then login and
    # providers are null.
    settings_configured: bool
    login: LoginSettings | None
    providers: list[IdentityProvider] | None


# --- system admins ----------------------------------------------------------------


class SystemAdminRead(BaseModel):
    user_id: str
    email: str | None
    display_name: str | None
    username: str | None
    state: str
    tools_access: bool


class SystemAdminGrant(_Strict):
    user_id: str | None = Field(default=None, max_length=100)
    email: EmailStr | None = None

    @model_validator(mode="after")
    def _one(self) -> SystemAdminGrant:
        if bool(self.user_id) == bool(self.email):
            raise ValueError("give exactly one of user_id and email")
        return self


class SystemAdminGranted(BaseModel):
    user_id: str
    changed: bool


class SystemAdminSync(BaseModel):
    added: list[str]
    removed: list[str]


# --- mail ---------------------------------------------------------------------


class MailRead(BaseModel):
    id: str
    active: bool
    host: str
    user: str
    sender_address: str
    sender_name: str
    reply_to: str
    tls: bool


class MailStatus(BaseModel):
    settings_configured: bool
    mail: MailRead | None


class MailUpdate(_Strict):
    # A Gmail address: login and sender, smtp.gmail.com:465.
    gmail: EmailStr | None = None
    host: str | None = Field(default=None, max_length=300)
    user: str | None = Field(default=None, max_length=300)
    # Write only. Leave out on an update to keep the saved one.
    password: str | None = Field(default=None, max_length=500)
    sender_address: EmailStr | None = None
    sender_name: str = Field(default="SwarmForge Studio", max_length=200)
    reply_to: EmailStr | None = None
    tls: bool = True

    @model_validator(mode="after")
    def _where(self) -> MailUpdate:
        if not self.gmail and not (self.host and self.sender_address):
            raise ValueError("give gmail, or host and sender_address")
        host = self.host or ""
        if host and ":" not in host.rsplit("]", 1)[-1]:
            raise ValueError(f"the host needs a port, like {host}:587")
        return self


class MailTest(_Strict):
    to: EmailStr


class MailTested(BaseModel):
    # False: this Zitadel version can't send a test email.
    sent: bool
    message: str


# --- monitoring -----------------------------------------------------------------


class DatasourceHealth(BaseModel):
    status: str
    message: str | None


class MonitoringHealth(BaseModel):
    grafana: str
    version: str | None
    datasources: dict[str, DatasourceHealth]


class AlertRule(BaseModel):
    uid: str
    title: str
    severity: str | None
    summary: str | None
    paused: bool
    firing: bool
    firing_since: str | None


class AlertDelivery(BaseModel):
    at: str | None
    error: str | None


class AlertRecipients(BaseModel):
    emails: list[str]
    slack_webhook_set: bool
    webhook_set: bool
    # The default notification policy sends to these recipients.
    in_use: bool
    default_receiver: str | None
    email_enabled: bool
    last_delivery: AlertDelivery | None


class MonitoringRead(BaseModel):
    configured: bool
    health: MonitoringHealth | None
    alerts: list[AlertRule] | None
    recipients: AlertRecipients | None


class AlertRecipientsUpdate(_Strict):
    emails: list[EmailStr] = Field(default_factory=list, max_length=20)
    slack_webhook_url: str | None = Field(default=None, max_length=500)
    webhook_url: str | None = Field(default=None, max_length=500)
    # Leave the webhook that is set now as it is (its address isn't shown).
    keep_slack: bool = False
    keep_webhook: bool = False

    @field_validator("slack_webhook_url", "webhook_url")
    @classmethod
    def _https(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not value.startswith(("https://", "http://")):
            raise ValueError("must be an http(s) address")
        return value

    @field_validator("slack_webhook_url")
    @classmethod
    def _slack(cls, value: str | None) -> str | None:
        if value and not value.startswith("https://hooks.slack.com/"):
            raise ValueError("a Slack incoming webhook starts with https://hooks.slack.com/")
        return value


class AlertPause(_Strict):
    paused: bool


class AlertPaused(BaseModel):
    uid: str
    title: str
    paused: bool


class Series(BaseModel):
    name: str
    title: str
    step_seconds: int
    # [unix time, value]
    points: list[tuple[int, float]]


# --- temporal -------------------------------------------------------------------


class WorkerPoller(BaseModel):
    identity: str
    last_seen: str | None


class TemporalRead(BaseModel):
    healthy: bool
    namespace: str
    namespace_state: str
    retention_days: float | None
    task_queue: str
    workers: dict[str, list[WorkerPoller]]
    running_workflows: int
    failed_last_day: int


class TemporalUpdate(_Strict):
    retention_days: int = Field(ge=1, le=365)


class WorkflowRead(BaseModel):
    workflow_id: str
    run_id: str
    type: str
    status: str
    task_queue: str
    started_at: str | None
    closed_at: str | None
    history_length: int
    # The SwarmForge run and its org, when the workflow is a run's.
    swarmforge_run_id: str | None = None
    org_id: str | None = None


class PendingActivity(BaseModel):
    type: str
    state: str
    attempt: int
    last_failure: str | None


class WorkflowDetail(WorkflowRead):
    pending_activities: list[PendingActivity]


class WorkflowPage(BaseModel):
    items: list[WorkflowRead]
    next_page_token: str | None


class WorkflowTerminate(_Strict):
    reason: str = Field(min_length=1, max_length=500)
