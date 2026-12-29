// The API's shapes (app/api/schemas.py and the routers), as the
// interface reads them.

export interface Me {
  user_id: string;
  org_id: string;
  roles: string[];
  system_admin: boolean;
}

export interface Space {
  id: string;
  name: string;
  roles: string[];
  personal: boolean;
  home: boolean;
}

export interface Agent {
  name: string;
  model: string;
  system_prompt: string;
  tool_names: string[];
  max_tool_rounds: number;
  router_name?: string | null;
}

export interface Swarm {
  id: string;
  org_id: string;
  name: string;
  description: string | null;
  agents: Agent[];
  max_steps: number;
  // Older servers leave it out.
  turn_timeout_seconds?: number;
  version: number;
  created_at: string;
  updated_at: string;
  // Who reaches it (app/api/access.py). Older servers leave these out.
  visibility?: Visibility;
  org_level?: OrgLevel;
  owner_team_id?: string | null;
  sponsor_id?: string | null;
  my_access?: SwarmLevel | null;
}

export type RunStatus = "pending" | "running" | "succeeded" | "failed" | "cancelled";

// A run's model calls added up by the server (GET /v1/runs/{id} only).
export interface RunUsage {
  model_calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  priced_calls: number;
}

export interface Run {
  id: string;
  org_id: string;
  swarm_id: string;
  task: string;
  status: RunStatus;
  temporal_workflow_id?: string | null;
  result: string | null;
  error: string | null;
  credential_id?: string | null;
  swarm_version?: number | null;
  started_by?: string | null;
  trigger?: string | null;
  schedule_id?: string | null;
  swarm_name?: string | null;
  // False when the caller may see the result but not the steps.
  trace_visible?: boolean | null;
  usage?: RunUsage | null;
  created_at: string;
  updated_at: string;
}

export interface RunEvent {
  id: number;
  run_id: string;
  type: string;
  agent?: string | null;
  step?: number | null;
  attempt: number;
  created_at: string;
  data: Record<string, unknown>;
}

export interface Tool {
  name: string;
  kind: "tool" | "connected" | "email";
  description: string;
  permissions: string[];
  allowed: boolean;
  refusal: string | null;
  stale: boolean;
}

export type MailSecurity = "starttls" | "tls" | "none";

