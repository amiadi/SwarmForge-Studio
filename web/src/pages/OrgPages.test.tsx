// The organization pages: members, tool policy, audit log and the
// org's connections, against a mocked API.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { connectionBody, inboundUrl } from "./OrgConnections";
import { lines, toBody, toForm } from "./ToolPolicy";
import { dayBound } from "./Audit";

const ME = {
  user_id: "u1",
  grant_id: "g1",
  role: "admin",
  roles: ["admin"],
  email: "me@example.com",
  username: "me",
  display_name: "Dana Me",
  state: "active",
  is_you: true,
  system_admin: false,
};
const NOA = { ...ME, user_id: "u2", grant_id: "g2", role: "editor", roles: ["editor"], email: "noa@example.com", display_name: "Noa", is_you: false };

const body = (init?: RequestInit) => JSON.parse(String(init?.body));

beforeEach(() => {
  resetConfigForTests();
  sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + 600_000 }));
});

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("members", () => {
  it("lists members, marks you, and changes a role", async () => {
    const patched = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/members": [ME, NOA],
      "/v1/members/u2": (_p: string, init?: RequestInit) => {
        patched(init?.method, body(init));
        return { ...NOA, role: "viewer", roles: ["viewer"] };
      },
    });
    renderAt("/members");
    expect(await screen.findByText("Noa")).toBeInTheDocument();
    expect(screen.getByText("You")).toBeInTheDocument();
    // Your own role changes only by handing over.
    expect(screen.getByRole("combobox", { name: "Role: Dana Me" })).toBeDisabled();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Role: Noa" }), "viewer");
    await waitFor(() => expect(patched).toHaveBeenCalledWith("PATCH", { role: "viewer" }));
  });

  it("invites by email and shows the link when the server doesn't send mail", async () => {
    const invited = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/members": [ME],
      "/v1/members/invitations": (_p: string, init?: RequestInit) => {
        invited(body(init));
        return { ...NOA, created: true, invite_link: "https://auth.example/ui/v2/login/verify?code=X" };
      },
    });
    renderAt("/members");
    await userEvent.click(await screen.findByRole("button", { name: "Invite" }));
    await userEvent.type(screen.getByLabelText("Email"), "noa@example.com");
    await userEvent.selectOptions(screen.getByLabelText("Role"), "viewer");
    await userEvent.click(screen.getByRole("button", { name: "Send invitation" }));
    expect(await screen.findByText(/send this link to noa@example.com yourself/)).toBeInTheDocument();
    expect(screen.getByText("https://auth.example/ui/v2/login/verify?code=X")).toBeInTheDocument();
    expect(invited).toHaveBeenCalledWith({ email: "noa@example.com", role: "viewer" });
  });

  it("hands over admin, keeping the role you pick, and asks to sign in again", async () => {
    const handed = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/members": [ME, NOA],
      "/v1/members/u2/handover": (_p: string, init?: RequestInit) => {
        handed(body(init));
        return { new_admin: { ...NOA, role: "admin" }, you: { ...ME, role: "viewer" } };
      },
    });
    renderAt("/members");
    await screen.findByText("Noa");
    await userEvent.click(screen.getByRole("button", { name: "Hand over admin" }));
    const dialog = screen.getByRole("alertdialog");
    await userEvent.selectOptions(within(dialog).getByLabelText("The role you keep"), "viewer");
    await userEvent.click(within(dialog).getByRole("button", { name: "Hand over admin" }));
    expect(await screen.findByText(/Noa now runs the organization and your role is Viewer/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in again" })).toBeInTheDocument();
    expect(handed).toHaveBeenCalledWith({ your_role: "viewer" });
  });

  it("removes a member, deleting the account only when asked", async () => {
    const removed = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/members": [ME, NOA],
      "/v1/members/u2": (path: string, init?: RequestInit) => {
        removed(init?.method, path);
        return new Response(null, { status: 204 });
      },
    });
    renderAt("/members");
    await screen.findByText("Noa");
    await userEvent.click(screen.getByRole("button", { name: "Remove from the organization" }));
    const dialog = screen.getByRole("alertdialog");
    await userEvent.click(within(dialog).getByRole("checkbox"));
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove from the organization" }));
    await waitFor(() => expect(removed).toHaveBeenCalledWith("DELETE", "/v1/members/u2?delete_user=true"));
  });

  it("says where to manage members when the server can't", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/members": new Response(JSON.stringify({ detail: "not configured" }), { status: 501 }),
    });
    renderAt("/members");
    expect(await screen.findByText(/handled in Zitadel's console/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Invite" })).not.toBeInTheDocument();
  });

  it("isn't shown to a non-admin, and says why", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/me/orgs": [{ id: "org-1", name: "Acme", roles: ["editor"], personal: false, home: true }],
      "/v1/me": { user_id: "u1", org_id: "org-1", roles: ["editor"], system_admin: false },
    });
    renderAt("/members");
    expect(await screen.findByText("Only the organization's admins see this page.")).toBeInTheDocument();
  });
});

