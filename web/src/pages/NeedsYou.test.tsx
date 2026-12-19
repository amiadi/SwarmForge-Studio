// The "needs you" list on the home page, against a mocked API.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import type { AttentionItem } from "../lib/types";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { itemLink } from "./NeedsYou";

const AT = "2026-12-18T10:00:00Z";
const item = (over: Partial<AttentionItem>): AttentionItem => ({
  key: "run_failed:r1",
  kind: "run_failed",
  severity: "high",
  at: AT,
  target_id: "r1",
  name: null,
  swarm_id: "s1",
  swarm_name: "Billing",
  detail: "the model said no",
  extra: {},
  ...over,
});

beforeEach(() => {
  resetConfigForTests();
  sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + 600_000 }));
});

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

const HOME = {
  ...SIGNED_IN,
  "/v1/runs": [],
  "/v1/swarms": [],
  "/v1/model-credentials": [],
};

describe("needs you", () => {
  it("says when nothing needs you", async () => {
    mockApi(HOME);
    renderAt("/");
    expect(await screen.findByText("Nothing needs you in this space right now.")).toBeInTheDocument();
  });

  it("lists what needs you with links, and clears an item", async () => {
    const cleared: string[] = [];
    let items = [
      item({}),
      item({
        key: "schedule_paused:sc1:x",
        kind: "schedule_paused",
        target_id: "sc1",
        name: "nightly",
        detail: "the owner left",
      }),
      item({
        key: "api_key_expiring:k1:x",
        kind: "api_key_expiring",
        severity: "medium",
        target_id: "k1",
        name: "ci",
        swarm_id: null,
        swarm_name: null,
        detail: null,
        extra: { expired: "false", prefix: "sfk_ab" },
      }),
    ];
    mockApi({
      ...HOME,
      "/v1/attention": () => ({ items, dismissed: cleared.length }),
      "/v1/attention/dismissals": (_path: string, init?: RequestInit) => {
        const key = JSON.parse(String(init?.body)).key as string;
        cleared.push(key);
        items = items.filter((i) => i.key !== key);
        return new Response(null, { status: 204 });
      },
    });
    const user = userEvent.setup();
    renderAt("/");
    const run = await screen.findByRole("link", { name: "A run of Billing failed" });
    expect(run).toHaveAttribute("href", "/runs/r1");
    expect(screen.getByText("the model said no")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "The schedule nightly of Billing was paused" })).toHaveAttribute(
      "href",
      "/swarms/s1",
    );
    expect(screen.getByRole("link", { name: /Your API key ci expires on/ })).toHaveAttribute("href", "/account");
    const list = screen.getByRole("region", { name: /Needs you/ });
    await user.click(within(list).getByRole("button", { name: "Clear from the list: A run of Billing failed" }));
    await waitFor(() => expect(screen.queryByRole("link", { name: "A run of Billing failed" })).toBeNull());
    expect(cleared).toEqual(["run_failed:r1"]);
    expect(await screen.findByRole("button", { name: "Show cleared (1)" })).toBeInTheDocument();
  });
});

describe("itemLink", () => {
  it("sends each kind where it's fixed", () => {
    expect(itemLink(item({}))).toBe("/runs/r1");
    expect(itemLink(item({ kind: "swarm_no_sponsor", target_id: "s2", swarm_id: "s2" }))).toBe("/swarms/s2");
    expect(itemLink(item({ kind: "schedule_failing", target_id: "sc1", swarm_id: "s1" }))).toBe("/swarms/s1");
  });
});
