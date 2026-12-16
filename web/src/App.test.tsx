import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "./lib/auth";
import { SIGNED_IN, mockApi, renderAt } from "./test-utils";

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
