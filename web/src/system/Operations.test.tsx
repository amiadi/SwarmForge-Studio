// The system area's monitoring and workflows pages, against a mocked API.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { recipientsBody } from "./Monitoring";
import { temporalLink } from "./Workflows";

beforeEach(() => {
  resetConfigForTests();
  sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + 600_000 }));
  localStorage.setItem("sf.adminMode", "on");
});

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

const ROOT = {
  ...SIGNED_IN,
  "/v1/me": { user_id: "u1", org_id: "org-1", roles: ["admin"], system_admin: true },
  "/v1/admin/overview": {
    services: [],
    attention: [],
    consoles: { zitadel: null, grafana: "https://grafana.sf.internal/", temporal_ui: "https://temporal.sf.internal" },
  },
  "/v1/admin/orgs": { organizations: [{ id: "org-1", name: "Acme" }], names_available: true, note: null },
};

const RECIPIENTS = {
  emails: ["ops@acme.example"],
  slack_webhook_set: true,
  webhook_set: false,
  in_use: true,
  default_receiver: "swarmforge",
  email_enabled: false,
  last_delivery: { at: "2026-12-20T10:00:00Z", error: null },
};

const MONITORING = {
  configured: true,
  health: { grafana: "ok", version: "13.3.3", datasources: { prometheus: { status: "ok", message: null }, loki: { status: "error", message: "down" } } },
  alerts: [
    { uid: "a1", title: "Runs failing", severity: "critical", summary: "Many runs fail", paused: false, firing: true, firing_since: "2026-12-20T09:00:00Z" },
    { uid: "a2", title: "Disk", severity: null, summary: null, paused: true, firing: false, firing_since: null },
  ],
  recipients: RECIPIENTS,
};

const series = (name: string) => ({ name, title: name, step_seconds: 60, points: [[1797760000, 1], [1797760060, 3]] });

