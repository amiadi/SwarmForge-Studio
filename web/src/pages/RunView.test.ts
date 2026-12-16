import { translate } from "../lib/i18n";
import type { RunEvent } from "../lib/types";
import { eventTitle, mergeEvents } from "./RunView";

const ev = (id: number, type = "tool_call", data: Record<string, unknown> = {}): RunEvent => ({
  id,
  run_id: "r",
  type,
  agent: "triage",
  step: 1,
  attempt: 1,
  created_at: "2026-12-16T10:00:00Z",
  data,
});

describe("mergeEvents", () => {
  it("keeps one copy of each event, in order", () => {
    const merged = mergeEvents([ev(1), ev(3)], [ev(2), ev(3, "tool_result")]);
    expect(merged.map((e) => e.id)).toEqual([1, 2, 3]);
    expect(merged[2].type).toBe("tool_result");
  });
});

describe("eventTitle", () => {
  const t = (k: Parameters<typeof translate>[1], v?: Record<string, string | number>) => translate("en", k, v);
  it("names the tool", () => {
    expect(eventTitle(ev(1, "tool_call", { tool: "web_search" }), t)).toContain("web_search");
  });
  it("copes with an event type it doesn't know", () => {
    expect(eventTitle(ev(1, "something_new"), t)).toBe("triage something_new");
  });
});
