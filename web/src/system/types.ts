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
