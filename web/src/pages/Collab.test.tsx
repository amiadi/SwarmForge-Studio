// The "Collaboration tools" area against a mocked API: the list of tools,
// a document tool (Confluence) and a chat tool (Slack).
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import type { CollabTool } from "../lib/types";
import { collabNav } from "../shell/nav";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";

const CONFLUENCE: CollabTool = {
  id: "confluence",
  name: "Confluence",
  provider: "confluence",
  vendor: "Atlassian",
  configured: true,
  connected: true,
  connection_id: "c1",
  account_name: "Dana @ acme",
  live: "poll",
  last_synced_at: null,
  layout: "docs",
  home_label: ["פתח את האזור האישי שלי", "Open my personal area"],
  collections: [
    { id: "recent", label: ["עודכנו לאחרונה", "Recently updated"], icon: "clock", searchable: true, hidden: false, needs_query: false },
    { id: "spaces", label: ["מרחבים", "Spaces"], icon: "building", searchable: false, hidden: false, needs_query: false },
    { id: "pages", label: ["דפים", "Pages"], icon: "list", searchable: true, hidden: true, needs_query: false },
  ],
  actions: [
    {
      id: "append",
      label: ["הוספה בסוף הדף", "Add to the end"],
      on: "item",
      applies_to: ["page"],
      confirm: null,
      fields: [{ name: "text", label: ["טקסט", "Text"], kind: "textarea", required: true, options: [], options_from: null, from_parent: false }],
    },
  ],
  not_granted: [],
};

const SLACK: CollabTool = {
  ...CONFLUENCE,
  id: "slack",
  name: "Slack",
  provider: "slack",
  vendor: "Slack",
  layout: "chat",
  live: "push",
  account_name: "Acme",
  home_label: ["פתח את Slack שלי", "Open my Slack"],
  collections: [{ id: "channels", label: ["ערוצים", "Channels"], icon: "list", searchable: false, hidden: false, needs_query: false }],
  actions: [
    {
      id: "post",
      label: ["שליחת הודעה", "Send a message"],
      on: "item",
      applies_to: ["channel"],
      confirm: null,
      fields: [{ name: "text", label: ["הודעה", "Message"], kind: "textarea", required: true, options: [], options_from: null, from_parent: false }],
    },
  ],
};

const JIRA_NOT_SET_UP: CollabTool = { ...CONFLUENCE, id: "jira", name: "Jira", connected: false, configured: false, connection_id: null, account_name: null };
const TOOLS = { tools: [CONFLUENCE, SLACK, JIRA_NOT_SET_UP] };
const sseClosed = () => new Response("event: ready\ndata: {}\n\n", { headers: { "Content-Type": "text/event-stream" } });

beforeEach(() => {
  resetConfigForTests();
  sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + 600_000 }));
});

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("the collaboration menu", () => {
  it("lists only the connected tools, each with the icon of its kind", () => {
    const items = collabNav(TOOLS.tools);
    expect(items.map((i) => [i.to, i.text, i.icon])).toEqual([
      ["/collab/confluence", "Confluence", "book"],
      ["/collab/slack", "Slack", "chat"],
    ]);
  });
});

