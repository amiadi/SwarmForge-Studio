// Sign-in for the whole installation, and system administrators.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import { CONFIG, SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { providerBody } from "./Identity";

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
};

const LOGIN = { password_login: true, self_registration: false, external_login: false, mfa_required: false, hide_password_reset: false, passkeys: true };

describe("sign-in and identity", () => {
  it("builds a provider's body", () => {
    const form = { clientId: " cid ", secret: " s ", tenant: "organizations" as const, tenantId: "", autoCreate: false };
    expect(providerBody("google", form)).toEqual({ kind: "google", client_id: "cid", client_secret: "s", auto_create_users: false });
    expect(providerBody("microsoft", { ...form, tenant: "one", tenantId: "t-1" })).toMatchObject({ tenant: "t-1" });
    expect(providerBody("microsoft", form)).toMatchObject({ tenant: "organizations" });
  });

  it("changes a way to sign in, asking first for a risky one", async () => {
    const patches: unknown[] = [];
    mockApi({
      ...ROOT,
      "/v1/admin/identity": { settings_configured: true, login: LOGIN, providers: [] },
      "/v1/admin/identity/login": (_p: string, init?: RequestInit) => {
        const body = JSON.parse(String(init?.body));
        patches.push(body);
        return { ...LOGIN, ...body };
      },
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    renderAt("/system/identity");
    const mfa = await screen.findByRole("switch", { name: "Require two-step sign-in" });
    await userEvent.click(mfa);
    expect(confirm).toHaveBeenCalled();
    expect(patches).toEqual([]);
    confirm.mockReturnValue(true);
    await userEvent.click(mfa);
    await waitFor(() => expect(patches).toEqual([{ mfa_required: true }]));
    await waitFor(() => expect(screen.getByRole("switch", { name: "Require two-step sign-in" })).toBeChecked());
    // Passkeys off asks nothing.
    confirm.mockClear();
    await userEvent.click(screen.getByRole("switch", { name: "Passkeys" }));
    await waitFor(() => expect(patches).toContainEqual({ passkeys: false }));
    expect(confirm).not.toHaveBeenCalled();
  });

  it("adds Microsoft with the redirect address to copy, for one organization", async () => {
    const added: unknown[] = [];
    mockApi({
      ...ROOT,
      "/v1/admin/identity": { settings_configured: true, login: LOGIN, providers: [] },
      "/v1/admin/identity/providers": (_p: string, init?: RequestInit) => {
        added.push(JSON.parse(String(init?.body)));
        return { id: "idp-1", name: "Microsoft", kind: "microsoft", state: "active", on_login_page: true };
      },
    });
    renderAt("/system/identity");
    await userEvent.click(await screen.findByRole("radio", { name: /Microsoft/ }));
    expect(await screen.findByText(`${CONFIG.authority}/idps/callback`)).toBeInTheDocument();
    expect(screen.getByText(/copy its/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Client ID"), "app-1");
    await userEvent.type(screen.getByLabelText("Client secret"), "sec");
    await userEvent.selectOptions(screen.getByLabelText("Who may sign in"), "one");
    const add = screen.getByRole("button", { name: "Add to the sign-in page" });
    expect(add).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Directory (tenant) ID"), "tenant-1");
    await userEvent.click(add);
    expect(await screen.findByText(/Microsoft is on the sign-in page/)).toBeInTheDocument();
    expect(added).toEqual([{ kind: "microsoft", client_id: "app-1", client_secret: "sec", tenant: "tenant-1", auto_create_users: false }]);
  });

  it("says when the settings account is missing", async () => {
    mockApi({ ...ROOT, "/v1/admin/identity": { settings_configured: false, login: null, providers: null } });
    renderAt("/system/identity");
    expect(await screen.findByText(/sign-in can't be changed here/)).toBeInTheDocument();
  });
});

describe("system administrators", () => {
  it("lists them, gives the role, takes it back, never from yourself", async () => {
    const calls: string[] = [];
    mockApi({
      ...ROOT,
      "/v1/admin/system-admins": (_path: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          calls.push(`grant ${JSON.parse(String(init.body)).email}`);
          return { user_id: "u3", changed: true };
        }
        return [
          { user_id: "u1", email: "me@acme.example", display_name: "Me", username: null, state: "active", tools_access: true },
          { user_id: "u2", email: "dana@acme.example", display_name: "Dana", username: null, state: "active", tools_access: false },
        ];
      },
      "/v1/admin/system-admins/u2": (path: string, init?: RequestInit) => {
        calls.push(`${init?.method} ${path}`);
        return new Response(null, { status: 204 });
      },
      "/v1/admin/system-admins/sync": { added: ["u2"], removed: [] },
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderAt("/system/admins");
    const mine = (await screen.findByText("Me")).closest("li")!;
    expect(within(mine).queryByRole("button")).not.toBeInTheDocument();
    expect(within(mine).getByText(/Only another system administrator/)).toBeInTheDocument();
    const dana = screen.getByText("Dana").closest("li")!;
    expect(within(dana).getByText(/No tools access/)).toBeInTheDocument();
    await userEvent.click(within(dana).getByRole("button", { name: "Take back the role" }));
    await waitFor(() => expect(calls).toContain("DELETE /v1/admin/system-admins/u2"));

    await userEvent.type(screen.getByLabelText("Add a system administrator"), "new@acme.example");
    await userEvent.click(screen.getByRole("button", { name: "Give the role" }));
    expect(await screen.findByText(/Role given/)).toBeInTheDocument();
    expect(calls).toContain("grant new@acme.example");

    await userEvent.click(screen.getAllByRole("button", { name: "Line up tools access" })[0]);
    expect(await screen.findByText("Added 1, removed 0.")).toBeInTheDocument();
  });
});
