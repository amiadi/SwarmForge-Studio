"""Request and response bodies of the system admin API
(app/api/routers/admin.py)."""

from __future__ import annotations

import re
from datetime import datetime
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


class AlertMailStatus(BaseModel):
    # SwarmForge has the system mail server with its password.
    ready: bool
    sender: str | None
    host: str | None
    last_sent_at: datetime | None
    last_error: str | None


class AlertMailSet(_Strict):
    """PUT /v1/admin/monitoring/mail: the system mail's password, once, so
    SwarmForge can email alerts through it. With `send_to`, a test email."""

    password: str | None = Field(default=None, max_length=500)
    send_to: EmailStr | None = None


class AlertRecipients(BaseModel):
    emails: list[str]
    slack_webhook_set: bool
    webhook_set: bool
    # The default notification policy sends to these recipients.
    in_use: bool
    default_receiver: str | None
    email_enabled: bool
    last_delivery: AlertDelivery | None
    # SwarmForge emails the alerts through the system mail server
    # (app/api/alert_mail.py); `backup`: Grafana's own mail also sends the
    # API-down alert.
    via_swarmforge: bool = False
    backup: bool = False
    alert_mail: AlertMailStatus | None = None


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
    # Workflows that closed in the last 24 hours, by how they closed.
    closed_last_day: dict[str, int] = {}
    server_version: str | None = None
    namespace_description: str | None = None
    namespace_owner: str | None = None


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
    activity_id: str = ""
    type: str
    state: str
    paused: bool = False
    attempt: int
    maximum_attempts: int = 0
    last_failure: str | None
    scheduled_at: str | None = None
    last_started_at: str | None = None
    last_heartbeat_at: str | None = None
    next_attempt_at: str | None = None
    last_worker: str | None = None


class WorkflowDetail(WorkflowRead):
    pending_activities: list[PendingActivity]


class WorkflowPage(BaseModel):
    items: list[WorkflowRead]
    next_page_token: str | None


class WorkflowTerminate(_Strict):
    reason: str = Field(min_length=1, max_length=500)


class ResetPoint(BaseModel):
    # The completed workflow task to reset to, counted from the start.
    number: int
    event_id: int
    time: str | None
    # Steps (activity types) the run started right after this point.
    steps: list[str]


class WorkflowReset(_Strict):
    event_id: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=500)


class WorkflowResetDone(BaseModel):
    workflow_id: str
    new_run_id: str


class ActivityAction(_Strict):
    action: str = Field(pattern=r"^(pause|unpause|reset)$")


class TemporalSchedule(BaseModel):
    schedule_id: str
    workflow_type: str | None
    paused: bool
    note: str | None
    next_runs: list[str | None]
    last_run_at: str | None
    # When the schedule is a SwarmForge swarm's (swarmforge-schedule-<id>).
    swarmforge_schedule_id: str | None = None
    name: str | None = None
    swarm_id: str | None = None
    swarm_name: str | None = None
    org_id: str | None = None


# --- an organization's own sign-in (app/api/routers/org_identity.py) ---------------

_LDAP_NAME = r"^[A-Za-z0-9_.;-]{1,100}$"


class OrgInfo(BaseModel):
    id: str
    name: str
    primary_domain: str


class OrgIdentityProvider(BaseModel):
    id: str
    name: str
    kind: str
    state: str
    on_login_page: bool
    auto_create_users: bool
    # Settings that aren't secret (servers, base DN, issuer, client id).
    details: dict


class SharedIdentityProvider(BaseModel):
    id: str
    name: str
    kind: str
    on_login_page: bool


class OrgLoginSettings(BaseModel):
    password_login: bool
    external_login: bool
    mfa_required: bool
    # False: the deployment's default settings apply to this org.
    own_settings: bool


class OrgLoginSettingsUpdate(_Strict):
    password_login: bool | None = None
    external_login: bool | None = None
    mfa_required: bool | None = None


