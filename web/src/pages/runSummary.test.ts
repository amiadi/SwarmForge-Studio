import type { Run, RunEvent } from "../lib/types";
import {
  formatCost,
  formatDuration,
  stepRows,
  summarize,
  usageFromEvents,
  visibleEvents,
} from "./runSummary";

let nextId = 1;
const ev = (
  type: string,
  data: Record<string, unknown> = {},
  { step = 1, attempt = 1, agent = "triage" }: { step?: number; attempt?: number; agent?: string } = {},
): RunEvent => ({
  id: nextId++,
  run_id: "r",
  type,
  agent,
  step,
  attempt,
  created_at: "2026-12-19T10:00:00Z",
  data,
});

const call = (input: number, output: number, cost: number | null, where = {}) =>
  ev("model_response", { usage: { input, output, cost_usd: cost } }, where);

const RUN: Run = {
  id: "r",
  org_id: "o",
  swarm_id: "s",
  task: "t",
  status: "succeeded",
  result: "ok",
  error: null,
  created_at: "2026-12-19T10:00:00Z",
  updated_at: "2026-12-19T10:01:30Z",
};

describe("usage", () => {
  it("adds up tokens and the calls that have a price", () => {
    const usage = usageFromEvents([call(100, 20, 0.003), ev("tool_call"), call(50, 10, null)]);
    expect(usage).toEqual({ calls: 2, input: 150, output: 30, cost: 0.003, priced: 1 });
  });

  it("counts a call with no usage reported as a call without a price", () => {
    expect(usageFromEvents([ev("model_response", { content: "x" })])).toEqual({
      calls: 1,
      input: 0,
      output: 0,
      cost: 0,
      priced: 0,
    });
  });
});

describe("summarize", () => {
  it("uses the events when there are any, and the server's totals when not", () => {
    const withUsage: Run = {
      ...RUN,
      usage: { model_calls: 3, input_tokens: 9, output_tokens: 1, cost_usd: 0, priced_calls: 3 },
    };
    expect(summarize(withUsage, [call(1, 1, 0)], false).usage?.calls).toBe(1);
    expect(summarize(withUsage, [], false).usage).toEqual({ calls: 3, input: 9, output: 1, cost: 0, priced: 3 });
    expect(summarize(RUN, [], false).usage).toBeNull();
  });

  it("counts failed turns and times a finished run from start to its last update", () => {
    const s = summarize(RUN, [ev("agent_failed"), ev("tool_result", { outcome: "error" })], false);
    expect(s.failures).toBe(1);
    expect(s.durationMs).toBe(90_000);
  });

  it("times a run still going up to now", () => {
    expect(summarize(RUN, [], true, Date.parse("2026-12-19T10:00:05Z")).durationMs).toBe(5000);
  });
});

describe("stepRows", () => {
  it("gives one row per step, with its last try's outcome and all tries' usage", () => {
    const rows = stepRows([
      ev("agent_started"),
      call(10, 5, 0.001),
      ev("agent_failed", { duration_ms: 400 }),
      ev("agent_started", {}, { attempt: 2 }),
      call(10, 5, 0.001, { attempt: 2 }),
      ev("agent_finished", { duration_ms: 900 }, { attempt: 2 }),
      ev("routed", { next_agent: "writer" }),
      ev("agent_started", {}, { step: 2, agent: "writer" }),
    ]);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toMatchObject({ step: 1, agent: "triage", attempts: 2, state: "done", durationMs: 900 });
    expect(rows[0].usage).toMatchObject({ calls: 2, input: 20, output: 10 });
    expect(rows[1]).toMatchObject({ step: 2, agent: "writer", state: "running", durationMs: null });
  });
});

describe("visibleEvents", () => {
  const events = [
    ev("tool_result", { outcome: "error" }),
    ev("agent_failed"),
    ev("agent_started", {}, { attempt: 2 }),
    ev("tool_result", { outcome: "ok" }, { attempt: 2 }),
    ev("agent_finished", {}, { attempt: 2 }),
  ];

  it("folds a step's earlier tries away", () => {
    const { shown, foldedRetries } = visibleEvents(events, { failuresOnly: false, showRetries: false });
    expect(shown.map((e) => e.type)).toEqual(["agent_started", "tool_result", "agent_finished"]);
    expect(foldedRetries).toBe(2);
  });

  it("shows only failures, earlier tries included when asked", () => {
    const { shown } = visibleEvents(events, { failuresOnly: true, showRetries: true });
    expect(shown.map((e) => e.type)).toEqual(["tool_result", "agent_failed"]);
  });
});

describe("format", () => {
  it("writes small costs with more digits and nothing as $0", () => {
    expect(formatCost(0)).toBe("$0");
    expect(formatCost(0.0031)).toBe("$0.0031");
    expect(formatCost(1.5)).toBe("$1.50");
  });

  it("writes durations in ms, seconds or minutes", () => {
    expect(formatDuration(420)).toBe("420 ms");
    expect(formatDuration(4200)).toBe("4.2 s");
    expect(formatDuration(42_000)).toBe("42 s");
    expect(formatDuration(119_700)).toBe("2:00 min");
  });
});
