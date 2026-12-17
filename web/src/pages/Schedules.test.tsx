// A swarm's schedules on its page: the list, adding one, pausing,
// running one now, and what a viewer sees.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import { translate } from "../lib/i18n";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { describeSpec, weekdayNames } from "./Schedules";

const SWARM = {
  id: "s1",
  name: "reports",
  description: null,
  agents: [{ name: "a", model: "m", system_prompt: "p", tool_names: [], max_tool_rounds: 5 }],
  max_steps: 50,
  version: 2,
  created_at: "2026-12-16T10:00:00Z",
  updated_at: "2026-12-16T10:00:00Z",
};

const SCHEDULE = {
  id: "sc1",
  org_id: "org-1",
  swarm_id: "s1",
  name: "morning report",
  task: "write the morning report",
  spec: { kind: "weekly", days: [0, 4], time: "08:30" },
  timezone: "Asia/Jerusalem",
  credential_id: null,
  enabled: true,
  created_by: "u1",
  last_run_id: "r9",
  last_fired_at: "2026-12-13T06:30:00Z",
  last_error: null,
  last_run_status: "succeeded",
  next_runs: ["2026-12-17T06:30:00Z"],
  scheduler: "ok",
  created_at: "2026-12-10T10:00:00Z",
  updated_at: "2026-12-10T10:00:00Z",
};

const t = (key: Parameters<typeof translate>[1], vars?: Record<string, string | number>) => translate("en", key, vars);

beforeEach(() => {
  resetConfigForTests();
  sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + 600_000 }));
});

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

const body = (init?: RequestInit) => JSON.parse(String(init?.body));

function routes(extra: Record<string, unknown> = {}, schedules: unknown[] = [SCHEDULE]) {
  return {
    ...SIGNED_IN,
    "/v1/swarms/s1": SWARM,
    "/v1/tools": [],
    "/v1/model-credentials": [],
    "/v1/swarms/s1/schedules": schedules,
    ...extra,
  };
}

describe("schedule words", () => {
  it("says each kind in words", () => {
    expect(describeSpec({ kind: "weekly", days: [0, 4], time: "08:30" }, t, "en")).toBe(
      `On ${weekdayNames("en")[0]}, ${weekdayNames("en")[4]} at 08:30`,
    );
    expect(describeSpec({ kind: "daily", time: "07:00" }, t, "en")).toBe("Every day at 07:00");
    expect(describeSpec({ kind: "monthly", day: 1, time: "06:00" }, t, "en")).toBe(
      "On day 1 of every month at 06:00",
    );
    expect(describeSpec({ kind: "once", date: "2027-01-05", time: "09:00" }, t, "en")).toBe(
      "Once, 2027-01-05 at 09:00",
    );
    expect(describeSpec({ kind: "cron", cron: "0 9 * * 1-5" }, t, "en")).toBe("By cron: 0 9 * * 1-5");
  });

  it("starts the week on Sunday", () => {
    expect(weekdayNames("en")[0]).toMatch(/^Sun/);
  });
});

