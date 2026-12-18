// Teams and access to each swarm: the Teams pages, a swarm's access
// panel, what a swarm page lets each level do, a new swarm's access
// choices, and a run whose steps the caller may not see.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";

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

/** Signed in as a member with the given role (not an admin). */
function signedInAs(role: "viewer" | "editor") {
  return {
    ...SIGNED_IN,
    "/v1/me/orgs": [{ id: "org-1", name: "Acme", roles: [role], personal: false, home: true }],
    "/v1/me": { user_id: "u1", org_id: "org-1", roles: [role], system_admin: false },
  };
}

const TEAM = {
  id: "t1",
  org_id: "org-1",
  name: "Support",
  description: "First line",
  created_by: "u9",
  created_at: "2026-12-17T10:00:00Z",
  updated_at: "2026-12-17T10:00:00Z",
  member_count: 2,
  my_membership: "maintainer",
  swarm_count: 1,
  members: [
    { user_id: "u1", maintainer: true, added_by: "u9", added_at: "2026-12-17T10:00:00Z" },
    { user_id: "u2", maintainer: false, added_by: "u1", added_at: "2026-12-17T10:00:00Z" },
  ],
};

const SWARM = {
  id: "s1",
  name: "reports",
  description: null,
  agents: [{ name: "a", model: "m", system_prompt: "p", tool_names: [], max_tool_rounds: 5 }],
  max_steps: 50,
  version: 2,
  created_at: "2026-12-16T10:00:00Z",
  updated_at: "2026-12-16T10:00:00Z",
  visibility: "private",
  org_level: "view",
  owner_team_id: "t1",
  sponsor_id: "u1",
  my_access: "own",
};

const ACCESS = {
  swarm_id: "s1",
  visibility: "private",
  org_level: "view",
  owner_team_id: "t1",
  sponsor_id: "u1",
  my_access: "own",
  my_uncapped: "own",
  my_sources: [{ kind: "sponsor", level: "own", detail: {} }],
  can_manage: true,
  grants: [
    {
      id: "g1",
      principal_type: "user",
      principal_id: "u3",
      level: "run",
      expires_at: null,
      reason: "on call",
      granted_by: "u1",
      created_at: "2026-12-17T10:00:00Z",
      active: true,
    },
  ],
};

function swarmRoutes(extra: Record<string, unknown> = {}) {
  return {
    "/v1/swarms/s1": SWARM,
    "/v1/swarms/s1/access": ACCESS,
    "/v1/swarms/s1/schedules": [],
    "/v1/teams": [TEAM],
    "/v1/tools": [],
    "/v1/model-credentials": [],
    ...extra,
  };
}

