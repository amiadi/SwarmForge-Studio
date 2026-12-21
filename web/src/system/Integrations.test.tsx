// System-wide integrations: each service's app set from the page with a
// guide, a switch for everyone, and the system's own parts beside them.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";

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
    services: [{ name: "temporal", status: "ok", detail: null }],
    attention: [],
    consoles: { zitadel: null, grafana: null, temporal_ui: null },
  },
};

const SLACK = {
  provider: "slack",
  display_name: "Slack",
  enabled: true,
  available: false,
  source: "none",
  client_id: null,
  has_client_secret: false,
  uses_signing_secret: true,
  has_signing_secret: false,
  redirect_uri: "https://api.sf.internal/v1/integrations/slack/callback",
  events_url: "https://api.sf.internal/v1/integrations/slack/events",
  tools: ["slack_post_message"],
  scopes: ["channels:read", "chat:write"],
  connected_users: 0,
  updated_by: null,
  updated_at: null,
};
const CONFLUENCE = { ...SLACK, provider: "confluence", display_name: "Confluence", source: "environment", available: true, client_id: "env-id", has_client_secret: true, uses_signing_secret: false, events_url: null, redirect_uri: "https://api.sf.internal/v1/integrations/confluence/callback", tools: ["confluence_search"], scopes: ["read:me"], connected_users: 3 };

describe("system integrations", () => {
  it("sets up a service's app from the guide, and turns one off for everyone", async () => {
    const sent: { path: string; body: unknown }[] = [];
    mockApi({
      ...ROOT,
      "/v1/admin/integrations": [SLACK, CONFLUENCE],
      "/v1/admin/integrations/slack": (path: string, init?: RequestInit) => {
        sent.push({ path, body: JSON.parse(String(init?.body)) });
        return { ...SLACK, source: "admin", available: true };
      },
      "/v1/admin/integrations/confluence": (path: string, init?: RequestInit) => {
        sent.push({ path, body: JSON.parse(String(init?.body)) });
        return { ...CONFLUENCE, enabled: false, available: false };
      },
    });
    renderAt("/system/integrations");
    const slack = (await screen.findByRole("heading", { name: "Slack" })).closest("article")!;
    expect(within(slack).getByText("Not set up")).toBeInTheDocument();
    const confluence = screen.getByRole("heading", { name: "Confluence" }).closest("article")!;
    expect(within(confluence).getByText("From the installation's environment")).toBeInTheDocument();
    expect(within(confluence).getByText("3")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Durable runs \(Temporal\)/ })).toHaveAttribute("href", "/system/workflows");

    await userEvent.click(within(slack).getByRole("button", { name: "Set up" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(SLACK.redirect_uri)).toBeInTheDocument();
    expect(within(dialog).getByText("channels:read,chat:write")).toBeInTheDocument();
    expect(within(dialog).getByText(SLACK.events_url)).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText("Client ID"), "123.456");
    await userEvent.type(within(dialog).getByLabelText("Client secret"), "shh");
    await userEvent.type(within(dialog).getByLabelText("Signing secret"), "sign");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(sent[0]).toEqual({
        path: "/v1/admin/integrations/slack",
        body: { enabled: true, client_id: "123.456", client_secret: "shh", signing_secret: "sign" },
      }),
    );

    await userEvent.click(within(confluence).getByRole("checkbox", { name: "Available to every organization" }));
    await waitFor(() => expect(sent[1]).toEqual({ path: "/v1/admin/integrations/confluence", body: { enabled: false, client_id: null } }));
  });

  it("offers Slack's app ready-made in one click, and says when instant updates can't reach an internal address", async () => {
    const link = "https://api.slack.com/apps?new_app=1&manifest_json=%7B%7D";
    mockApi({
      ...ROOT,
      "/v1/admin/integrations": [{ ...SLACK, create_app_url: link, manifest: { display_information: { name: "SwarmForge" } }, public_address: false }],
    });
    renderAt("/system/integrations");
    const slack = (await screen.findByRole("heading", { name: "Slack" })).closest("article")!;
    await userEvent.click(within(slack).getByRole("button", { name: "Set up" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("link", { name: "Create the Slack app" })).toHaveAttribute("href", link);
    expect(within(dialog).getByText(/Slack can't send instant updates to it/)).toBeInTheDocument();
  });

  it("warns when the system's address isn't set, and sets it to this page's address", async () => {
    const sent: unknown[] = [];
    const notSet = {
      public_base_url: "http://localhost:8000",
      source: "default",
      environment_value: null,
      return_origins: [],
      environment_return_origins: [],
      callback_urls: { slack: "http://localhost:8000/v1/integrations/slack/callback" },
      slack_events_url: "http://localhost:8000/v1/integrations/slack/events",
      updated_by: null,
      updated_at: null,
    };
    const here = window.location.origin;
    mockApi({
      ...ROOT,
      "/v1/admin/integrations": [SLACK],
      "/v1/admin/integrations/address": (_path: string, init?: RequestInit) => {
        if (init?.method === "PUT") {
          sent.push(JSON.parse(String(init.body)));
          return {
            ...notSet,
            public_base_url: here,
            source: "admin",
            callback_urls: { slack: `${here}/v1/integrations/slack/callback` },
          };
        }
        return notSet;
      },
    });
    renderAt("/system/integrations");
    const panel = (await screen.findByRole("heading", { name: "The system's address" })).closest("section")!;
    expect(within(panel).getByText(/The system's address isn't set/)).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Use this page's address" }));
    await userEvent.type(within(panel).getByLabelText("Other return addresses"), "https://app.example.com");
    await userEvent.click(within(panel).getByRole("button", { name: "Save the address" }));
    await waitFor(() => expect(sent[0]).toEqual({ public_base_url: here, return_origins: ["https://app.example.com"] }));
    expect(await within(panel).findByText(`${here}/v1/integrations/slack/callback`)).toBeInTheDocument();
    expect(within(panel).queryByText(/The system's address isn't set/)).not.toBeInTheDocument();
  });
});
