// A run's numbers for the run page: tokens, cost, failures and time, per
// run and per step, worked out from its events (or the server's totals
// when the caller can't see the steps).
import type { Run, RunEvent, RunUsage } from "../lib/types";

export interface Usage {
  calls: number;
  input: number;
  output: number;
  cost: number;
  // How many of `calls` had a known price: a local server's are 0, a
  // subscription's or an unknown model's have none.
  priced: number;
}

export const NO_USAGE: Usage = { calls: 0, input: 0, output: 0, cost: 0, priced: 0 };

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}

/** One model call's usage, from its `model_response` event. */
export function callUsage(event: RunEvent): Usage | null {
  if (event.type !== "model_response") return null;
  const u = event.data.usage;
  if (!u || typeof u !== "object") return { ...NO_USAGE, calls: 1 };
  const usage = u as Record<string, unknown>;
  const cost = num(usage.cost_usd);
  return {
    calls: 1,
    input: num(usage.input) ?? 0,
    output: num(usage.output) ?? 0,
    cost: cost ?? 0,
    priced: cost === null ? 0 : 1,
  };
}

export function addUsage(a: Usage, b: Usage): Usage {
  return {
    calls: a.calls + b.calls,
    input: a.input + b.input,
    output: a.output + b.output,
    cost: a.cost + b.cost,
    priced: a.priced + b.priced,
  };
}

export function usageFromEvents(events: RunEvent[]): Usage {
  return events.reduce((sum, e) => {
    const u = callUsage(e);
    return u ? addUsage(sum, u) : sum;
  }, NO_USAGE);
}

export function usageFromServer(usage: RunUsage | null | undefined): Usage | null {
  if (!usage) return null;
  return {
    calls: usage.model_calls,
    input: usage.input_tokens,
    output: usage.output_tokens,
    cost: usage.cost_usd,
    priced: usage.priced_calls,
  };
}

/** A failure worth a look: an agent's turn that failed, or a tool call
 * that didn't succeed. */
export function isFailure(event: RunEvent): boolean {
  if (event.type === "agent_failed") return true;
  return event.type === "tool_result" && event.data.outcome !== "ok";
}

export interface Summary {
  usage: Usage | null;
  failures: number;
  durationMs: number | null;
}

export function summarize(run: Run, events: RunEvent[], active: boolean, now = Date.now()): Summary {
  // The events have every call when the caller can see them; the
  // server's totals are there for those who can't.
  const usage = events.length ? usageFromEvents(events) : usageFromServer(run.usage);
  const start = Date.parse(run.created_at);
  const end = active ? now : Date.parse(run.updated_at);
  return {
    usage,
    failures: events.filter((e) => e.type === "agent_failed").length,
    durationMs: Number.isFinite(start) && Number.isFinite(end) && end >= start ? end - start : null,
  };
}

export type StepState = "running" | "done" | "failed";

export interface StepRow {
  step: number;
  agent: string;
  attempts: number;
  state: StepState;
  durationMs: number | null;
  usage: Usage;
}

/** One row per agent turn, in order: who ran it, how it ended, how long
 * its last try took and what all its tries used. */
export function stepRows(events: RunEvent[]): StepRow[] {
  const rows = new Map<number, StepRow>();
  for (const e of events) {
    if (typeof e.step !== "number") continue;
    if (e.type === "routed") continue;
    let row = rows.get(e.step);
    if (!row) {
      row = { step: e.step, agent: e.agent ?? "", attempts: 0, state: "running", durationMs: null, usage: NO_USAGE };
      rows.set(e.step, row);
    }
    if (e.attempt > row.attempts) {
      row.attempts = e.attempt;
      row.state = "running";
      row.durationMs = null;
    }
    if (e.attempt === row.attempts) {
      if (e.type === "agent_finished") row.state = "done";
      if (e.type === "agent_failed") row.state = "failed";
      if (e.type === "agent_finished" || e.type === "agent_failed") row.durationMs = num(e.data.duration_ms);
    }
    const u = callUsage(e);
    if (u) row.usage = addUsage(row.usage, u);
  }
  return [...rows.values()].sort((a, b) => a.step - b.step);
}

/** The events to list: with `failuresOnly`, just the failures; and the
 * events of a step's earlier tries folded away unless `showRetries`. */
export function visibleEvents(
  events: RunEvent[],
  { failuresOnly, showRetries }: { failuresOnly: boolean; showRetries: boolean },
): { shown: RunEvent[]; foldedRetries: number } {
  const lastAttempt = new Map<number, number>();
  for (const e of events) {
    if (typeof e.step === "number") lastAttempt.set(e.step, Math.max(lastAttempt.get(e.step) ?? 1, e.attempt));
  }
  let folded = 0;
  const shown = events.filter((e) => {
    if (failuresOnly && !isFailure(e)) return false;
    const last = typeof e.step === "number" ? lastAttempt.get(e.step) ?? 1 : 1;
    if (!showRetries && e.attempt < last) {
      folded += 1;
      return false;
    }
    return true;
  });
  return { shown, foldedRetries: folded };
}

export function formatCost(usd: number): string {
  if (usd === 0) return "$0";
  if (usd < 0.01) return `$${usd.toFixed(4)}`;
  return `$${usd.toFixed(2)}`;
}

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const seconds = ms / 1000;
  if (seconds < 59.5) return `${seconds.toFixed(seconds < 10 ? 1 : 0)} s`;
  const total = Math.round(seconds);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")} min`;
}