describe("tool policy", () => {
  it("turns the form into the API's policy and back", () => {
    expect(lines("a\n b ,c\n\n")).toEqual(["a", "b", "c"]);
    const none = toForm(undefined);
    expect(toBody(none)).toEqual({
      allowed_tools: null,
      denied_tools: [],
      denied_permissions: [],
      max_timeout_seconds: null,
      max_output_chars: null,
      allowed_hosts: null,
    });
    const policy = {
      org_id: "org-1",
      allowed_tools: ["web_*"],
      denied_tools: ["shell"],
      denied_permissions: ["subprocess"],
      max_timeout_seconds: 30,
      max_output_chars: 5000,
      allowed_hosts: [],
      updated_at: "2026-12-16T10:00:00Z",
      updated_by: "u1",
    };
    const { org_id: _o, updated_at: _u, updated_by: _b, ...rest } = policy;
    expect(toBody(toForm(policy))).toEqual(rest);
  });

  it("saves the policy the admin sets", async () => {
    const saved = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/tools": [],
      "/v1/security/tool-policy": (_p: string, init?: RequestInit) => {
        if (init?.method === "PUT") {
          saved(body(init));
          return { org_id: "org-1", ...body(init), updated_at: "2026-12-16T10:00:00Z", updated_by: "u1" };
        }
        return {
          org_id: "org-1",
          allowed_tools: null,
          denied_tools: [],
          denied_permissions: [],
          max_timeout_seconds: null,
          max_output_chars: null,
          allowed_hosts: null,
          updated_at: null,
          updated_by: null,
        };
      },
    });
    renderAt("/policy");
    expect(await screen.findByText(/No policy: every tool is allowed/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("radio", { name: "Only the tools in the list" }));
    await userEvent.type(screen.getByLabelText(/One per line. An asterisk/), "web_search{enter}slack_*");
    await userEvent.click(screen.getByRole("checkbox", { name: "Starts other programs" }));
    await userEvent.type(screen.getByLabelText(/Longest tool call/), "30");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(saved).toHaveBeenCalledWith({
        allowed_tools: ["web_search", "slack_*"],
        denied_tools: [],
        denied_permissions: ["subprocess"],
        max_timeout_seconds: 30,
        max_output_chars: null,
        allowed_hosts: null,
      }),
    );
    expect(await screen.findByText("Saved")).toBeInTheDocument();
  });
});

