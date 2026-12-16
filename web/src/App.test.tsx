import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { AppRoutes, makeQueryClient } from "./App";
import { resetConfigForTests } from "./lib/auth";
import { I18nProvider } from "./lib/i18n";

type Handler = (url: string, init?: RequestInit) => unknown;

/** Answers fetch from a table of path → JSON (or a Response). */
function mockApi(routes: Record<string, unknown | Handler>) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const path = url.replace(/^https?:\/\/[^/]+/, "");
    const key = Object.keys(routes).find((k) => path === k || path.split("?")[0] === k);
    if (!key) return new Response(JSON.stringify({ detail: `no mock for ${path}` }), { status: 404 });
    const value = routes[key];
    const result = typeof value === "function" ? (value as Handler)(path, init) : value;
    if (result instanceof Response) return result;
    return new Response(JSON.stringify(result), { status: 200, headers: { "X-Total-Count": "0" } });
  });
}

function renderAt(path: string) {
  return render(
    <QueryClientProvider client={makeQueryClient()}>
      <I18nProvider lang="en">
        <MemoryRouter initialEntries={[path]}>
          <AppRoutes />
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

const CONFIG = { authority: "https://zitadel.example", client_id: "web@sf", scopes: ["openid"] };
const SIGNED_IN = {
  "/app/config.json": CONFIG,
  "/v1/me/orgs": [{ id: "org-1", name: "Acme", roles: ["admin"], personal: false, home: true }],
  "/v1/me": { user_id: "u1", org_id: "org-1", roles: ["admin"], system_admin: false },
};

beforeEach(() => {
  resetConfigForTests();
  sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + 600_000 }));
});

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

it("says sign-in isn't set up when the server has no web client", async () => {
  mockApi({ "/app/config.json": { authority: "", client_id: "", scopes: [], error: "not set up" } });
  renderAt("/");
  expect(await screen.findByText(/isn't set up on this server/)).toBeInTheDocument();
});

it("shows a page that doesn't exist as not found, inside the frame", async () => {
  mockApi(SIGNED_IN);
  renderAt("/nowhere");
  expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
  expect(screen.getAllByRole("navigation").length).toBeGreaterThan(0);
});

it("points to Zitadel's console when the account API isn't set up", async () => {
  mockApi({
    ...SIGNED_IN,
    "/v1/me/account": new Response(JSON.stringify({ detail: "not configured" }), { status: 501 }),
  });
  renderAt("/account");
  expect(await screen.findByText(/isn't connected to Zitadel's user management/)).toBeInTheDocument();
  const links = await screen.findAllByRole("link", { name: "Open the console" });
  expect(links[0]).toHaveAttribute("href", "https://zitadel.example/ui/console");
});

it("asks before keeping a connection that came back from the provider", async () => {
  const confirmed = vi.fn();
  mockApi({
    ...SIGNED_IN,
    "/v1/integrations/providers": [
      { name: "slack", display_name: "Slack", configured: true, supports_events: true, supports_sync: true, tools: [], connected: false },
    ],
    "/v1/me/integrations": [],
    "/v1/me/updates": [],
    "/v1/connections": [],
    "/v1/me/integrations/confirm": (_path: string, init?: RequestInit) => {
      confirmed(JSON.parse(String(init?.body)));
      return { id: "c1", provider: "slack", account_name: "ami@acme", scopes: [], expires_at: null, last_synced_at: null, created_at: "" };
    },
  });
  renderAt("/connections?integration=slack&status=confirm&confirm_token=tkn&account_name=ami%40acme");
  expect(await screen.findByText("Connect the account ami@acme on slack?")).toBeInTheDocument();
  expect(confirmed).not.toHaveBeenCalled();
  const buttons = screen.getAllByRole("button", { name: "Connect" });
  await userEvent.click(buttons[0]);
  await waitFor(() => expect(confirmed).toHaveBeenCalledWith({ confirm_token: "tkn" }));
});
