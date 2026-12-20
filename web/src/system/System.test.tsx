// The system area (admin mode), against a mocked API.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { matchesOrg } from "./Orgs";
import type { SystemOrg } from "./types";

beforeEach(() => {
  resetConfigForTests();
  sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + 600_000 }));
});

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

const ROOT = {
  ...SIGNED_IN,
  "/v1/me": { user_id: "u1", org_id: "org-1", roles: ["admin"], system_admin: true },
  "/v1/runs": [],
  "/v1/swarms": [],
  "/v1/model-credentials": [],
};

const CONSOLES = {
  zitadel: "https://auth.sf.internal/ui/console",
  grafana: "https://grafana.sf.internal",
  temporal_ui: "https://temporal.sf.internal",
};

const OVERVIEW = {
  services: [
    { name: "api", status: "ok", detail: null },
    { name: "postgres", status: "ok", detail: null },
    { name: "temporal", status: "degraded", detail: "no workers polling" },
    { name: "zitadel", status: "ok", detail: null },
    { name: "grafana", status: "ok", detail: "13.3.3" },
    { name: "mail", status: "not_configured", detail: null },
  ],
  attention: [
    { code: "no_workers", message: "no worker is taking runs" },
    { code: "alert_firing", message: "Runs failing" },
  ],
  consoles: CONSOLES,
};

const day = (d: string, runs: number, failed = 0, tokens = 0) => ({ day: d, runs, failed, tokens, cost_usd: 0 });
const STATS = {
  days: 14,
  since: "2026-12-07T00:00:00Z",
  timezone: "UTC",
  totals: { organizations: 3, users: 42, personal_spaces: 1, swarms: 5, schedules_enabled: 2, runs_active: 1 },
  window: {
    runs: 10,
    succeeded: 6,
    failed: 2,
    cancelled: 0,
    active_spaces: 2,
    model_calls: 20,
    input_tokens: 1000,
    output_tokens: 500,
    cost_usd: 0.42,
  },
  daily: [day("2026-12-19", 4, 1, 700), day("2026-12-20", 6, 1, 800)],
  top_spaces: [{ org_id: "org-1", name: "Acme", personal: false, runs: 9, failed: 2, tokens: 1400, cost_usd: 0.4 }],
  top_models: [{ model: "gpt-x", calls: 20, tokens: 1500, cost_usd: 0.42 }],
  identity_note: null,
};

const org = (over: Partial<SystemOrg>): SystemOrg => ({
  id: "o1",
  name: "Acme",
  state: "active",
  domain: "acme.example",
  created_at: "2026-12-01T00:00:00Z",
  platform: false,
  swarms: 2,
  schedules_enabled: 1,
  runs_30d: 5,
  failed_30d: 1,
  tokens_30d: 1000,
  cost_30d: 0.1,
  last_run_at: "2026-12-19T10:00:00Z",
  ...over,
});

describe("admin mode", () => {
  it("shows the switch only to a system admin, and the system menu only once it's on", async () => {
    mockApi(ROOT);
    renderAt("/");
    const toggle = await screen.findByRole("button", { name: /System admin mode/ });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("link", { name: "System overview" })).not.toBeInTheDocument();

    mockApi({ ...ROOT, "/v1/admin/overview": OVERVIEW, "/v1/admin/stats": STATS });
    await userEvent.click(toggle);
    expect(await screen.findByRole("heading", { name: "System overview" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "System overview" })).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("You're in system admin mode");
    expect(localStorage.getItem("sf.adminMode")).toBe("on");

    await userEvent.click(screen.getByRole("button", { name: "Leave system admin mode" }));
    await waitFor(() => expect(screen.queryByRole("note")).not.toBeInTheDocument());
    expect(localStorage.getItem("sf.adminMode")).toBeNull();
  });

  it("has no switch for anyone else", async () => {
    mockApi({ ...SIGNED_IN, "/v1/runs": [], "/v1/swarms": [], "/v1/model-credentials": [] });
    renderAt("/");
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByRole("button", { name: /System admin mode/ })).not.toBeInTheDocument();
  });

  it("tells someone who isn't a system admin that the page isn't theirs", async () => {
    mockApi(SIGNED_IN);
    renderAt("/system");
    expect(await screen.findByText(/This page is for system admins only/)).toBeInTheDocument();
  });

  it("turns on by itself when a system page is opened", async () => {
    mockApi({ ...ROOT, "/v1/admin/orgs": { organizations: [], names_available: true, note: null }, "/v1/admin/overview": OVERVIEW });
    renderAt("/system/orgs");
    expect(await screen.findByRole("heading", { name: "Organizations" })).toBeInTheDocument();
    await waitFor(() => expect(localStorage.getItem("sf.adminMode")).toBe("on"));
  });
});