describe("audit log", () => {
  it("turns a picked day into a whole local day", () => {
    const from = new Date(dayBound("2026-12-16", false));
    const to = new Date(dayBound("2026-12-16", true));
    expect(to.getTime() - from.getTime()).toBe(24 * 3600 * 1000);
    expect(from.getDate()).toBe(16);
  });

  it("lists events with names, filters, opens details and checks the chain", async () => {
    const asked: string[] = [];
    mockApi({
      ...SIGNED_IN,
      "/v1/members": [ME, NOA],
      "/v1/audit/events": (path: string) => {
        asked.push(path);
        return new Response(
          JSON.stringify([
            {
              id: "e1",
              org_id: "org-1",
              seq: 7,
              created_at: new Date().toISOString(),
              actor_type: "user",
              actor_id: "u2",
              action: "member.role_change",
              outcome: "success",
              resource_type: "member",
              resource_id: "u3",
              ip_address: "10.0.0.5",
              user_agent: "Firefox",
              details: { from: "viewer", to: "editor" },
              prev_hash: "aa",
              hash: "bb11",
            },
          ]),
          { status: 200, headers: { "X-Total-Count": "1" } },
        );
      },
      "/v1/audit/verify": { ok: true, events_checked: 7, head_seq: 7, head_hash: "cafe01", first_invalid_seq: null, reason: null },
    });
    renderAt("/audit");
    expect(await screen.findByText("member.role_change")).toBeInTheDocument();
    expect(screen.getByText("Noa")).toBeInTheDocument();
    expect(screen.getByText("1 of 1")).toBeInTheDocument();

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Outcome" }), "denied");
    await waitFor(() => expect(asked.at(-1)).toContain("outcome=denied"));

    await userEvent.click(within(screen.getByRole("table")).getByRole("button", { expanded: false }));
    expect(await screen.findByText(/"to": "editor"/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Check the log is intact" }));
    expect(await screen.findByText(/The log is intact: 7 entries checked/)).toBeInTheDocument();
    expect(screen.getByText("cafe01")).toBeInTheDocument();
  });
});

describe("org connections", () => {
  const form = {
    kind: "webhook_inbound" as const,
    name: " CI ",
    swarmId: "s1",
    keyId: "",
    token: "",
    webhookSecret: "x".repeat(32),
    botToken: "",
    signingSecret: "",
    callbackUrl: "",
  };

  it("builds what each kind needs", () => {
    expect(connectionBody(form)).toEqual({ kind: "webhook_inbound", name: "CI", config: { swarm_id: "s1" } });
    expect(connectionBody({ ...form, keyId: "k1" })).toEqual({
      kind: "webhook_inbound",
      name: "CI",
      config: { swarm_id: "s1" },
      secret: { run_credential: { kind: "stored", credential_id: "k1" } },
    });
    expect(connectionBody({ ...form, kind: "github", token: "ghp" })).toEqual({
      kind: "github",
      name: "CI",
      config: { swarm_id: "s1" },
      secret: { token: "ghp", webhook_secret: "x".repeat(32) },
    });
    expect(connectionBody({ ...form, kind: "webhook_outbound", callbackUrl: "https://h.example/x" })).toEqual({
      kind: "webhook_outbound",
      name: "CI",
      config: { callback_url: "https://h.example/x" },
    });
  });

  it("gives the address the other side calls", () => {
    const base = { name: "n", config: {}, created_at: "" };
    expect(inboundUrl("https://sf.example", { ...base, id: "c1", kind: "github" })).toBe(
      "https://sf.example/v1/webhooks/github/c1",
    );
    expect(inboundUrl("https://sf.example", { ...base, id: "c2", kind: "webhook_inbound", webhook_token: "tok" })).toBe(
      "https://sf.example/v1/webhooks/trigger/tok",
    );
    expect(inboundUrl("https://sf.example", { ...base, id: "c3", kind: "webhook_outbound" })).toBeNull();
  });

  it("adds an incoming webhook and shows its address once", async () => {
    const created = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/integrations/providers": [],
      "/v1/me/integrations": [],
      "/v1/me/updates": [],
      "/v1/swarms": [{ id: "s1", name: "Reviewer" }],
      "/v1/model-credentials": [],
      "/v1/connections": (_p: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          created(body(init));
          return { id: "c1", org_id: "org-1", kind: "webhook_inbound", name: "CI", config: {}, created_at: "", webhook_token: "secret-tok" };
        }
        return [];
      },
    });
    renderAt("/connections");
    await userEvent.click(await screen.findByRole("button", { name: "New connection" }));
    await userEvent.type(screen.getByLabelText("Name"), "CI");
    await userEvent.selectOptions(screen.getByLabelText("The swarm that handles it"), "s1");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText(`${window.location.origin}/v1/webhooks/trigger/secret-tok`)).toBeInTheDocument();
    expect(created).toHaveBeenCalledWith({ kind: "webhook_inbound", name: "CI", config: { swarm_id: "s1" } });
  });

  it("explains a refused return address and points a system admin to the fix", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/me": { user_id: "u1", org_id: "org-1", roles: ["admin"], system_admin: true },
      "/v1/integrations/providers": [
        { name: "slack", display_name: "Slack", configured: true, supports_sync: true, tools: ["slack_search"] },
      ],
      "/v1/me/integrations": [],
      "/v1/me/updates": [],
      "/v1/connections": [],
      "/v1/me/integrations/slack/connect": () =>
        new Response(
          JSON.stringify({ detail: "return address not allowed: https://api.sf.internal is neither this system's address" }),
          { status: 400 },
        ),
    });
    renderAt("/connections");
    expect(await screen.findByText(/A Slack bot that starts swarms for the whole organization/)).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Connect" }));
    expect(await screen.findByText(/the system's address isn't set right/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Fix it on the integrations page" })).toHaveAttribute("href", "/system/integrations");
    expect(screen.queryByText(/neither this system's address/)).not.toBeInTheDocument();
  });
});
