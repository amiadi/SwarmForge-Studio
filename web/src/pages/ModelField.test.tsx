// The swarm editor's model field: picking from a local server's models,
// or typing a provider/model name.
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";

const OLLAMA = {
  id: "k1",
  name: "lab Ollama",
  kind: "local",
  provider: "ollama",
  api_base: "http://ollama:11434",
  has_api_key: false,
  secret_hint: null,
  is_default: true,
  created_by: "u1",
  last_used_at: null,
  created_at: "2026-12-16T10:00:00Z",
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

const body = (init?: RequestInit) => JSON.parse(String(init?.body));

async function fillSwarm() {
  await userEvent.type(await screen.findByLabelText("Swarm name"), "local test");
  await userEvent.type(screen.getByLabelText("Instructions for the agent"), "Say hi.");
}

describe("model field", () => {
  it("offers a local server's models and saves the chosen one with openai/", async () => {
    const saved = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/tools": [],
      "/v1/model-credentials": [OLLAMA],
      "/v1/model-credentials/k1/models": { ok: true, models: ["llama3.2:latest", "qwen3:8b"], error: null },
      "/v1/swarms": (_p: string, init?: RequestInit) => {
        if (init?.method === "POST") saved(body(init));
        return { id: "s1", name: "local test", agents: [] };
      },
    });
    renderAt("/swarms/new");
    await fillSwarm();
    await screen.findByRole("option", { name: "qwen3:8b" });
    const select = screen.getByLabelText("Model");
    expect(screen.getByRole("group", { name: "lab Ollama" })).toBeInTheDocument();
    await userEvent.selectOptions(select, "openai/qwen3:8b");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saved).toHaveBeenCalled());
    expect(saved.mock.calls[0][0].agents[0].model).toBe("openai/qwen3:8b");
  });

  it("lets you type another model, which must name its provider", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/tools": [],
      "/v1/model-credentials": [OLLAMA],
      "/v1/model-credentials/k1/models": { ok: true, models: ["llama3.2:latest"], error: null },
    });
    renderAt("/swarms/new");
    await screen.findByRole("option", { name: "llama3.2:latest" });
    const select = screen.getByLabelText("Model");
    await userEvent.selectOptions(select, "__other__");
    const typed = screen.getByRole("textbox", { name: "Another model (type it)" }) as HTMLInputElement;
    await userEvent.type(typed, "llama3.2:latest");
    expect(typed.validity.patternMismatch).toBe(true);
    await userEvent.clear(typed);
    await userEvent.type(typed, "anthropic/claude-x");
    expect(typed.validity.patternMismatch).toBe(false);
  });

  it("says when a server's list can't be read, and keeps typing open", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/tools": [],
      "/v1/model-credentials": [OLLAMA],
      "/v1/model-credentials/k1/models": { ok: false, models: [], error: "the server answered HTTP 404" },
    });
    renderAt("/swarms/new");
    expect(await screen.findByText(/Couldn't read the model list from lab Ollama: the server answered HTTP 404/)).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Another model (type it)" })).toBeInTheDocument();
  });

  it("lets free text fields take the direction of what is typed", async () => {
    mockApi({ ...SIGNED_IN, "/v1/tools": [], "/v1/model-credentials": [] });
    renderAt("/swarms/new");
    expect(await screen.findByLabelText("Swarm name")).toHaveAttribute("dir", "auto");
    expect(screen.getByLabelText("Instructions for the agent")).toHaveAttribute("dir", "auto");
  });

  it("is a plain text field when no local server is saved", async () => {
    mockApi({ ...SIGNED_IN, "/v1/tools": [], "/v1/model-credentials": [] });
    renderAt("/swarms/new");
    const field = (await screen.findByLabelText("Model")) as HTMLInputElement;
    await waitFor(() => expect(field.tagName).toBe("INPUT"));
    expect(field.pattern).toBe("\\S+/\\S+");
  });
});