describe("system overview", () => {
  it("puts what needs attention first, then health, then use", async () => {
    localStorage.setItem("sf.adminMode", "on");
    mockApi({ ...ROOT, "/v1/admin/overview": OVERVIEW, "/v1/admin/stats": STATS });
    renderAt("/system");
    const attention = await screen.findByRole("heading", { name: "What needs attention" });
    const panel = attention.closest("section")!;
    expect(within(panel).getByRole("status")).toHaveTextContent("2 things need attention");
    expect(within(panel).getByText(/No worker is taking runs from Temporal/)).toBeInTheDocument();
    expect(within(panel).getByText("Alert firing: Runs failing")).toBeInTheDocument();
    const fixes = within(panel).getAllByRole("link", { name: "Fix" });
    expect(fixes.map((a) => a.getAttribute("href"))).toEqual(["/system/workflows", "/system/monitoring"]);

    expect(screen.getAllByText("Run engine (Temporal)").length).toBeGreaterThan(1); // status line and tile
    expect(screen.getByText("Partly working")).toBeInTheDocument();
    expect(screen.getByText("Not set up")).toBeInTheDocument();

    expect(await screen.findByText("42")).toBeInTheDocument();
    expect(screen.getByText("25%")).toBeInTheDocument(); // 2 failed of 8 finished
    expect(screen.getByRole("img", { name: "Runs per day" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Acme" })).toBeInTheDocument();
    expect(screen.getByText("gpt-x")).toBeInTheDocument();
  });

  it("says when everything works, and asks for another range", async () => {
    localStorage.setItem("sf.adminMode", "on");
    const asked: string[] = [];
    mockApi({
      ...ROOT,
      "/v1/admin/overview": { ...OVERVIEW, attention: [] },
      "/v1/admin/stats": (path: string) => {
        asked.push(path);
        return STATS;
      },
    });
    renderAt("/system");
    expect(await screen.findByText("Everything works. Nothing needs attention right now.")).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "30 days" }));
    await waitFor(() => expect(asked.some((p) => p.includes("days=30"))).toBe(true));
    expect(asked[0]).toMatch(/tz=/);
  });

  it("says why organization counts are missing", async () => {
    localStorage.setItem("sf.adminMode", "on");
    mockApi({
      ...ROOT,
      "/v1/admin/overview": OVERVIEW,
      "/v1/admin/stats": { ...STATS, totals: { ...STATS.totals, organizations: null, users: null }, identity_note: "needs the settings account" },
    });
    renderAt("/system");
    expect(await screen.findByText(/Organization and user counts are missing: needs the settings account/)).toBeInTheDocument();
  });
});