export interface MailAccount {
  id: string;
  org_id: string;
  from_address: string;
  display_name: string | null;
  username: string;
  has_password: boolean;
  secret_hint: string | null;
  smtp_host: string;
  smtp_port: number;
  smtp_security: MailSecurity;
  send_enabled: boolean;
  allowed_recipients: string[];
  imap_host: string | null;
  imap_port: number;
  imap_security: MailSecurity;
  imap_folder: string;
  read_enabled: boolean;
  created_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface MailCheckSide {
  ok: boolean;
  error: string | null;
}

export interface MailCheck {
  smtp: MailCheckSide;
  imap: MailCheckSide | null;
}

export interface ModelKey {
  id: string;
  name: string;
  kind: "api_key" | "local";
  provider: string | null;
  api_base: string | null;
  has_api_key: boolean;
  secret_hint: string | null;
  is_default: boolean;
  created_by: string | null;
  last_used_at: string | null;
  created_at: string;
}

export interface ModelKeyCheck {
  ok: boolean;
  models: string[];
  error: string | null;
}

export interface Provider {
  name: string;
  display_name: string;
  configured: boolean;
  supports_events: boolean;
  supports_sync: boolean;
  tools: string[];
  connected: boolean;
}

export interface UserConnection {
  id: string;
  provider: string;
  account_name: string;
  scopes: string[];
  expires_at: string | null;
  last_synced_at: string | null;
  created_at: string;
}

export interface IntegrationUpdate {
  id: string;
  provider: string;
  event_type: string;
  summary: string;
  occurred_at: string | null;
  received_at: string;
}

export interface OrgConnection {
  id: string;
  kind: "github" | "slack" | "webhook_outbound" | "webhook_inbound";
  name: string;
  config: Record<string, unknown>;
  created_at: string;
}

export interface Account {
  user_id: string;
  login_name: string | null;
  display_name: string | null;
  email: string | null;
  email_verified: boolean;
  methods: string[];
  has_password: boolean;
}

export interface SignedInPlace {
  id: string;
  created_at: string | null;
  last_used_at: string | null;
  user_agent: string | null;
  ip: string | null;
}

export type MemberRole = "admin" | "editor" | "viewer";

export interface Member {
  user_id: string;
  grant_id: string;
  role: MemberRole;
  roles: string[];
  email: string | null;
  username: string | null;
  display_name: string | null;
  state: string;
  is_you: boolean;
  system_admin: boolean;
}

export interface MemberInvited extends Member {
  created: boolean;
  invite_link: string | null;
}

export interface MemberHandedOver {
  new_admin: Member;
  you: Member;
}

export interface ToolPolicy {
  org_id: string;
  allowed_tools: string[] | null;
  denied_tools: string[];
  denied_permissions: string[];
  max_timeout_seconds: number | null;
  max_output_chars: number | null;
  allowed_hosts: string[] | null;
  updated_at: string | null;
  updated_by: string | null;
}

export interface AuditEvent {
  id: string;
  org_id: string;
  seq: number;
  created_at: string;
  actor_type: string;
  actor_id: string | null;
  action: string;
  outcome: string;
  resource_type: string | null;
  resource_id: string | null;
  ip_address: string | null;
  user_agent: string | null;
  details: Record<string, unknown>;
  prev_hash: string;
  hash: string;
}

export interface AuditChain {
  ok: boolean;
  events_checked: number;
  head_seq: number | null;
  head_hash: string | null;
  first_invalid_seq: number | null;
  reason: string | null;
}

export interface OrgConnectionCreated extends OrgConnection {
  webhook_token?: string | null;
}

export type ScheduleKind = "once" | "daily" | "weekly" | "monthly" | "cron";

/** When a schedule fires; `days` are 0 (Sunday) to 6. */
export interface ScheduleSpec {
  kind: ScheduleKind;
  time?: string;
  date?: string;
  days?: number[];
  day?: number;
  cron?: string;
}

export interface Schedule {
  id: string;
  org_id: string;
  swarm_id: string;
  name: string;
  task: string;
  spec: ScheduleSpec;
  timezone: string;
  credential_id: string | null;
  enabled: boolean;
  created_by: string | null;
  last_run_id: string | null;
  last_fired_at: string | null;
  last_error: string | null;
  last_run_status?: RunStatus | null;
  next_runs: string[];
  scheduler: "ok" | "missing" | "unreachable";
  created_at: string;
  updated_at: string;
}

// Personal API keys (`/v1/api-keys`, app/api/api_keys.py). The key
// itself comes back only once, in `ApiKeyCreated.key`.
export interface ApiKey {
  id: string;
  org_id: string;
  user_id: string;
  name: string;
  prefix: string;
  role: MemberRole;
  expires_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  created_at: string;
  active: boolean;
}

export interface ApiKeyCreated extends ApiKey {
  key: string;
}

// Teams and access to each swarm (`/v1/teams`, `/v1/swarms/{id}/access`,
// `/v1/access`; app/api/access.py).
export type SwarmLevel = "view" | "run" | "edit" | "own";
export type Visibility = "private" | "org" | "restricted";
export type OrgLevel = "view" | "run" | "edit" | "by_role";

export interface TeamMember {
  user_id: string;
  maintainer: boolean;
  added_by: string | null;
  created_at: string;
}

export interface Team {
  id: string;
  org_id: string;
  name: string;
  description: string | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
  member_count: number;
  my_membership: "maintainer" | "member" | null;
  members?: TeamMember[] | null;
  swarm_count: number;
}

export interface Grant {
  id: string;
  principal_type: "user" | "team" | "org";
  principal_id: string;
  level: SwarmLevel;
  expires_at: string | null;
  reason: string | null;
  granted_by: string | null;
  created_at: string;
  active: boolean;
}

export interface AccessSource {
  kind: "grant" | "sponsor" | "owner_team" | "maintainer" | "org_default" | "admin" | "personal";
  level: SwarmLevel;
  detail: Record<string, unknown>;
}

export interface SwarmAccess {
  swarm_id: string;
  visibility: Visibility;
  org_level: OrgLevel;
  owner_team_id: string | null;
  sponsor_id: string | null;
  my_access: SwarmLevel | null;
  my_sources: AccessSource[];
  my_uncapped: SwarmLevel | null;
  can_manage: boolean;
  grants: Grant[];
}

export interface PersonAccess {
  user_id: string;
  role: string | null;
  level: SwarmLevel | null;
  sources: AccessSource[];
}

export interface SwarmEffective {
  swarm_id: string;
  people: PersonAccess[];
  everyone_else: Record<string, SwarmLevel | null>;
}

export interface SwarmDirectoryEntry {
  swarm_id: string;
  name: string;
  visibility: Visibility;
  owner_team_id: string | null;
  sponsor_id: string | null;
  my_access: SwarmLevel | null;
}

// An organization's own sign-in (/v1/org/identity, org admins only).
export interface OrgIdentityProvider {
  id: string;
  name: string;
  kind: "ldap" | "oidc" | "saml" | string;
  state: string;
  on_login_page: boolean;
  auto_create_users: boolean;
  details: Record<string, unknown>;
}

export interface SharedIdentityProvider {
  id: string;
  name: string;
  kind: string;
  on_login_page: boolean;
}

export interface OrgLoginSettings {
  password_login: boolean;
  external_login: boolean;
  mfa_required: boolean;
  own_settings: boolean;
}

export interface OrgIdentity {
  configured: boolean;
  org: { id: string; name: string; primary_domain: string } | null;
  login: OrgLoginSettings | null;
  providers: OrgIdentityProvider[] | null;
  shared_providers: SharedIdentityProvider[] | null;
  sign_in_scope: string | null;
}

export interface LdapTestResult {
  ok: boolean;
  reason: string | null;
  username: string | null;
  email: string | null;
  display_name: string | null;
  existing_user: boolean | null;
}

export interface SignInTestStart {
  ok: boolean;
  reason: string | null;
  auth_url: string | null;
  form_url: string | null;
  form_fields: Record<string, string> | null;
}

export interface SignInTestResult {
  ok: boolean;
  reason: string | null;
  username: string | null;
  email: string | null;
  display_name: string | null;
  existing_user: boolean | null;
  missing: string[];
}

export interface OidcCheckResult {
  ok: boolean;
  reason: string | null;
  sign_in_host: string | null;
}

export type SignupKind = "individual" | "org";

// An outside check the system admin turned on for sign-up.
export interface SignupCaptcha {
  provider: "turnstile" | "recaptcha";
  site_key: string;
}

// GET /v1/signup: what the sign-up page offers. No kinds: closed.
export interface SignupInfo {
  open: boolean;
  kinds: SignupKind[];
  terms_url: string | null;
  privacy_url: string | null;
  terms_version: string;
  captcha?: SignupCaptcha | null;
}

// GET /v1/attention: what needs the person in this space (the home page).
export type AttentionKind =
  | "run_failed"
  | "schedule_paused"
  | "schedule_failing"
  | "api_key_expiring"
  | "swarm_no_sponsor";

export interface AttentionItem {
  key: string;
  kind: AttentionKind;
  severity: "high" | "medium" | "low";
  at: string;
  target_id: string;
  name: string | null;
  swarm_id: string | null;
  swarm_name: string | null;
  detail: string | null;
  extra: Record<string, string>;
}

export interface AttentionList {
  items: AttentionItem[];
  dismissed: number;
}

// GET /v1/swarms/{id}/readiness: whether the caller can run it now.
export interface ReadinessMissing {
  code: "no_access" | "no_agents" | "no_model_key" | "no_default_key" | "key_not_found" | "tool_refused";
  detail: string | null;
  fix: string;
  can_fix: boolean;
}

export interface Readiness {
  ready: boolean;
  level: string | null;
  missing: ReadinessMissing[];
}

// The "Collaboration tools" area (app/api/routers/collab.py).
/** A label in both languages: [Hebrew, English]. */
export type Pair = [string, string];

export interface CollabField {
  name: string;
  label: Pair;
  kind: "text" | "textarea" | "select" | "datetime";
  required: boolean;
  options: [string, Pair][];
  options_from: string | null;
  from_parent: boolean;
  options_for_target?: boolean;
}

export interface CollabAction {
  id: string;
  label: Pair;
  on: "collection" | "item";
  fields: CollabField[];
  applies_to: string[];
  confirm: Pair | null;
}

export interface CollabCollection {
  id: string;
  label: Pair;
  icon: string;
  searchable: boolean;
  hidden: boolean;
  needs_query: boolean;
}

export type CollabLayout = "docs" | "chat" | "issues" | "mail" | "code";

export interface CollabTool {
  id: string;
  name: string;
  provider: string;
  vendor: string;
  configured: boolean;
  /** Why the organization keeps the person from this tool, if it does. */
  org_blocked?: string | null;
  /** The connection's Atlassian site isn't one the organization allows. */
  site_blocked?: boolean;
  /** Connected to the service, but this tool isn't on the connection: why. */
  unavailable_reason?: string | null;
  /** The person can connect with their own API token instead of the app. */
  token_connect?: boolean;
  connected: boolean;
  connection_id: string | null;
  account_name: string | null;
  live: "push" | "poll" | null;
  last_synced_at: string | null;
  layout: CollabLayout;
  home_label: Pair;
  collections: CollabCollection[];
  actions: CollabAction[];
  not_granted: string[];
}

export interface CollabItem {
  id: string;
  title: string;
  kind: string;
  subtitle: string | null;
  url: string | null;
  updated_at: string | null;
  opens: string | null;
  status: string | null;
  status_tone: string | null;
  author: string | null;
  unread: boolean;
}

export interface CollabComment {
  id: string | null;
  author: string;
  body: string;
  at: string | null;
}

export interface CollabDetail {
  id: string;
  kind: string;
  title: string;
  body: string;
  url: string | null;
  facts: { key: string; value: string }[];
  comments: CollabComment[];
  status: string | null;
  status_tone: string | null;
}

export interface CollabUpdate {
  id: string;
  provider: string;
  event_type: string;
  summary: string;
  occurred_at: string | null;
  received_at: string;
  open: { tool: string; kind: string; id: string } | null;
}

export interface CollabResult {
  message: Pair;
  item_id: string | null;
  item_kind: string | null;
  url: string | null;
}

export interface OrgCollabSettings {
  disabled_tools: string[];
  atlassian_sites: string[];
  microsoft_tenant: string | null;
  microsoft_client_id: string | null;
  has_microsoft_secret: boolean;
  microsoft_redirect_uris: string[];
  microsoft_setup_script: string;
  microsoft_admin_consent_url: string | null;
  tools: { id: string; name: string; vendor: string }[];
  updated_by: string | null;
  updated_at: string | null;
}
