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

export interface WorkflowDetail extends WorkflowRead {
  pending_activities: { type: string; state: string; attempt: number; last_failure: string | null }[];
}

export interface WorkflowPage {
  items: WorkflowRead[];
  next_page_token: string | null;
}