describe("organizations", () => {
  it("filters by text and by use", () => {
    expect(matchesOrg(org({}), "acme", "all")).toBe(true);
    expect(matchesOrg(org({}), "example", "all")).toBe(true);
    expect(matchesOrg(org({}), "zzz", "all")).toBe(false);
    expect(matchesOrg(org({ runs_30d: 0 }), "", "idle")).toBe(true);
    expect(matchesOrg(org({ runs_30d: 0, state: "inactive" }), "", "idle")).toBe(false);
    expect(matchesOrg(org({ state: "inactive" }), "", "inactive")).toBe(true);
    expect(matchesOrg(org({ runs_30d: 0 }), "", "active")).toBe(false);
  });

  it("lists every organization and opens one's details", async () => {
    localStorage.setItem("sf.adminMode", "on");
    mockApi({
      ...ROOT,
      "/v1/admin/overview": OVERVIEW,
      "/v1/admin/orgs": {
        organizations: [org({ platform: true, name: "SwarmForge Platform", id: "plat" }), org({}), org({ id: "o2", name: "Idle Ltd", runs_30d: 0, last_run_at: null })],
        names_available: true,
        note: null,
      },
    });
    renderAt("/system/orgs");
    expect(await screen.findByText("SwarmForge Platform")).toBeInTheDocument();
    expect(screen.getByText("Platform org")).toBeInTheDocument();
    expect(screen.getByText("Never")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "No runs in 30 days" }));
    expect(screen.queryByRole("button", { name: "Acme" })).not.toBeInTheDocument();
    expect(screen.getByText("Idle Ltd")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Idle Ltd" }));
    expect(screen.getByText("o2")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open in Zitadel/ })).toHaveAttribute("href", "https://auth.sf.internal/ui/console/orgs");
  });

  it("says when names aren't available", async () => {
    localStorage.setItem("sf.adminMode", "on");
    mockApi({
      ...ROOT,
      "/v1/admin/overview": OVERVIEW,
      "/v1/admin/orgs": { organizations: [org({ name: null })], names_available: false, note: "needs the settings account" },
    });
    renderAt("/system/orgs");
    expect(await screen.findByText(/Organization names aren't available/)).toBeInTheDocument();
  });
});

describe("installation and versions", () => {
  it("shows versions next to what this release installs, and adds an address", async () => {
    localStorage.setItem("sf.adminMode", "on");
    const added: unknown[] = [];
    mockApi({
      ...ROOT,
      "/v1/admin/versions": {
        components: [
          { name: "swarmforge", installed: "0.1.0", pinned: null, matches: null, detail: null },
          { name: "temporal", installed: "1.29.7", pinned: "1.29.7", matches: true, detail: null },
          { name: "grafana", installed: "13.3.2", pinned: "13.3.3", matches: false, detail: null },
          { name: "zitadel", installed: null, pinned: "v4.22.0", matches: null, detail: "needs Zitadel's settings account" },
        ],
        build: null,
      },
      "/v1/admin/deployment": {
        trusted_issuers: ["https://auth.sf.internal"],
        can_add_domain_live: true,
        add_domain_command: "./scripts/dev_stack_up.sh <new-host-or-ip>",
        zitadel_domains: [{ domain: "auth.sf.internal", primary: true, generated: false }],
        consoles: CONSOLES,
      },
      "/v1/deployment/domains": (_path: string, init?: RequestInit) => {
        added.push(JSON.parse(String(init?.body)));
        return { domain: "sf.example.com", trusted_issuers: [] };
      },
    });
    renderAt("/system/deployment");
    expect(await screen.findByText("13.3.2")).toBeInTheDocument();
    expect(screen.getByText("Same")).toBeInTheDocument();
    expect(screen.getByText("Different")).toBeInTheDocument();
    expect(screen.getByText(/re-run \.\/install\.sh/)).toBeInTheDocument();
    expect(screen.getByText("needs Zitadel's settings account")).toBeInTheDocument();
    expect(await screen.findByText("https://auth.sf.internal")).toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("Add an address"), "sf.example.com");
    await userEvent.click(screen.getByRole("button", { name: "Add an address" }));
    expect(await screen.findByText("Added sf.example.com.")).toBeInTheDocument();
    expect(added).toEqual([{ domain: "sf.example.com" }]);
  });

  it("gives the command when addresses can't be added live", async () => {
    localStorage.setItem("sf.adminMode", "on");
    mockApi({
      ...ROOT,
      "/v1/admin/versions": { components: [], build: null },
      "/v1/admin/deployment": {
        trusted_issuers: ["http://localhost:8081"],
        can_add_domain_live: false,
        add_domain_command: "./scripts/dev_stack_up.sh <new-host-or-ip>",
        zitadel_domains: null,
        consoles: CONSOLES,
      },
    });
    renderAt("/system/deployment");
    expect(await screen.findByText("./scripts/dev_stack_up.sh <new-host-or-ip>")).toBeInTheDocument();
    expect(screen.queryByLabelText("Add an address")).not.toBeInTheDocument();
  });
});
