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
  version: number;
  created_at: string;
  updated_at: string;
}

export type RunStatus = "pending" | "running" | "completed" | "failed" | "cancelled";

export interface Run {
  id: string;
  org_id: string;
  swarm_id: string;
  task: string;
  status: RunStatus;
  result: string | null;
  error: string | null;
  credential_id?: string | null;
  swarm_version?: number | null;
  started_by?: string | null;
  trigger?: string | null;
  swarm_name?: string | null;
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
  kind: "tool" | "connected";
  description: string;
  permissions: string[];
  allowed: boolean;
  refusal: string | null;
  stale: boolean;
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
