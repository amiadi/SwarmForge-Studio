// The swarm form's time limit for one agent turn: minutes on the page,
// seconds in the API.
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import type { Swarm } from "../lib/types";
import { CONFIG, SIGNED_IN, mockApi, renderAt } from "../test-utils";

const SWARM: Swarm = {
  id: "s1",
  org_id: "org-1",
  name: "Local",
  description: null,
  agents: [{ name: "a", model: "openai/m", system_prompt: "s", tool_names: [], max_tool_rounds: 5 }],
  max_steps: 50,
  turn_timeout_seconds: 1200,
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

function open(swarm: Swarm, put = vi.fn()) {
  mockApi({
    ...SIGNED_IN,
    "/app/config.json": { ...CONFIG, max_turn_timeout_seconds: 3600 },
    "/v1/tools": [],
    "/v1/model-credentials": [],
    "/v1/swarms/s1": (_: string, init?: RequestInit) => {
      if (init?.method === "PUT") put(JSON.parse(String(init.body)));
      return swarm;
    },
  });
  renderAt("/swarms/s1");
  return put;
}

describe("longest agent turn", () => {
  it("shows minutes, the server's maximum, and saves seconds", async () => {
    const put = open(SWARM);
    const field = await screen.findByLabelText("Longest agent turn (minutes)");
    expect(field).toHaveValue(20);
    expect(await screen.findByText(/Up to 60 minutes on this server/)).toBeInTheDocument();
    await userEvent.clear(field);
    await userEvent.type(field, "45");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(put).toHaveBeenCalledWith(expect.objectContaining({ turn_timeout_seconds: 2700 })));
  });

  it("keeps a value that isn't whole minutes", async () => {
    const put = open({ ...SWARM, turn_timeout_seconds: 90 });
    expect(await screen.findByLabelText("Longest agent turn (minutes)")).toHaveValue(1.5);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(put).toHaveBeenCalledWith(expect.objectContaining({ turn_timeout_seconds: 90 })));
  });

  it("starts from five minutes with an older server", async () => {
    open({ ...SWARM, turn_timeout_seconds: undefined });
    expect(await screen.findByLabelText("Longest agent turn (minutes)")).toHaveValue(5);
  });
});
