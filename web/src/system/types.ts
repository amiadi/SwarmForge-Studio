// What the system admin API answers (app/admin/schemas.py).

export type HealthStatus = "ok" | "degraded" | "unavailable" | "not_configured";

export interface ServiceStatus {
  name: string;
  status: HealthStatus;
  detail: string | null;
}

export interface AttentionItem {
  code: string;
  message: string;
}

export interface Consoles {
  zitadel: string | null;
  grafana: string | null;
  temporal_ui: string | null;
}

export interface AdminOverview {
  services: ServiceStatus[];
  attention: AttentionItem[];
  consoles: Consoles;
}

export interface StatDay {
  day: string;
  runs: number;
  failed: number;
  tokens: number;
  cost_usd: number;
}

export interface StatSpace {
  org_id: string;
  name: string | null;
  personal: boolean;
  runs: number;
  failed: number;
  tokens: number;
  cost_usd: number;
}

export interface StatModel {
  model: string;
  calls: number;
  tokens: number;
  cost_usd: number;
}

export interface SystemStats {
  days: number;
  since: string;
  timezone: string;
  totals: {
    organizations: number | null;
    users: number | null;
    personal_spaces: number;
    swarms: number;
    schedules_enabled: number;
    runs_active: number;
  };
  window: {
    runs: number;
    succeeded: number;
    failed: number;
    cancelled: number;
    active_spaces: number;
    model_calls: number;
    input_tokens: number;
    output_tokens: number;
    cost_usd: number;
  };
  daily: StatDay[];
  top_spaces: StatSpace[];
  top_models: StatModel[];
  identity_note: string | null;
}

export interface SystemOrg {
  id: string;
  name: string | null;
  state: "active" | "inactive" | "removed" | "unknown";
  domain: string | null;
  created_at: string | null;
  platform: boolean;
  swarms: number;
  schedules_enabled: number;
  runs_30d: number;
  failed_30d: number;
  tokens_30d: number;
  cost_30d: number;
  last_run_at: string | null;
}

export interface SystemOrgs {
  organizations: SystemOrg[];
  names_available: boolean;
  note: string | null;
}

export interface ComponentVersion {
  name: string;
  installed: string | null;
  pinned: string | null;
  matches: boolean | null;
  detail: string | null;
}

export interface SystemVersions {
  components: ComponentVersion[];
  build: string | null;
}

export interface SystemDeployment {
  trusted_issuers: string[];
  can_add_domain_live: boolean;
  add_domain_command: string;
  zitadel_domains: { domain: string; primary: boolean; generated: boolean }[] | null;
  consoles: Consoles;
}

export interface AlertRule {
  uid: string;
  title: string;
  severity: string | null;
  summary: string | null;
  paused: boolean;
  firing: boolean;
  firing_since: string | null;
}

export interface AlertRecipients {
  emails: string[];
  slack_webhook_set: boolean;
  webhook_set: boolean;
  in_use: boolean;
  default_receiver: string | null;
  email_enabled: boolean;
  last_delivery: { at: string | null; error: string | null } | null;
  via_swarmforge?: boolean;
  backup?: boolean;
  alert_mail?: AlertMailStatus | null;
}

export interface AlertMailStatus {
  ready: boolean;
  sender: string | null;
  host: string | null;
  last_sent_at: string | null;
  last_error: string | null;
}

export interface MonitoringRead {
  configured: boolean;
  health: {
    grafana: string;
    version: string | null;
    datasources: Record<string, { status: string; message: string | null }>;
  } | null;
  alerts: AlertRule[] | null;
  recipients: AlertRecipients | null;
}

export interface Series {
  name: string;
  title: string;
  step_seconds: number;
  points: [number, number][];
}

export interface TemporalRead {
  healthy: boolean;
  namespace: string;
  namespace_state: string;
  retention_days: number | null;
  task_queue: string;
  workers: Record<string, { identity: string; last_seen: string | null }[]>;
  running_workflows: number;
  failed_last_day: number;
  closed_last_day?: Record<string, number>;
  server_version?: string | null;
  namespace_description?: string | null;
  namespace_owner?: string | null;
}

export interface WorkflowRead {
  workflow_id: string;
  run_id: string;
  type: string;
  status: string;
  task_queue: string;
  started_at: string | null;
  closed_at: string | null;
  history_length: number;
  swarmforge_run_id: string | null;
  org_id: string | null;
}

export interface PendingActivity {
  activity_id?: string;
  type: string;
  state: string;
  paused?: boolean;
  attempt: number;
  maximum_attempts?: number;
  last_failure: string | null;
  scheduled_at?: string | null;
  last_started_at?: string | null;
  last_heartbeat_at?: string | null;
  next_attempt_at?: string | null;
  last_worker?: string | null;
}

export interface WorkflowDetail extends WorkflowRead {
  pending_activities: PendingActivity[];
}

export interface ResetPoint {
  number: number;
  event_id: number;
  time: string | null;
  steps: string[];
}

export interface TemporalSchedule {
  schedule_id: string;
  workflow_type: string | null;
  paused: boolean;
  note: string | null;
  next_runs: (string | null)[];
  last_run_at: string | null;
  swarmforge_schedule_id: string | null;
  name: string | null;
  swarm_id: string | null;
  swarm_name: string | null;
  org_id: string | null;
}

export interface IntegrationApp {
  provider: string;
  display_name: string;
  enabled: boolean;
  available: boolean;
  source: "admin" | "environment" | "none";
  client_id: string | null;
  has_client_secret: boolean;
  uses_signing_secret: boolean;
  has_signing_secret: boolean;
  redirect_uri: string;
  events_url: string | null;
  tools: string[];
  scopes: string[];
  products?: string[] | null;
  product_choices?: { id: string; name: string }[] | null;
  create_app_url?: string | null;
  setup_script?: string | null;
  extra_redirect_uris?: string[];
  manifest?: Record<string, unknown> | null;
  public_address?: boolean;
  connected_users: number;
  updated_by: string | null;
  updated_at: string | null;
}

export interface IntegrationAddress {
  public_base_url: string;
  source: "admin" | "environment" | "default";
  environment_value: string | null;
  return_origins: string[];
  environment_return_origins: string[];
  callback_urls: Record<string, string>;
  slack_events_url: string;
  updated_by: string | null;
  updated_at: string | null;
}

export interface WorkflowPage {
  items: WorkflowRead[];
  next_page_token: string | null;
}
