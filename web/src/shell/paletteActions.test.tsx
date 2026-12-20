// The search's actions, by role, and running one from the search box.
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { paletteActions } from "./paletteActions";

const base = {
  canEdit: true,
  isAdmin: false,
  isPersonal: false,
  systemAdmin: false,
  adminMode: false,
  spaces: [
    { id: "org-1", name: "Acme", roles: ["editor"], personal: false, home: true },
    { id: "personal", name: "", roles: [], personal: true, home: false },
  ],
  currentSpace: "org-1",
  spaceName: (s: { name: string; personal: boolean }) => (s.personal ? "Personal space" : s.name),
};
const targets = (opts: Partial<typeof base>) => paletteActions({ ...base, ...opts }).map((a) => a.to ?? JSON.stringify(a.effect));

describe("palette actions", () => {
  it("gives a member new run, switching space and display choices, nothing of the system", () => {
    const all = targets({});
    expect(all).toContain("/runs/new");
    expect(all).toContain(JSON.stringify({ space: "personal" }));
    expect(all).not.toContain(JSON.stringify({ space: "org-1" }));
    expect(all).not.toContain("/members");
    expect(all.some((t) => t.startsWith("/system"))).toBe(false);
  });

  it("gives a viewer no new run, and an org admin inviting", () => {
    expect(targets({ canEdit: false })).not.toContain("/runs/new");
    expect(targets({ isAdmin: true })).toContain("/members");
    expect(targets({ isAdmin: true, isPersonal: true })).not.toContain("/members");
  });

  it("gives a system admin the system's tasks and the right switch", () => {
    const off = targets({ systemAdmin: true });
    expect(off).toContain('"adminOn"');
    expect(off).toContain("/system/workflows?status=failed");
    expect(off).toContain("/system/mail");
    expect(targets({ systemAdmin: true, adminMode: true })).toContain('"adminOff"');
  });
});

describe("the search box", () => {
  beforeEach(() => {
    resetConfigForTests();
    sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + 600_000 }));
  });
  afterEach(() => {
    sessionStorage.clear();
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it("turns admin mode on from an action", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/me": { user_id: "u1", org_id: "org-1", roles: ["admin"], system_admin: true },
      "/v1/runs": [],
      "/v1/swarms": [],
      "/v1/model-credentials": [],
      "/v1/admin/overview": { services: [], attention: [], consoles: { zitadel: null, grafana: null, temporal_ui: null } },
      "/v1/admin/stats": {
        days: 14, since: "", timezone: "UTC",
        totals: { organizations: 1, users: 1, personal_spaces: 0, swarms: 0, schedules_enabled: 0, runs_active: 0 },
        window: { runs: 0, succeeded: 0, failed: 0, cancelled: 0, active_spaces: 0, model_calls: 0, input_tokens: 0, output_tokens: 0, cost_usd: 0 },
        daily: [], top_spaces: [], top_models: [], identity_note: null,
      },
    });
    renderAt("/");
    await screen.findByRole("heading", { level: 1 });
    await userEvent.keyboard("{Control>}k{/Control}");
    await userEvent.type(await screen.findByPlaceholderText(/Jump to/), "admin mode");
    await userEvent.click(screen.getByRole("button", { name: /Enter system admin mode/ }));
    await waitFor(() => expect(localStorage.getItem("sf.adminMode")).toBe("on"));
    expect(await screen.findByRole("heading", { name: "System overview" })).toBeInTheDocument();
  });
});
