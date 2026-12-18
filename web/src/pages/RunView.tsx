// One run: its result, and what each agent did, live while it runs.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { atLeast, levelOf, roleLevel } from "../lib/access";
import { api, ApiError, streamEvents } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { RichText, textDir } from "../lib/richtext";
import { useSession } from "../lib/session";
import type { Run, RunEvent, Swarm } from "../lib/types";
import { ErrorNote, isActive, Loading, PageHead, StatusBadge } from "./common";
import { CopyButton } from "./CopyButton";

function str(value: unknown): string {
  if (value === null || value === undefined) return "";
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

export function eventTitle(event: RunEvent, t: (k: Key, v?: Record<string, string | number>) => string): string {
  const d = event.data;
  const vars = {
    agent: event.agent ?? "",
    model: str(d.model),
    tool: str(d.tool),
    outcome: str(d.outcome),
    next: str(d.next_agent) || "—",
  };
  const key = `ev_${event.type}` as Key;
  try {
    return t(key, vars);
  } catch {
    return `${event.agent ?? ""} ${event.type}`;
  }
}

/** What an event shows under its title: a model's words as formatted
 * text, a tool's input and output as they are. */
export function eventBody(event: RunEvent): { text: string; rich: boolean } {
  const d = event.data;
  switch (event.type) {
    case "model_response":
      return { text: str(d.content), rich: typeof d.content === "string" };
    case "tool_call":
      return { text: str(d.arguments), rich: false };
    case "tool_result":
      return { text: str(d.result), rich: false };
    case "agent_finished":
      return { text: str(d.output), rich: typeof d.output === "string" };
    case "agent_failed":
      return { text: str(d.error), rich: false };
    default:
      return { text: "", rich: false };
  }
}

/** Merges new events in, by id, kept in order. */
export function mergeEvents(current: RunEvent[], incoming: RunEvent[]): RunEvent[] {
  const byId = new Map(current.map((e) => [e.id, e]));
  for (const e of incoming) byId.set(e.id, e);
  return [...byId.values()].sort((a, b) => a.id - b.id);
}

function useRunStream(runId: string, initial: Run | undefined) {
  const client = useQueryClient();
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [streaming, setStreaming] = useState(false);
  const lastId = useRef(0);
  const active = initial ? isActive(initial.status) : false;
  const loaded = Boolean(initial);
  // Without the trace only the run's own updates come (app/api/routers/runs.py).
  const hidden = initial?.trace_visible === false;

  useEffect(() => {
    if (!loaded) return;
    const controller = new AbortController();
    let stopped = false;
    const apply = (list: RunEvent[]) => {
      if (!list.length) return;
      lastId.current = Math.max(lastId.current, ...list.map((e) => e.id));
      setEvents((cur) => mergeEvents(cur, list));
    };
    (async () => {
      if (!active) {
        if (hidden) return;
        apply(await api<RunEvent[]>(`/v1/runs/${runId}/timeline`, { signal: controller.signal }));
        return;
      }
      setStreaming(true);
      // Reconnects after a dropped connection, from the last event seen.
      for (let tries = 0; !stopped && tries < 20; tries++) {
        try {
          await streamEvents(
            `/v1/runs/${runId}/events?after=${lastId.current}`,
            (message) => {
              const data = JSON.parse(message.data);
              if (message.event === "run") {
                client.setQueryData(["run", runId], data as Run);
              } else {
                apply([data as RunEvent]);
              }
            },
            controller.signal,
          );
          break; // the server ends the stream once the run has finished
        } catch (error) {
          if (stopped || (error instanceof ApiError && error.status < 500)) break;
          await new Promise((r) => setTimeout(r, Math.min(1000 * 2 ** tries, 15_000)));
        }
      }
      if (!stopped) {
        setStreaming(false);
        client.invalidateQueries({ queryKey: ["run", runId] });
      }
    })().catch(() => setStreaming(false));
    return () => {
      stopped = true;
      controller.abort();
    };
  }, [runId, loaded, active, hidden, client]);

  return { events, streaming };
}

export function RunView() {
  const { id = "" } = useParams();
  const { t, dateTime, relative, lang } = useI18n();
  const uiDir = lang === "he" ? "rtl" : "ltr";
  const session = useSession();
  const client = useQueryClient();
  const run = useQuery({ queryKey: ["run", id], queryFn: () => api<Run>(`/v1/runs/${id}`) });
  const { events, streaming } = useRunStream(id, run.data);
  const swarmId = run.data?.swarm_id;
  const swarm = useQuery({
    queryKey: ["swarm-of-run", swarmId],
    queryFn: () => api<Swarm>(`/v1/swarms/${swarmId}`),
    enabled: Boolean(swarmId),
    retry: false,
  });
  const stop = useMutation({
    mutationFn: () => api<Run>(`/v1/runs/${id}/cancel`, { method: "POST" }),
    onSuccess: (data) => {
      client.setQueryData(["run", id], data);
      client.invalidateQueries({ queryKey: ["runs"] });
    },
  });

  if (run.isLoading) return <div className="wrap"><Loading /></div>;
  if (!run.data) return <div className="wrap"><ErrorNote error={run.error} onRetry={() => run.refetch()} /></div>;
  const r = run.data;
  const mineRun = r.started_by && r.started_by === session.me?.user_id;
  // Stopping your own run needs run on the swarm; anyone's needs edit.
  const level = levelOf(swarm.data, swarm.isError ? null : roleLevel(session.canEdit, session.isAdmin));
  const canStop = atLeast(level, mineRun ? "run" : "edit");
  return (
    <div className="wrap">
      <PageHead
        title={t("runTitle", { swarm: r.swarm_name ?? "" })}
        crumb={{ to: "/runs", label: t("runsTitle") }}
        sub={
          <>
            <StatusBadge status={r.status} /> <span title={dateTime(r.created_at)}>{relative(r.created_at)}</span>
            {r.trigger === "schedule" && (
              <>
                {" "}
                <Link className="badge mut" to={`/swarms/${r.swarm_id}`}>{t("scheduled")}</Link>
              </>
            )}
            {mineRun && <> · {t("startedBy")}: {t("you")}</>}
          </>
        }
      >
        {isActive(r.status) && canStop && (
          <button
            className="btn danger"
            disabled={stop.isPending}
            onClick={() => window.confirm(t("stopConfirm")) && stop.mutate()}
          >
            {t("stop")}
          </button>
        )}
      </PageHead>
      <ErrorNote error={stop.error} />
      {r.result && (
        <section className="panel result" aria-labelledby="run-result">
          <div className="row">
            <h2 className="grow" id="run-result">{t("result")}</h2>
            <CopyButton text={r.result} />
          </div>
          <RichText text={r.result} fallback={uiDir} />
        </section>
      )}
      <div className="cols">
        <section className="panel">
          <div className="row">
            <h2 className="grow">{t("steps")}</h2>
            {streaming && <span className="badge ok live">{t("live")}</span>}
          </div>
          {r.trace_visible === false ? (
            <div className="note">{t("traceHidden")}</div>
          ) : (
            events.length === 0 && <p className="empty">{t("noEvents")}</p>
          )}
          <ol className="list" aria-live="polite">
            {events.map((event) => {
              const body = eventBody(event);
              return (
                <li className="ev" key={event.id}>
                  <span className="n">{event.step ?? "·"}</span>
                  <div>
                    <strong>{eventTitle(event, t)}</strong>
                    {event.attempt > 1 && <small> · {t("attempt", { n: event.attempt })}</small>}
                    {body.text &&
                      (body.rich ? (
                        <div className="evbody">
                          <RichText text={body.text} fallback={uiDir} />
                        </div>
                      ) : (
                        <pre>{body.text}</pre>
                      ))}
                  </div>
                  <small title={dateTime(event.created_at)}>
                    {typeof event.data.duration_ms === "number" ? `${Math.round(event.data.duration_ms)} ms` : ""}
                  </small>
                </li>
              );
            })}
          </ol>
        </section>
        <aside className="stack">
          <section className="panel">
            <h2>{t("task")}</h2>
            <p className="prose" dir={textDir(r.task, uiDir)}>{r.task}</p>
          </section>
          {r.error && (
            <section className="panel">
              <h2>{t("errorLabel")}</h2>
              <pre className="out">{r.error}</pre>
            </section>
          )}
        </aside>
      </div>
    </div>
  );
}