describe("teams", () => {
  it("lists the teams and lets an admin make one", async () => {
    const created = vi.fn((_sent: unknown) => ({ ...TEAM, id: "t2", name: "Ops", members: [] }));
    mockApi({
      ...SIGNED_IN,
      "/v1/members": [],
      "/v1/teams": (_: string, init?: RequestInit) => (init?.method === "POST" ? created(body(init)) : [TEAM]),
      "/v1/teams/t2": { ...TEAM, id: "t2", name: "Ops", members: [], my_membership: null },
    });
    renderAt("/teams");
    expect(await screen.findByRole("link", { name: "Support" })).toHaveAttribute("href", "/teams/t1");
    expect(screen.getByText("You maintain it")).toBeInTheDocument();
    expect(screen.getByText(/2 members · Owns 1 swarms/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "New team" }));
    await userEvent.type(screen.getByLabelText("Team name"), "Ops");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(created).toHaveBeenCalledWith({ name: "Ops", description: null }));
    expect(await screen.findByRole("heading", { name: "Ops" })).toBeInTheDocument();
  });

  it("doesn't offer a new team to someone who isn't an admin", async () => {
    mockApi({ ...signedInAs("editor"), "/v1/teams": [] });
    renderAt("/teams");
    expect(await screen.findByText("No teams in the organization yet.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New team" })).not.toBeInTheDocument();
  });

  it("lets a maintainer add a member and make one a maintainer", async () => {
    const added = vi.fn((_sent: unknown) => ({ user_id: "u5", maintainer: false }));
    const changed = vi.fn((_sent: unknown) => ({ user_id: "u2", maintainer: true }));
    mockApi({
      ...signedInAs("editor"),
      "/v1/teams/t1": TEAM,
      "/v1/teams/t1/members": (_: string, init?: RequestInit) => added(body(init)),
      "/v1/teams/t1/members/u2": (_: string, init?: RequestInit) => changed(body(init)),
    });
    renderAt("/teams/t1");
    const members = await screen.findByRole("region", { name: "Team members" });
    // Not an admin, so ids rather than names; the caller is "you".
    expect(within(members).getByText("u1 (You)")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
    await userEvent.click(within(members).getAllByRole("button", { name: "Make maintainer" })[0]);
    await waitFor(() => expect(changed).toHaveBeenCalledWith({ maintainer: true }));
    await userEvent.type(within(members).getByLabelText("Add member"), "u5");
    await userEvent.click(within(members).getByRole("button", { name: "Add" }));
    await waitFor(() => expect(added).toHaveBeenCalledWith({ user_id: "u5", maintainer: false }));
  });

  it("lets a plain member only leave", async () => {
    const left = vi.fn();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    mockApi({
      ...signedInAs("viewer"),
      "/v1/teams": [],
      "/v1/teams/t1": {
        ...TEAM,
        my_membership: "member",
        members: [
          { user_id: "u9", maintainer: true },
          { user_id: "u1", maintainer: false },
        ],
      },
      "/v1/teams/t1/members/u1": (_: string, init?: RequestInit) => {
        left(init?.method);
        return new Response(null, { status: 204 });
      },
    });
    renderAt("/teams/t1");
    const members = await screen.findByRole("region", { name: "Team members" });
    expect(within(members).queryByRole("button", { name: "Make maintainer" })).not.toBeInTheDocument();
    expect(within(members).queryByLabelText("Add member")).not.toBeInTheDocument();
    expect(within(members).queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
    await userEvent.click(within(members).getByRole("button", { name: "Leave team" }));
    await waitFor(() => expect(left).toHaveBeenCalledWith("DELETE"));
    expect(await screen.findByText("No teams in the organization yet.")).toBeInTheDocument();
  });
});

