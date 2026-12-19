// The run form says what's missing before a run can start.
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import type { Readiness, Swarm } from "../lib/types";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";

const SWARM: Swarm = {
  id: "s1",
  org_id: "org-1",
  name: "Billing",
  description: null,
  agents: [],
  max_steps: 50,
  version: 1,
  created_at: "",
  updated_at: "",
  my_access: "own",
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

function routes(readiness: Readiness) {
  return {
    ...SIGNED_IN,
    "/v1/swarms": [SWARM],
    "/v1/model-credentials": [],
    "/v1/swarms/s1/readiness": readiness,
  };
}

describe("run form", () => {
  it("turns the button off and says what's missing, with where to fix it", async () => {
    mockApi(
      routes({
        ready: false,
        level: "own",
        missing: [
          { code: "no_model_key", detail: null, fix: "/keys", can_fix: true },
          { code: "tool_refused", detail: "agent 'a': tool 'calc' is denied", fix: "/policy", can_fix: false },
        ],
      }),
    );
    const user = userEvent.setup();
    renderAt("/runs/new?swarm=s1");
    expect(await screen.findByText("What's missing before this can run")).toBeInTheDocument();
    expect(screen.getByText("There's no saved model key in this space.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Fix it" })).toHaveAttribute("href", "/keys");
    expect(screen.getByText(/tool 'calc' is denied/)).toBeInTheDocument();
    expect(screen.getByText("Ask an organization admin.")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Task"), "do it");
    expect(screen.getByRole("button", { name: "Start run" })).toBeDisabled();
  });

  it("lets a ready swarm run", async () => {
    mockApi(routes({ ready: true, level: "own", missing: [] }));
    const user = userEvent.setup();
    renderAt("/runs/new?swarm=s1");
    await user.type(await screen.findByLabelText("Task"), "do it");
    expect(screen.queryByText("What's missing before this can run")).toBeNull();
    expect(screen.getByRole("button", { name: "Start run" })).toBeEnabled();
  });
});
