// Personal API keys on the Account page, and an org admin's view of
// every key on the Members page, against a mocked API.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import type { ApiKey } from "../lib/types";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { keyRoles } from "./ApiKeys";

const KEY: ApiKey = {
  id: "k1",
  org_id: "org-1",
  user_id: "u1",
  name: "ci script",
  prefix: "0123abcd",
  role: "editor",
  expires_at: "2027-03-17T00:00:00Z",
  last_used_at: null,
  revoked_at: null,
  created_at: "2026-12-17T00:00:00Z",
  active: true,
};
const SECRET = "sfk_0123abcd_" + "x".repeat(43);
const notSetUp = () => new Response(JSON.stringify({ detail: "not set up" }), { status: 501 });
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

describe("keyRoles", () => {
  it("offers at most the person's own role, and every role in a personal space", () => {
    expect(keyRoles(["editor"], false)).toEqual(["viewer", "editor"]);
    expect(keyRoles(["admin"], false)).toEqual(["viewer", "editor", "admin"]);
    expect(keyRoles([], true)).toEqual(["viewer", "editor", "admin"]);
    expect(keyRoles([], false)).toEqual([]);
  });
});

describe("API keys on the account page", () => {
  it("creates a key and shows it once, with a copy button", async () => {
    const created = vi.fn();
    let keys: ApiKey[] = [];
    mockApi({
      ...SIGNED_IN,
      "/v1/me/orgs": [{ id: "org-1", name: "Acme", roles: ["editor"], personal: false, home: true }],
      "/v1/me": { user_id: "u1", org_id: "org-1", roles: ["editor"], system_admin: false },
      "/v1/me/account": notSetUp,
      "/v1/api-keys": (_p: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          created(body(init));
          keys = [KEY];
          return { ...KEY, key: SECRET };
        }
        return keys;
      },
    });
    renderAt("/account");
    expect(await screen.findByText("No API keys yet.")).toBeInTheDocument();
    const role = screen.getByLabelText("Role");
    expect(within(role).getAllByRole("option").map((o) => o.textContent)).toEqual(["Viewer", "Editor"]);
    await userEvent.type(screen.getByLabelText("Key name"), "ci script");
    await userEvent.selectOptions(role, "editor");
    await userEvent.clear(screen.getByLabelText("Expires after (days, up to 365)"));
    await userEvent.type(screen.getByLabelText("Expires after (days, up to 365)"), "30");
    await userEvent.click(screen.getByRole("button", { name: "Create key" }));
    await waitFor(() =>
      expect(created).toHaveBeenCalledWith({ name: "ci script", role: "editor", expires_in_days: 30 }),
    );
    expect(await screen.findByText("Here is your key. Copy it now: you won't see it again.")).toBeInTheDocument();
    expect(screen.getByTestId("new-api-key")).toHaveTextContent(SECRET);
    expect(screen.getByTestId("new-api-key")).toHaveAttribute("dir", "ltr");
    expect(screen.getByRole("button", { name: "Copy" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByText(SECRET)).not.toBeInTheDocument();
    expect(await screen.findByText("ci script")).toBeInTheDocument();
  });

  it("revokes a key after confirming", async () => {
    const revoked = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/me/account": notSetUp,
      "/v1/api-keys": [KEY],
      "/v1/api-keys/k1": (_p: string, init?: RequestInit) => {
        revoked(init?.method);
        return new Response(null, { status: 204 });
      },
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderAt("/account");
    expect(await screen.findByText("ci script")).toBeInTheDocument();
    expect(screen.getByText("sfk_0123abcd_…")).toHaveAttribute("dir", "ltr");
    await userEvent.click(screen.getByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(revoked).toHaveBeenCalledWith("DELETE"));
    expect(window.confirm).toHaveBeenCalledWith("Revoke the key ci script? Scripts that use it stop working.");
  });
});

describe("all keys on the members page", () => {
  it("lists every key in the org with its owner", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/members": [],
      "/v1/api-keys": (path: string) =>
        path.includes("all=true")
          ? [KEY, { ...KEY, id: "k2", user_id: "u9", name: "old", active: false, revoked_at: "2026-12-17T01:00:00Z" }]
          : [],
    });
    renderAt("/members");
    expect(await screen.findByText("All API keys in the organization")).toBeInTheDocument();
    expect(await screen.findByText(/Owner: u9/)).toBeInTheDocument();
    expect(screen.getByText("Revoked")).toBeInTheDocument();
    // Only the active key can still be revoked.
    expect(screen.getAllByRole("button", { name: "Revoke" })).toHaveLength(1);
  });
});