describe("a swarm's access", () => {
  it("shows an owner why they reach it, its grants, and lets them give and take access", async () => {
    const granted = vi.fn((_sent: unknown) => ACCESS.grants[0]);
    const revoked = vi.fn();
    mockApi({
      ...signedInAs("editor"),
      ...swarmRoutes({
        "/v1/swarms/s1/access/grants": (_: string, init?: RequestInit) => granted(body(init)),
        "/v1/swarms/s1/access/grants/g1": () => {
          revoked();
          return new Response(null, { status: 204 });
        },
      }),
    });
    renderAt("/swarms/s1");
    const panel = await screen.findByRole("region", { name: "Who reaches this swarm" });
    expect(within(panel).getByText("Your access: Own")).toBeInTheDocument();
    expect(within(panel).getByText(/Sponsor of the swarm/)).toBeInTheDocument();
    expect(within(panel).getByText(/u3/)).toBeInTheDocument();
    expect(within(panel).getByText(/on call/)).toBeInTheDocument();

    await userEvent.type(within(panel).getByLabelText("Person"), "u4");
    await userEvent.selectOptions(within(panel).getByLabelText("Level"), "edit");
    await userEvent.type(within(panel).getByLabelText("Reason"), "covering");
    await userEvent.click(within(panel).getByRole("button", { name: "Give access" }));
    await waitFor(() =>
      expect(granted).toHaveBeenCalledWith({
        principal_type: "user",
        principal_id: "u4",
        level: "edit",
        reason: "covering",
      }),
    );

    await userEvent.click(within(panel).getByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(revoked).toHaveBeenCalled());
  });

  it("offers no more than the giver has", async () => {
    mockApi({
      ...signedInAs("editor"),
      ...swarmRoutes({
        "/v1/swarms/s1": { ...SWARM, my_access: "edit" },
        "/v1/swarms/s1/access": {
          ...ACCESS,
          my_access: "edit",
          my_sources: [{ kind: "owner_team", level: "edit", detail: { team_id: "t1" } }],
          can_manage: true,
        },
      }),
    });
    renderAt("/swarms/s1");
    const panel = await screen.findByRole("region", { name: "Who reaches this swarm" });
    const levels = within(within(panel).getByLabelText("Level")).getAllByRole("option").map((o) => o.textContent);
    expect(levels).toEqual(["View", "Run", "Edit"]);
  });

  it("says when the role in the organization limits the level", async () => {
    mockApi({
      ...signedInAs("viewer"),
      ...swarmRoutes({
        "/v1/swarms/s1": { ...SWARM, my_access: "run" },
        "/v1/swarms/s1/access": {
          ...ACCESS,
          my_access: "run",
          my_uncapped: "edit",
          my_sources: [{ kind: "grant", level: "edit", detail: { principal_type: "user" } }],
          can_manage: false,
          grants: [],
        },
      }),
    });
    renderAt("/swarms/s1");
    const panel = await screen.findByRole("region", { name: "Who reaches this swarm" });
    expect(within(panel).getByText("Your access: Run")).toBeInTheDocument();
    expect(within(panel).getByText(/limits you to Run \(without it you'd get Edit\)/)).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Give access" })).not.toBeInTheDocument();
  });
});

describe("what a swarm page lets each level do", () => {
  it("lets view only look", async () => {
    mockApi({
      ...signedInAs("editor"),
      ...swarmRoutes({
        "/v1/swarms/s1": { ...SWARM, my_access: "view" },
        "/v1/swarms/s1/access": { ...ACCESS, my_access: "view", my_uncapped: "view", can_manage: false, grants: [] },
      }),
    });
    renderAt("/swarms/s1");
    expect(await screen.findByText("You can view this swarm but not change it.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Run" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });

  it("lets edit change it but not delete it", async () => {
    mockApi({
      ...signedInAs("editor"),
      ...swarmRoutes({
        "/v1/swarms/s1": { ...SWARM, my_access: "edit" },
        "/v1/swarms/s1/access": { ...ACCESS, my_access: "edit", my_uncapped: "edit", can_manage: false, grants: [] },
      }),
    });
    renderAt("/swarms/s1");
    expect(await screen.findByRole("region", { name: "Who reaches this swarm" })).toBeInTheDocument();
    expect(screen.queryByText("You can view this swarm but not change it.")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });

  it("makes a new swarm private unless the creator shares it", async () => {
    const created = vi.fn((_sent: unknown) => ({ ...SWARM, id: "s9" }));
    mockApi({
      ...signedInAs("editor"),
      ...swarmRoutes({
        "/v1/swarms": (_: string, init?: RequestInit) => (init?.method === "POST" ? created(body(init)) : []),
        "/v1/swarms/s9": { ...SWARM, id: "s9" },
        "/v1/swarms/s9/access": ACCESS,
        "/v1/swarms/s9/schedules": [],
      }),
    });
    renderAt("/swarms/new");
    const access = await screen.findByRole("region", { name: "Who reaches this swarm" });
    expect(within(access).getByText(/A new swarm is private/)).toBeInTheDocument();
    // The form opens once the session says the caller may edit.
    await waitFor(() => expect(within(access).getByLabelText("Visibility")).toBeEnabled());
    await userEvent.selectOptions(within(access).getByLabelText("Visibility"), "org");
    await userEvent.selectOptions(within(access).getByLabelText("Level for everyone"), "run");
    await userEvent.selectOptions(within(access).getByLabelText("Owner team"), "t1");
    await userEvent.type(screen.getByLabelText("Swarm name"), "triage");
    await userEvent.type(screen.getByLabelText("Model"), "openai/gpt-4o-mini");
    await userEvent.type(screen.getByLabelText("Instructions for the agent"), "p");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(created).toHaveBeenCalledWith(
        expect.objectContaining({ name: "triage", visibility: "org", org_level: "run", owner_team_id: "t1" }),
      ),
    );
  });
});

describe("a run whose steps are hidden", () => {
  it("shows the result and says why the steps don't show", async () => {
    const timeline = vi.fn(() => []);
    mockApi({
      ...signedInAs("viewer"),
      "/v1/runs/r1": {
        id: "r1",
        org_id: "org-1",
        swarm_id: "s1",
        swarm_name: "reports",
        task: "Sum up",
        status: "succeeded",
        result: "All done.",
        error: null,
        created_at: "2026-12-16T10:00:00Z",
        updated_at: "2026-12-16T10:01:00Z",
        trace_visible: false,
      },
      "/v1/runs/r1/timeline": timeline,
      "/v1/swarms/s1": { ...SWARM, my_access: "run" },
    });
    renderAt("/runs/r1");
    expect(await screen.findByText("All done.")).toBeInTheDocument();
    expect(screen.getByText(/Only the result shows here/)).toBeInTheDocument();
    expect(timeline).not.toHaveBeenCalled();
  });
});