class OrgIdentityRead(BaseModel):
    # False when the Zitadel admin token isn't set up; then the rest is null.
    configured: bool
    org: OrgInfo | None = None
    login: OrgLoginSettings | None = None
    providers: list[OrgIdentityProvider] | None = None
    shared_providers: list[SharedIdentityProvider] | None = None
    # The OIDC scope that opens this org's own login page ("sign in as
    # this organization").
    sign_in_scope: str | None = None


class LdapProviderCreate(_Strict):
    name: str = Field(min_length=1, max_length=200)
    servers: list[str] = Field(min_length=1, max_length=5)
    start_tls: bool = False
    base_dn: str = Field(min_length=1, max_length=500)
    bind_dn: str = Field(min_length=1, max_length=500)
    bind_password: str = Field(min_length=1, max_length=500)
    user_object_classes: list[Annotated[str, Field(pattern=_LDAP_NAME)]] = Field(
        default_factory=lambda: ["user"], min_length=1, max_length=10
    )
    user_filters: list[Annotated[str, Field(pattern=_LDAP_NAME)]] = Field(
        default_factory=lambda: ["sAMAccountName", "mail"], min_length=1, max_length=10
    )
    timeout_seconds: int = Field(default=10, ge=1, le=60)
    id_attribute: str = Field(default="sAMAccountName", pattern=_LDAP_NAME)
    first_name_attribute: str = Field(default="givenName", pattern=_LDAP_NAME)
    last_name_attribute: str = Field(default="sn", pattern=_LDAP_NAME)
    display_name_attribute: str = Field(default="displayName", pattern=_LDAP_NAME)
    email_attribute: str = Field(default="mail", pattern=_LDAP_NAME)
    username_attribute: str = Field(default="sAMAccountName", pattern=_LDAP_NAME)
    root_ca_pem: str | None = Field(default=None, max_length=20000)
    # Make a SwarmForge user in this org on someone's first sign-in. They
    # start with no role; an org admin gives them one under Members.
    auto_create_users: bool = True

    @model_validator(mode="after")
    def _text_attributes(self) -> LdapProviderCreate:
        from app.admin.org_identity import binary_attribute_message, is_binary_ldap_attribute

        for name in (
            self.id_attribute,
            self.first_name_attribute,
            self.last_name_attribute,
            self.display_name_attribute,
            self.email_attribute,
            self.username_attribute,
        ):
            if is_binary_ldap_attribute(name):
                raise ValueError(binary_attribute_message(name))
        return self


class OidcProviderCreate(_Strict):
    name: str = Field(min_length=1, max_length=200)
    issuer: str = Field(min_length=1, max_length=500)
    client_id: str = Field(min_length=1, max_length=500)
    client_secret: str = Field(min_length=1, max_length=2000)
    scopes: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:/-]{1,100}$")]] = Field(
        default_factory=lambda: ["openid", "profile", "email"], min_length=1, max_length=20
    )
    id_token_mapping: bool = False
    auto_create_users: bool = True


class SamlProviderCreate(_Strict):
    name: str = Field(min_length=1, max_length=200)
    # One of the two: the address of the provider's metadata (read once
    # when the provider is added), or the metadata document itself.
    metadata_url: str | None = Field(default=None, min_length=1, max_length=200)
    metadata_xml: str | None = Field(default=None, min_length=1, max_length=500_000)
    binding: Literal["redirect", "post"] = "redirect"
    signed_requests: bool = False
    name_id_format: Literal["persistent", "email", "transient"] = "persistent"
    transient_mapping_attribute: str | None = Field(
        default=None, min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_.:/-]+$"
    )
    auto_create_users: bool = True

    @model_validator(mode="after")
    def _one_source(self) -> SamlProviderCreate:
        if (self.metadata_url is None) == (self.metadata_xml is None):
            raise ValueError("give either metadata_url or metadata_xml")
        if self.name_id_format == "transient" and not self.transient_mapping_attribute:
            raise ValueError("transient name ids need transient_mapping_attribute")
        return self


class LdapTest(_Strict):
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=500)


class LdapTestResult(BaseModel):
    ok: bool
    reason: str | None = None
    username: str | None = None
    email: str | None = None
    display_name: str | None = None
    # Whether that person already has a SwarmForge account linked to it.
    existing_user: bool | None = None