describe("monitoring", () => {
  it("says when Grafana isn't connected", async () => {
    mockApi({ ...ROOT, "/v1/admin/monitoring": { configured: false, health: null, alerts: null, recipients: null } });
    renderAt("/system/monitoring");
    expect(await screen.findByText(/Grafana isn't connected to this server/)).toBeInTheDocument();
  });

  it("shows charts, alerts with links into Grafana, and pauses one after asking", async () => {
    const paused: unknown[] = [];
    mockApi({
      ...ROOT,
      "/v1/admin/monitoring": MONITORING,
      "/v1/admin/monitoring/series/runs_started": series("runs_started"),
      "/v1/admin/monitoring/series/runs_failed": series("runs_failed"),
      "/v1/admin/monitoring/series/llm_tokens": series("llm_tokens"),
      "/v1/admin/monitoring/series/model_latency_p95": { ...series("x"), points: [] },
      "/v1/admin/monitoring/series/api_requests": series("api_requests"),
      "/v1/admin/monitoring/series/api_errors": series("api_errors"),
      "/v1/admin/monitoring/alerts/a1/pause": (_p: string, init?: RequestInit) => {
        paused.push(JSON.parse(String(init?.body)));
        return { uid: "a1", title: "Runs failing", paused: true };
      },
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderAt("/system/monitoring");
    expect(await screen.findByRole("img", { name: "Runs started per minute" })).toBeInTheDocument();
    expect(await screen.findByText("No data in this range.")).toBeInTheDocument();
    const firing = screen.getByText("Runs failing").closest("li")!;
    expect(within(firing).getByText(/Firing since/)).toBeInTheDocument();
    expect(within(firing).getByRole("link", { name: /Open in Grafana/ })).toHaveAttribute(
      "href",
      "https://grafana.sf.internal/alerting/grafana/a1/view",
    );
    expect(within(screen.getByText("Disk").closest("li")!).getByText("Paused")).toBeInTheDocument();
    await userEvent.click(within(firing).getByRole("button", { name: "Pause" }));
    await waitFor(() => expect(paused).toEqual([{ paused: true }]));
    expect(screen.getByText(/There's no way to email alerts yet/)).toBeInTheDocument();
    expect(screen.getByText(/The installer gives Grafana the system mail/)).toBeInTheDocument();
  });

  it("lets SwarmForge email alerts with the system mail's password, once", async () => {
    const sent: unknown[] = [];
    mockApi({
      ...ROOT,
      "/v1/admin/monitoring": MONITORING,
      "/v1/admin/monitoring/series/runs_started": series("runs_started"),
      "/v1/admin/monitoring/series/runs_failed": series("runs_failed"),
      "/v1/admin/monitoring/series/llm_tokens": series("llm_tokens"),
      "/v1/admin/monitoring/series/model_latency_p95": series("x"),
      "/v1/admin/monitoring/series/api_requests": series("api_requests"),
      "/v1/admin/monitoring/series/api_errors": series("api_errors"),
      "/v1/admin/monitoring/mail": (_p: string, init?: RequestInit) => {
        sent.push(JSON.parse(String(init?.body)));
        return { ready: true, sender: "alerts@gmail.com", host: "smtp.gmail.com:465", last_sent_at: null, last_error: null };
      },
    });
    renderAt("/system/monitoring");
    await userEvent.click(await screen.findByRole("button", { name: "Set up with the system mail's password" }));
    await userEvent.type(screen.getByLabelText(/System mail password/), "abcd efgh");
    await userEvent.type(screen.getByLabelText(/Send a test email to/), "me@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Check and save" }));
    await waitFor(() => expect(sent).toEqual([{ password: "abcd efgh", send_to: "me@example.com" }]));
  });

  it("keeps a webhook that is set unless asked to remove it", () => {
    expect(recipientsBody("a@x.co\nb@x.co, c@x.co", "", "", RECIPIENTS, { slack: false, webhook: false })).toEqual({
      emails: ["a@x.co", "b@x.co", "c@x.co"],
      slack_webhook_url: null,
      webhook_url: null,
      keep_slack: true,
      keep_webhook: false,
    });
    expect(recipientsBody("", "", "", RECIPIENTS, { slack: true, webhook: false }).keep_slack).toBe(false);
    expect(recipientsBody("", "https://hooks.slack.com/services/x", "", RECIPIENTS, { slack: false, webhook: false }).keep_slack).toBe(false);
  });
});

const TEMPORAL = {
  healthy: true,
  namespace: "default",
  namespace_state: "registered",
  retention_days: 3,
  task_queue: "swarmforge-swarm",
  workers: { workflow: [{ identity: "worker-1@host", last_seen: "2026-12-20T10:00:00Z" }], activity: [{ identity: "worker-1@host", last_seen: null }] },
  running_workflows: 1,
  failed_last_day: 0,
};

const WF = {
  workflow_id: "swarmforge-run-r1-abc",
  run_id: "t1",
  type: "SwarmWorkflow",
  status: "running",
  task_queue: "swarmforge-swarm",
  started_at: "2026-12-20T09:00:00Z",
  closed_at: null,
  history_length: 12,
  swarmforge_run_id: "r1",
  org_id: "org-1",
};

describe("workflows", () => {
  it("builds the Temporal UI's address", () => {
    expect(temporalLink("https://t.example/", "default", { workflow_id: "a b", run_id: "r" })).toBe(
      "https://t.example/namespaces/default/workflows/a%20b/r/history",
    );
    expect(temporalLink(null, "default", { workflow_id: "a", run_id: "r" })).toBeNull();
  });

  it("shows workers and running workflows, and changes retention", async () => {
    const patched: unknown[] = [];
    mockApi({
      ...ROOT,
      "/v1/admin/temporal": (_p: string, init?: RequestInit) => {
        if (init?.method === "PATCH") {
          patched.push(JSON.parse(String(init.body)));
          return { ...TEMPORAL, retention_days: 7 };
        }
        return TEMPORAL;
      },
      "/v1/admin/workflows": { items: [WF], next_page_token: null },
    });
    renderAt("/system/workflows");
    // The overview tab: workers (one process takes both kinds) and the namespace.
    expect((await screen.findAllByText("worker-1@host")).length).toBe(2);
    expect(screen.getByText("Workflows: 1")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("How long finished workflows are kept"), "7");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(patched).toEqual([{ retention_days: 7 }]));

    await userEvent.click(screen.getByRole("tab", { name: /Workflows/ }));
    expect(await screen.findByRole("button", { name: "swarmforge-run-r1-abc" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Acme · The run/ })).toBeInTheDocument();
  });

  it("searches, pauses a failing step and runs a workflow again from a step", async () => {
    const asked: string[] = [];
    const sent: { path: string; body: unknown }[] = [];
    const post = (path: string, init?: RequestInit) => {
      sent.push({ path, body: JSON.parse(String(init?.body ?? "{}")) });
      return path.endsWith("/reset") ? { workflow_id: WF.workflow_id, new_run_id: "t2" } : { status: "ok" };
    };
    mockApi({
      ...ROOT,
      "/v1/admin/temporal": TEMPORAL,
      "/v1/admin/workflows": (path: string) => {
        asked.push(path);
        return { items: [WF], next_page_token: null };
      },
      "/v1/admin/workflows/swarmforge-run-r1-abc": {
        ...WF,
        pending_activities: [
          { activity_id: "7", type: "run_agent_turn", state: "scheduled", paused: false, attempt: 4, maximum_attempts: 10, last_failure: "model timed out" },
        ],
      },
      "/v1/admin/workflows/swarmforge-run-r1-abc/activities/7": post,
      "/v1/admin/workflows/swarmforge-run-r1-abc/reset-points": [
        { number: 2, event_id: 14, time: null, steps: ["run_agent_turn"] },
        { number: 1, event_id: 4, time: null, steps: [] },
      ],
      "/v1/admin/workflows/swarmforge-run-r1-abc/reset": post,
    });
    renderAt("/system/workflows?tab=workflows");
    await screen.findByRole("button", { name: "swarmforge-run-r1-abc" });
    await userEvent.selectOptions(screen.getByLabelText("Type"), "ScheduledRunWorkflow");
    await waitFor(() => expect(asked.some((p) => p.includes("type=ScheduledRunWorkflow"))).toBe(true));

    await userEvent.click(screen.getByRole("button", { name: "swarmforge-run-r1-abc" }));
    expect(await screen.findByText("Attempt 4 of 10")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Pause step" }));
    await waitFor(() => expect(sent[0]).toEqual({ path: "/v1/admin/workflows/swarmforge-run-r1-abc/activities/7", body: { action: "pause" } }));

    await userEvent.click(screen.getByRole("button", { name: "Run again from a step" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(await within(dialog).findByRole("radio", { name: /Point 2/ }));
    await userEvent.type(within(dialog).getByLabelText("Why? (kept in the audit log)"), "model was down");
    await userEvent.click(within(dialog).getByRole("button", { name: "Run again" }));
    await waitFor(() => expect(sent[1]).toEqual({ path: "/v1/admin/workflows/swarmforge-run-r1-abc/reset", body: { event_id: 14, reason: "model was down" } }));
    expect(await within(dialog).findByText(/Its new Temporal run: t2/)).toBeInTheDocument();
  });

  it("lists schedules with their swarm, and runs one now", async () => {
    const fired: string[] = [];
    mockApi({
      ...ROOT,
      "/v1/admin/temporal": TEMPORAL,
      "/v1/admin/temporal/schedules": [
        { schedule_id: "swarmforge-schedule-s1", workflow_type: "ScheduledRunWorkflow", paused: false, note: null, next_runs: ["2026-12-21T07:00:00Z"], last_run_at: null, swarmforge_schedule_id: "s1", name: "mornings", swarm_id: "w1", swarm_name: "Daily digest", org_id: "org-1" },
      ],
      "/v1/admin/temporal/schedules/swarmforge-schedule-s1/trigger": (path: string) => {
        fired.push(path);
        return { status: "triggered" };
      },
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderAt("/system/workflows?tab=schedules");
    expect(await screen.findByText("Daily digest")).toBeInTheDocument();
    expect(screen.getByText("On")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() => expect(fired).toEqual(["/v1/admin/temporal/schedules/swarmforge-schedule-s1/trigger"]));
  });

  it("opens a workflow from a run's page, and terminates it with a reason", async () => {
    const stopped: { path: string; body: unknown }[] = [];
    mockApi({
      ...ROOT,
      "/v1/admin/temporal": { ...TEMPORAL, workers: { workflow: [], activity: [] } },
      "/v1/admin/workflows": { items: [], next_page_token: null },
      "/v1/admin/workflows/swarmforge-run-r1-abc": {
        ...WF,
        pending_activities: [{ type: "run_agent_turn", state: "started", attempt: 3, last_failure: "model timed out" }],
      },
      "/v1/admin/workflows/swarmforge-run-r1-abc/terminate": (path: string, init?: RequestInit) => {
        stopped.push({ path, body: JSON.parse(String(init?.body)) });
        return { workflow_id: WF.workflow_id, status: "terminated" };
      },
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderAt("/system/workflows?workflow=swarmforge-run-r1-abc");
    expect(await screen.findByText("No worker is connected: new runs won't start.")).toBeInTheDocument();
    expect(await screen.findByText("model timed out")).toBeInTheDocument();
    expect(screen.getByText("Attempt 3")).toBeInTheDocument();
    const links = screen.getAllByRole("link", { name: /Open in Temporal/ });
    expect(links[links.length - 1]).toHaveAttribute(
      "href",
      "https://temporal.sf.internal/namespaces/default/workflows/swarmforge-run-r1-abc/t1/history",
    );
    const terminate = screen.getByRole("button", { name: "Terminate now" });
    expect(terminate).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Why? (kept in the audit log)"), "stuck for a day");
    await userEvent.click(terminate);
    await waitFor(() => expect(stopped).toEqual([{ path: "/v1/admin/workflows/swarmforge-run-r1-abc/terminate", body: { reason: "stuck for a day" } }]));
    expect(await screen.findByText("Request sent.")).toBeInTheDocument();
  });
});

describe("a run's page, for a system admin", () => {
  it("links to its workflow in the system area, and not for anyone else", async () => {
    const run = {
      id: "r1",
      org_id: "org-1",
      swarm_id: "s1",
      swarm_name: "Triage",
      task: "t",
      status: "succeeded",
      temporal_workflow_id: "swarmforge-run-r1-abc",
      result: "ok",
      error: null,
      created_at: "2026-12-16T10:00:00Z",
      updated_at: "2026-12-16T10:01:00Z",
    };
    mockApi({ ...ROOT, "/v1/runs/r1": run, "/v1/runs/r1/timeline": [] });
    const { unmount } = renderAt("/runs/r1");
    expect(await screen.findByRole("link", { name: "In system workflows" })).toHaveAttribute(
      "href",
      "/system/workflows?workflow=swarmforge-run-r1-abc",
    );
    unmount();
    vi.restoreAllMocks();
    mockApi({ ...SIGNED_IN, "/v1/runs/r1": run, "/v1/runs/r1/timeline": [] });
    renderAt("/runs/r1");
    expect(await screen.findByText("ok")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "In system workflows" })).not.toBeInTheDocument();
  });
});
