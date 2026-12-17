// A finished run's page, with every status the server sends, and a page
// that fails while drawing.
import { render, screen } from "@testing-library/react";
import { resetConfigForTests } from "../lib/auth";
import { I18nProvider } from "../lib/i18n";
import { PageBoundary } from "../shell/PageBoundary";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { StatusBadge } from "./common";
import type { RunStatus } from "../lib/types";

beforeEach(() => {
  resetConfigForTests();
  sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + 600_000 }));
});

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

const RUN = {
  id: "r1",
  org_id: "org-1",
  swarm_id: "s1",
  swarm_name: "Triage",
  task: "Sort the inbox",
  status: "succeeded",
  result: "All sorted.",
  error: null,
  created_at: "2026-12-16T10:00:00Z",
  updated_at: "2026-12-16T10:01:00Z",
};

describe("run page", () => {
  it("shows a run that succeeded, with its result and steps", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/runs/r1": RUN,
      "/v1/runs/r1/timeline": [
        {
          id: 1,
          run_id: "r1",
          type: "model_response",
          agent: "triage",
          step: 1,
          attempt: 1,
          created_at: "2026-12-16T10:00:30Z",
          data: { model: "openai/llama3.2:latest", content: "Sorted." },
        },
      ],
    });
    renderAt("/runs/r1");
    expect(await screen.findByText("All sorted.")).toHaveAttribute("dir", "ltr");
    expect(screen.getByText("Done")).toBeInTheDocument();
    expect(await screen.findByText("Sorted.")).toBeInTheDocument();
  });

  it("has a badge for every status the server sends (app/api/models.py RunStatus)", () => {
    const statuses: RunStatus[] = ["pending", "running", "succeeded", "failed", "cancelled"];
    for (const status of statuses) {
      const { container, unmount } = render(
        <I18nProvider lang="en">
          <StatusBadge status={status} />
        </I18nProvider>,
      );
      expect(container.textContent).not.toBe(status);
      expect(container.textContent).not.toBe("");
      unmount();
    }
  });

  it("shows a status it doesn't know as it is", () => {
    render(
      <I18nProvider lang="en">
        <StatusBadge status={"paused" as RunStatus} />
      </I18nProvider>,
    );
    expect(screen.getByText("paused")).toBeInTheDocument();
  });
});

describe("page boundary", () => {
  it("shows the error instead of a blank page", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const Broken = () => {
      throw new Error("boom");
    };
    render(
      <I18nProvider lang="en">
        <PageBoundary>
          <Broken />
        </PageBoundary>
      </I18nProvider>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Something on this page failed");
    expect(screen.getByText("boom")).toBeInTheDocument();
  });
});