describe("the list of tools", () => {
  it("groups tools by connected, available and not set up, and puts connected ones in the menu", async () => {
    mockApi({ ...SIGNED_IN, "/v1/me/collab": TOOLS });
    renderAt("/collab");
    expect(await screen.findByRole("heading", { name: "Connected" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Not available on this system" })).toBeInTheDocument();
    expect(screen.getByText("Connected as Dana @ acme")).toBeInTheDocument();
    expect(screen.getByText("A system admin sets it up on the Integrations page.")).toBeInTheDocument();
    const menu = screen.getAllByRole("navigation")[0];
    expect(await within(menu).findByRole("link", { name: "Confluence" })).toHaveAttribute("href", "/collab/confluence");
    expect(within(menu).queryByRole("link", { name: "Jira" })).toBeNull();
  });
});

describe("a personal API token", () => {
  it("connects Jira with the person's own token when no Atlassian app is set up", async () => {
    const jira = { ...JIRA_NOT_SET_UP, token_connect: true };
    let sent: unknown = null;
    mockApi({
      ...SIGNED_IN,
      "/v1/me/collab": { tools: [CONFLUENCE, jira] },
      "/v1/me/integrations/confluence/token": (_path: string, init?: RequestInit) => {
        sent = JSON.parse(String(init?.body));
        return { id: "c2", provider: "confluence" };
      },
    });
    const user = userEvent.setup();
    renderAt("/collab");
    await user.click(await screen.findByRole("button", { name: "Connect with a personal token" }));
    const form = screen.getByRole("form", { name: "Connect with a personal API token" });
    expect(within(form).getByText("read:jira-work write:jira-work read:jira-user")).toBeInTheDocument();
    await user.type(within(form).getByLabelText("Atlassian site"), "acme");
    await user.type(within(form).getByLabelText("Your Atlassian account's email"), "dana@acme.com");
    await user.type(within(form).getByLabelText("API token"), "tok-1");
    await user.click(within(form).getByRole("button", { name: "Connect" }));
    await waitFor(() => expect(sent).toEqual({ site: "acme", email: "dana@acme.com", api_token: "tok-1" }));
  });
});

describe("a document tool", () => {
  it("lists, opens a page as text with its comments, and adds to it", async () => {
    const fetch = mockApi({
      ...SIGNED_IN,
      "/v1/me/collab": TOOLS,
      "/v1/me/collab/stream": sseClosed,
      "/v1/me/collab/updates": [],
      "/v1/me/collab/confluence/items": {
        items: [
          { id: "11", title: "Plan", kind: "page", subtitle: "Engineering", url: "https://acme.atlassian.net/wiki/x/11", updated_at: null, opens: null, status: null, status_tone: null, author: null, unread: false },
        ],
        next_cursor: null,
      },
      "/v1/me/collab/confluence/item": {
        id: "11",
        kind: "page",
        title: "Plan",
        body: "## Goals\n\nShip **it**",
        url: "https://acme.atlassian.net/wiki/x/11",
        facts: [{ key: "space", value: "Engineering" }],
        comments: [{ id: "c1", author: "Lee", body: "Nice", at: null }],
        status: null,
        status_tone: null,
      },
      "/v1/me/collab/confluence/actions/append": { message: ["נוסף", "Added to the page."], item_id: "11", item_kind: "page", url: null },
    });
    const user = userEvent.setup();
    renderAt("/collab/confluence");
    expect(await screen.findByRole("heading", { name: "Confluence" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open my personal area" })).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: /Plan/ }));
    expect(await screen.findByRole("heading", { name: "Goals" })).toBeInTheDocument();
    expect(screen.getByText("Engineering", { selector: "dd" })).toBeInTheDocument();
    expect(screen.getByText("Comments (1)")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open in Confluence" })).toHaveAttribute("href", "https://acme.atlassian.net/wiki/x/11");

    await user.click(screen.getByRole("button", { name: "Add to the end" }));
    await user.type(screen.getByLabelText("Text"), "More work");
    await user.click(within(screen.getByRole("heading", { name: "Add to the end" }).parentElement!).getByRole("button", { name: "Add to the end" }));
    expect(await screen.findByText("Added to the page.")).toBeInTheDocument();
    const sent = fetch.mock.calls.find(([url]) => String(url).includes("/actions/append"));
    expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ target: "11", values: { text: "More work" } });
  });
});

describe("a chat tool", () => {
  it("shows a channel as a conversation and sends from the composer", async () => {
    const fetch = mockApi({
      ...SIGNED_IN,
      "/v1/me/collab": TOOLS,
      "/v1/me/collab/stream": sseClosed,
      "/v1/me/collab/updates": [],
      "/v1/me/collab/slack/items": {
        items: [{ id: "C1", title: "#general", kind: "channel", subtitle: null, url: null, updated_at: null, opens: null, status: null, status_tone: null, author: null, unread: false }],
        next_cursor: null,
      },
      "/v1/me/collab/slack/item": {
        id: "C1",
        kind: "channel",
        title: "#general",
        body: "",
        url: null,
        facts: [],
        comments: [{ id: "1", author: "Dana", body: "hello", at: null }],
        status: null,
        status_tone: null,
      },
      "/v1/me/collab/slack/actions/post": { message: ["נשלח", "The message was sent."], item_id: "C1", item_kind: "channel", url: null },
    });
    const user = userEvent.setup();
    renderAt("/collab/slack?c=channels&k=channel&i=C1");
    expect(await screen.findByText("hello")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Message"), "hi all");
    await user.click(screen.getByRole("button", { name: "Send a message" }));
    await waitFor(() => expect(fetch.mock.calls.some(([url]) => String(url).includes("/slack/actions/post"))).toBe(true));
    expect(await screen.findByText("The message was sent.")).toBeInTheDocument();
  });
});

describe("an issue tool", () => {
  it("changes an issue's status from its own transitions, and takes it with one press", async () => {
    const JIRA: CollabTool = {
      ...CONFLUENCE,
      id: "jira",
      name: "Jira",
      layout: "issues",
      collections: [{ id: "mine", label: ["משויכות אליי", "Assigned to me"], icon: "user", searchable: true, hidden: false, needs_query: false }],
      actions: [
        {
          id: "transition",
          label: ["שינוי סטטוס", "Change status"],
          on: "item",
          applies_to: ["issue"],
          confirm: null,
          fields: [{ name: "transition", label: ["סטטוס חדש", "New status"], kind: "select", required: true, options: [], options_from: "transitions", from_parent: false, options_for_target: true }],
        },
        { id: "assign_to_me", label: ["לקחת אליי", "Assign to me"], on: "item", applies_to: ["issue"], confirm: null, fields: [] },
      ],
    };
    const fetch = mockApi({
      ...SIGNED_IN,
      "/v1/me/collab": { tools: [JIRA] },
      "/v1/me/collab/stream": sseClosed,
      "/v1/me/collab/updates": [],
      "/v1/me/collab/jira/items": (path: string) =>
        path.includes("collection=transitions")
          ? { items: [{ id: "31", title: "Done", kind: "transition", subtitle: null, url: null, updated_at: null, opens: null, status: null, status_tone: null, author: null, unread: false }], next_cursor: null }
          : { items: [], next_cursor: null },
      "/v1/me/collab/jira/item": {
        id: "SF-7", kind: "issue", title: "SF-7 · Fix login", body: "", url: null, facts: [], comments: [], status: "To Do", status_tone: "info",
      },
      "/v1/me/collab/jira/actions/transition": { message: ["", "The status was changed."], item_id: "SF-7", item_kind: "issue", url: null },
      "/v1/me/collab/jira/actions/assign_to_me": { message: ["", "The issue is assigned to you."], item_id: "SF-7", item_kind: "issue", url: null },
    });
    const user = userEvent.setup();
    renderAt("/collab/jira?c=mine&k=issue&i=SF-7");
    expect(await screen.findByText("To Do")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Change status" }));
    const select = await screen.findByLabelText("New status");
    await waitFor(() => expect(within(select).getByRole("option", { name: "Done" })).toBeInTheDocument());
    expect(fetch.mock.calls.some(([url]) => String(url).includes("collection=transitions&parent=SF-7"))).toBe(true);
    await user.selectOptions(select, "31");
    await user.click(within(screen.getByRole("heading", { name: "Change status" }).parentElement!).getByRole("button", { name: "Change status" }));
    expect(await screen.findByText("The status was changed.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Assign to me" }));
    expect(await screen.findByText("The issue is assigned to you.")).toBeInTheDocument();
  });
});

describe("dates in forms", () => {
  it("sends a date and time typed in the person's own time zone as an exact moment", async () => {
    const { toSend } = await import("./Collab");
    const action = {
      id: "new_event",
      label: ["", ""] as [string, string],
      on: "collection" as const,
      applies_to: ["calendar"],
      confirm: null,
      fields: [{ name: "start", label: ["", ""] as [string, string], kind: "datetime" as const, required: true, options: [], options_from: null, from_parent: false }],
    };
    const sent = toSend(action, { start: "2026-12-22T10:00", subject: "x" });
    expect(sent.start).toBe(new Date("2026-12-22T10:00").toISOString());
    expect(sent.subject).toBe("x");
  });
});