describe("a swarm's schedules", () => {
  it("lists them with the next and last run", async () => {
    mockApi(routes());
    renderAt("/swarms/s1");
    const row = await screen.findByRole("listitem", { name: "morning report" });
    expect(within(row).getByText(/at 08:30/)).toBeInTheDocument();
    expect(within(row).getByText("(Asia/Jerusalem)")).toBeInTheDocument();
    expect(within(row).getByText("Next run")).toBeInTheDocument();
    expect(within(row).getByRole("link", { name: /2026/ })).toHaveAttribute("href", "/runs/r9");
    expect(within(row).getByText("Done")).toBeInTheDocument();
  });

  it("shows why the last firing started nothing, and a schedule Temporal lost", async () => {
    const recreate = vi.fn((_sent: unknown) => SCHEDULE);
    mockApi(
      routes({ "/v1/swarms/s1/schedules/sc1": (_: string, init?: RequestInit) => recreate(body(init)) }, [
        { ...SCHEDULE, last_error: "no default saved model credential", scheduler: "missing" },
      ]),
    );
    renderAt("/swarms/s1");
    expect(await screen.findByText("Last time no run started: no default saved model credential")).toBeInTheDocument();
    expect(screen.getByText(/doesn't have this schedule/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Recreate" }));
    await waitFor(() => expect(recreate).toHaveBeenCalledWith({}));
  });

  it("adds a weekly schedule", async () => {
    const created = vi.fn((_sent?: unknown) => SCHEDULE);
    mockApi(
      routes(
        {
          "/v1/swarms/s1/schedules": (_: string, init?: RequestInit) =>
            init?.method === "POST" ? created(body(init)) : [],
        },
        [],
      ),
    );
    renderAt("/swarms/s1");
    expect(await screen.findByText("This swarm has no schedules yet.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "+ New schedule" }));
    const form = screen.getByRole("form", { name: "New schedule" });
    await userEvent.type(within(form).getByLabelText("Schedule name"), "twice a week");
    await userEvent.type(within(form).getByLabelText("Task"), "sum up the week");
    await userEvent.selectOptions(within(form).getByLabelText("Repeats"), "weekly");
    const days = weekdayNames("en");
    // Sunday is on by default; add Thursday.
    await userEvent.click(within(form).getByLabelText(days[4]));
    const time = within(form).getByLabelText("Time");
    await userEvent.clear(time);
    await userEvent.type(time, "09:15");
    const zone = within(form).getByLabelText("Time zone");
    await userEvent.clear(zone);
    await userEvent.type(zone, "Asia/Jerusalem");
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(created).toHaveBeenCalled());
    expect(created).toHaveBeenCalledWith({
      name: "twice a week",
      task: "sum up the week",
      spec: { kind: "weekly", days: [0, 4], time: "09:15" },
      timezone: "Asia/Jerusalem",
      credential_id: null,
    });
  });

  it("asks for a day before saving a weekly schedule with none", async () => {
    const created = vi.fn((_sent?: unknown) => SCHEDULE);
    mockApi(routes({ "/v1/swarms/s1/schedules": (_: string, init?: RequestInit) => (init?.method === "POST" ? created() : []) }, []));
    renderAt("/swarms/s1");
    await userEvent.click(await screen.findByRole("button", { name: "+ New schedule" }));
    const form = screen.getByRole("form", { name: "New schedule" });
    await userEvent.type(within(form).getByLabelText("Schedule name"), "x");
    await userEvent.type(within(form).getByLabelText("Task"), "y");
    await userEvent.selectOptions(within(form).getByLabelText("Repeats"), "weekly");
    await userEvent.click(within(form).getByLabelText(weekdayNames("en")[0]));
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Pick at least one day.")).toBeInTheDocument();
    expect(created).not.toHaveBeenCalled();
  });

  it("pauses one and runs one now", async () => {
    const patched = vi.fn((_sent: unknown) => ({ ...SCHEDULE, enabled: false }));
    mockApi(
      routes({
        "/v1/swarms/s1/schedules/sc1": (_: string, init?: RequestInit) => patched(body(init)),
        "/v1/swarms/s1/schedules/sc1/run": {
          id: "r10",
          org_id: "org-1",
          swarm_id: "s1",
          task: "write the morning report",
          status: "running",
          result: null,
          error: null,
          trigger: "schedule",
          schedule_id: "sc1",
          swarm_name: "reports",
          created_at: "2026-12-16T10:00:00Z",
          updated_at: "2026-12-16T10:00:00Z",
        },
        "/v1/runs/r10": {
          id: "r10",
          org_id: "org-1",
          swarm_id: "s1",
          task: "write the morning report",
          status: "running",
          result: null,
          error: null,
          trigger: "schedule",
          swarm_name: "reports",
          created_at: "2026-12-16T10:00:00Z",
          updated_at: "2026-12-16T10:00:00Z",
        },
        "/v1/runs/r10/timeline": [],
      }),
    );
    renderAt("/swarms/s1");
    const row = await screen.findByRole("listitem", { name: "morning report" });
    await userEvent.click(within(row).getByRole("button", { name: "Pause" }));
    await waitFor(() => expect(patched).toHaveBeenCalledWith({ enabled: false }));
    // The buttons stay disabled until the pause has finished; a click before
    // that does nothing (it failed this way on a slow CI runner).
    const runNow = within(row).getByRole("button", { name: "Run now" });
    await waitFor(() => expect(runNow).toBeEnabled());
    await userEvent.click(runNow);
    // Wait for something only the run page has: the swarm page's own
    // "reports" heading would match at once and then go away.
    expect(await screen.findByRole("link", { name: "Scheduled" })).toHaveAttribute(
      "href",
      "/swarms/s1",
    );
    expect(screen.getByRole("heading", { name: /reports/ })).toBeInTheDocument();
  });

  it("shows a viewer the schedules without the buttons", async () => {
    mockApi({
      ...routes(),
      "/v1/me/orgs": [{ id: "org-1", name: "Acme", roles: ["viewer"], personal: false, home: true }],
      "/v1/me": { user_id: "u2", org_id: "org-1", roles: ["viewer"], system_admin: false },
    });
    renderAt("/swarms/s1");
    const row = await screen.findByRole("listitem", { name: "morning report" });
    expect(within(row).queryByRole("button")).toBeNull();
    expect(screen.queryByRole("button", { name: "+ New schedule" })).toBeNull();
  });
});