class SignInTestStart(BaseModel):
    ok: bool
    reason: str | None = None
    # Where to send the admin's browser: an address (OIDC, SAML redirect)
    # or a form to post (SAML POST binding).
    auth_url: str | None = None
    form_url: str | None = None
    form_fields: dict[str, str] | None = None


class SignInTestFinish(_Strict):
    # What the sign-in service added to the return address.
    intent_id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_-]+$")
    token: str = Field(min_length=1, max_length=4000)


class SignInTestResult(BaseModel):
    ok: bool
    reason: str | None = None
    username: str | None = None
    email: str | None = None
    display_name: str | None = None
    existing_user: bool | None = None
    # What the provider didn't send: "email", "name".
    missing: list[str] = []


class OidcCheckResult(BaseModel):
    ok: bool
    reason: str | None = None
    # The host the sign-in goes to (the provider's own login page).
    sign_in_host: str | None = None


# --- the system area: statistics, organizations, versions ----------------------


class StatTotals(BaseModel):
    # None: Zitadel's settings account isn't set up, so these can't be counted.
    organizations: int | None
    users: int | None
    personal_spaces: int
    swarms: int
    schedules_enabled: int
    runs_active: int


class StatWindow(BaseModel):
    runs: int
    succeeded: int
    failed: int
    cancelled: int
    active_spaces: int
    model_calls: int
    input_tokens: int
    output_tokens: int
    # Estimated from list prices; local models count 0, unknown prices none.
    cost_usd: float


class StatDay(BaseModel):
    day: str  # YYYY-MM-DD
    runs: int
    failed: int
    tokens: int
    cost_usd: float


class StatSpace(BaseModel):
    org_id: str
    name: str | None
    personal: bool
    runs: int
    failed: int
    tokens: int
    cost_usd: float


class StatModel(BaseModel):
    model: str
    calls: int
    tokens: int
    cost_usd: float


class SystemStats(BaseModel):
    days: int
    since: str
    timezone: str
    totals: StatTotals
    window: StatWindow
    daily: list[StatDay]
    top_spaces: list[StatSpace]
    top_models: list[StatModel]
    # Why organization and user counts are missing, when they are.
    identity_note: str | None = None


class SystemOrg(BaseModel):
    id: str
    name: str | None
    state: str  # active, inactive, removed, unknown
    domain: str | None
    created_at: str | None
    platform: bool
    swarms: int
    schedules_enabled: int
    runs_30d: int
    failed_30d: int
    tokens_30d: int
    cost_30d: float
    last_run_at: str | None


class SystemOrgs(BaseModel):
    organizations: list[SystemOrg]
    # Organizations Zitadel knows about only when its settings account is
    # set up; otherwise just the ones with data here, without names.
    names_available: bool
    note: str | None = None


class ComponentVersion(BaseModel):
    name: str  # swarmforge, postgres, temporal, zitadel, grafana
    installed: str | None
    # What this SwarmForge release installs (deploy/helm/swarmforge/values.yaml).
    pinned: str | None
    # True: the same; False: different; None: one of them isn't known.
    matches: bool | None
    detail: str | None = None


class SystemVersions(BaseModel):
    components: list[ComponentVersion]
    build: str | None


class InstanceDomain(BaseModel):
    domain: str
    primary: bool
    generated: bool


class SystemDeployment(BaseModel):
    """Where the deployment answers, for the system area's Deployment page."""

    trusted_issuers: list[str]
    can_add_domain_live: bool
    add_domain_command: str
    zitadel_domains: list[InstanceDomain] | None
    consoles: AdminConsoles


class MailCheck(MailUpdate):
    """POST /v1/admin/mail/check: the same settings as PUT /mail, tried
    from this server before they're saved. With `send_to`, a short test
    email goes there too; without it nothing is sent."""

    send_to: EmailStr | None = None


class MailChecked(BaseModel):
    ok: bool
    # Signed in, and (when asked) the test email was accepted by the server.
    sent: bool
    # Password-free: what went wrong and where to look.
    error: str | None
