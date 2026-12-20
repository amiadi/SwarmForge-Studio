// /app/system/workflows: Temporal inside the system area, in three parts.
// Overview: the server, the namespace, the workers and what closed in the
// last day. Workflows: every workflow with its run and space, searchable,
// with what Temporal lets an operator do to one (cancel, terminate, start
// again from a step, pause or retry a step that keeps failing). Schedules:
// every Temporal schedule, with the swarm it belongs to.
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { S, useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { useSession } from "../lib/session";
import { ErrorNote, Loading } from "../pages/common";
import { Overlay } from "../pages/Overlay";
import { Icon } from "../shell/icons";
import { Chip, EmptyState, HealthBadge, Kpi, SysHead, Tabs } from "./common";
import type {
  AdminOverview,
  PendingActivity,
  ResetPoint,
  SystemOrgs,
  TemporalRead,
  TemporalSchedule,
  WorkflowDetail,
  WorkflowPage,
  WorkflowRead,
} from "./types";

const STATUSES = ["running", "failed", "completed", "canceled", "terminated", "timed_out", "all"] as const;
type Status = (typeof STATUSES)[number];
const RETENTION = [1, 3, 7, 14, 30, 90, 365];
const TYPES = ["SwarmWorkflow", "ScheduledRunWorkflow"];
type Tab = "overview" | "workflows" | "schedules";

export function temporalLink(base: string | null | undefined, namespace: string | undefined, wf: Pick<WorkflowRead, "workflow_id" | "run_id">): string | null {
  if (!base || !namespace) return null;
  return `${base.replace(/\/$/, "")}/namespaces/${encodeURIComponent(namespace)}/workflows/${encodeURIComponent(wf.workflow_id)}/${encodeURIComponent(wf.run_id)}/history`;
}

function statusLabel(status: string, t: (k: Key) => string): string {
  return `wfs_${status}` in S ? t(`wfs_${status}` as Key) : status;
}

function StatusBadge({ status }: { status: string }) {
  const { t } = useI18n();
  const cls = status === "running" ? "ok live" : status === "completed" ? "ok" : status === "failed" || status === "timed_out" ? "need" : "mut";
  return <span className={`badge ${cls}`}>{statusLabel(status, t)}</span>;
}

function isoAgo(ms: number): string {
  return new Date(Date.now() - ms).toISOString().replace(/\.\d+Z$/, "Z");
}

// --- overview ---------------------------------------------------------------------

function Workers({ temporal }: { temporal: TemporalRead }) {
  const { t, relative } = useI18n();
  const workflow = temporal.workers.workflow ?? [];
  const activity = temporal.workers.activity ?? [];
  const none = !workflow.length || !activity.length;
  const all = [...workflow.map((w) => ({ ...w, kind: "workflow" })), ...activity.map((w) => ({ ...w, kind: "activity" }))];
  return (
    <section className="panel" aria-labelledby="workers-title">
      <div className="ph">
        <h2 id="workers-title">{t("wfWorkers")}</h2>
        <span className="muted">
          {t("wfQueue")}: <span className="ltr">{temporal.task_queue}</span>
        </span>
      </div>
      {none && (
        <div className="note bad" role="status">
          <span className="grow">{t("wfWorkersNone")}</span>
        </div>
      )}
      <div className="workers">
        <span>{t("wfWorkersFor", { kind: t("wfKindWorkflow"), n: workflow.length })}</span>
        <span>{t("wfWorkersFor", { kind: t("wfKindActivity"), n: activity.length })}</span>
      </div>
      {all.length > 0 && (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>{t("wfWorker")}</th>
                <th>{t("wfWorkerTakes")}</th>
                <th>{t("wfWorkerSeen")}</th>
              </tr>
            </thead>
            <tbody>
              {all.map((w) => (
                <tr key={`${w.kind}-${w.identity}`}>
                  <td className="ltr">{w.identity}</td>
                  <td>{w.kind === "workflow" ? t("wfKindWorkflow") : t("wfKindActivity")}</td>
                  <td>{w.last_seen ? relative(w.last_seen) : "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function Namespace({ temporal }: { temporal: TemporalRead }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [days, setDays] = useState<number | null>(null);
  const shown = days ?? Math.round(temporal.retention_days ?? 0);
  const save = useMutation({
    mutationFn: (retention_days: number) => api<TemporalRead>("/v1/admin/temporal", { method: "PATCH", body: { retention_days } }),
    onSuccess: (data) => {
      client.setQueryData(["admin-temporal"], data);
      setDays(null);
    },
  });
  const options = RETENTION.includes(shown) ? RETENTION : [...RETENTION, shown].sort((a, b) => a - b);
  return (
    <section className="panel" aria-labelledby="ns-title">
      <div className="ph">
        <h2 id="ns-title">
          {t("wfNamespace")}: <span className="ltr">{temporal.namespace}</span>
        </h2>
        <span className="badge mut">{temporal.namespace_state}</span>
      </div>
      {(temporal.namespace_description || temporal.namespace_owner) && (
        <dl className="facts grid2">
          {temporal.namespace_description && (
            <>
              <dt>{t("wfNsAbout")}</dt>
              <dd>{temporal.namespace_description}</dd>
            </>
          )}
          {temporal.namespace_owner && (
            <>
              <dt>{t("wfNsOwner")}</dt>
              <dd className="ltr">{temporal.namespace_owner}</dd>
            </>
          )}
        </dl>
      )}
      <form
        className="field"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate(shown);
        }}
      >
        <h3>
          <label htmlFor="retention">{t("wfRetention")}</label>
        </h3>
        <p className="hint">{t("wfRetentionHint")}</p>
        <div className="row">
          <select id="retention" className="in" style={{ width: "auto" }} value={shown} onChange={(e) => setDays(Number(e.target.value))}>
            {options.map((n) => (
              <option key={n} value={n}>
                {t("wfRetentionDays", { n })}
              </option>
            ))}
          </select>
          <button className="btn" disabled={days === null || save.isPending}>
            {t("wfSave")}
          </button>
          {save.isSuccess && <span className="muted">{t("wfSaved")}</span>}
        </div>
        <ErrorNote error={save.error} />
      </form>
    </section>
  );
}

function OverviewTab({ temporal, onShow }: { temporal: TemporalRead; onShow: (status: Status) => void }) {
  const { t } = useI18n();
  const closed = temporal.closed_last_day ?? {};
  const workers = new Set([...(temporal.workers.workflow ?? []), ...(temporal.workers.activity ?? [])].map((w) => w.identity)).size;
  const stopped = (closed.canceled ?? 0) + (closed.terminated ?? 0) + (closed.timed_out ?? 0);
  return (
    <>
      <div className="kpis">
        <button className="kpi card" type="button" onClick={() => onShow("running")}>
          <KpiBody icon="play" tone="info" value={temporal.running_workflows} label={t("wfRunning")} />
        </button>
        <button className="kpi card" type="button" onClick={() => onShow("completed")}>
          <KpiBody icon="check" tone="ok" value={closed.completed ?? "–"} label={t("wfDoneDay")} />
        </button>
        <button className="kpi card" type="button" onClick={() => onShow("failed")}>
          <KpiBody icon="alert" tone={temporal.failed_last_day ? "bad" : "plain"} value={temporal.failed_last_day} label={t("wfFailedDay")} />
        </button>
        <button className="kpi card" type="button" onClick={() => onShow("terminated")}>
          <KpiBody icon="stop" tone={stopped ? "warn" : "plain"} value={stopped} label={t("wfStoppedDay")} />
        </button>
        <Kpi icon="cpu" tone={workers ? "ok" : "bad"} value={workers} label={t("wfWorkerCount")} />
      </div>
      <div className="cols even">
        <Workers temporal={temporal} />
        <Namespace temporal={temporal} />
      </div>
    </>
  );
}

function KpiBody({ icon, tone, value, label }: { icon: Parameters<typeof Icon>[0]["name"]; tone: string; value: number | string; label: string }) {
  return (
    <>
      <span className={`kpi-ic ${tone}`} aria-hidden="true">
        <Icon name={icon} />
      </span>
      <b className="num kpi-v">{value}</b>
      <span className="kpi-l">{label}</span>
    </>
  );
}

// --- one workflow -----------------------------------------------------------------

function Step({ workflowId, step, running }: { workflowId: string; step: PendingActivity; running: boolean }) {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const act = useMutation({
    mutationFn: (action: "pause" | "unpause" | "reset") =>
      api(`/v1/admin/workflows/${encodeURIComponent(workflowId)}/activities/${encodeURIComponent(step.activity_id ?? "")}`, { body: { action } }),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["admin-workflow", workflowId] }),
  });
  const can = running && Boolean(step.activity_id);
  return (
    <li className={`step${step.paused ? " paused" : ""}`}>
      <div className="row">
        <strong className="ltr grow">{step.type}</strong>
        {step.paused && <span className="badge part">{t("wfStepPaused")}</span>}
        <span className="badge mut">
          {step.maximum_attempts ? t("wfAttemptOf", { n: step.attempt, max: step.maximum_attempts }) : t("wfAttempt", { n: step.attempt })}
        </span>
      </div>
      <div className="row muted small">
        {step.last_started_at && <span>{t("wfStepStarted", { when: relative(step.last_started_at) })}</span>}
        {step.next_attempt_at && <span>{t("wfStepNext", { when: relative(step.next_attempt_at) })}</span>}
        {step.last_worker && <span className="ltr">{step.last_worker}</span>}
      </div>
      {step.last_failure && (
        <div className="fail">
          {t("wfLastFailure")}: <span className="ltr">{step.last_failure}</span>
        </div>
      )}
      {can && (
        <div className="row">
          {step.paused ? (
            <button className="btn sm" disabled={act.isPending} onClick={() => act.mutate("unpause")}>
              <Icon name="play" />
              {t("wfStepResume")}
            </button>
          ) : (
            <button className="btn sm" disabled={act.isPending} onClick={() => act.mutate("pause")}>
              <Icon name="pause" />
              {t("wfStepPause")}
            </button>
          )}
          <button className="btn sm" disabled={act.isPending} onClick={() => act.mutate("reset")}>
            <Icon name="rewind" />
            {t("wfStepRetry")}
          </button>
          <span className="muted small">{t("wfStepHint")}</span>
        </div>
      )}
      <ErrorNote error={act.error} />
      {act.isSuccess && <p className="muted small">{t("wfStepDone")}</p>}
    </li>
  );
}

function ResetDialog({ workflowId, onClose, onDone }: { workflowId: string; onClose: () => void; onDone: () => void }) {
  const { t, relative } = useI18n();
  const [picked, setPicked] = useState<number | null>(null);
  const [reason, setReason] = useState("");
  const points = useQuery({
    queryKey: ["admin-reset-points", workflowId],
    queryFn: () => api<ResetPoint[]>(`/v1/admin/workflows/${encodeURIComponent(workflowId)}/reset-points`),
  });
  const reset = useMutation({
    mutationFn: () => api<{ new_run_id: string }>(`/v1/admin/workflows/${encodeURIComponent(workflowId)}/reset`, { body: { event_id: picked, reason } }),
    onSuccess: onDone,
  });
  return (
    <Overlay title={t("wfResetTitle")} sub={t("wfResetSub")} onClose={onClose}>
      <div className="note" role="note">
        <span className="grow">{t("wfResetWarn")}</span>
      </div>
      {points.isLoading && <Loading />}
      <ErrorNote error={points.error} />
      {points.data && points.data.length === 0 && <p className="muted">{t("wfResetNone")}</p>}
      {points.data && points.data.length > 0 && (
        <fieldset className="points">
          <legend className="muted small">{t("wfResetPick")}</legend>
          {points.data.map((p) => (
            <label key={p.event_id} className="point">
              <input type="radio" name="point" checked={picked === p.event_id} onChange={() => setPicked(p.event_id)} />
              <span className="grow">
                <strong>{t("wfResetPoint", { n: p.number })}</strong>
                {p.time && <span className="muted"> · {relative(p.time)}</span>}
                <span className="stepnames">
                  {p.steps.length ? (
                    p.steps.map((s, i) => (
                      <code key={`${s}-${i}`} className="ltr">
                        {s}
                      </code>
                    ))
                  ) : (
                    <span className="muted small">{t("wfResetNoSteps")}</span>
                  )}
                </span>
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <div className="field">
        <label htmlFor="reset-reason">{t("wfTerminateReason")}</label>
        <input id="reset-reason" className="in" value={reason} onChange={(e) => setReason(e.target.value)} />
      </div>
      <ErrorNote error={reset.error} />
      {reset.isSuccess ? (
        <div className="note good" role="status">
          <span className="grow">{t("wfResetDone", { id: reset.data.new_run_id })}</span>
        </div>
      ) : (
        <div className="row">
          <button className="btn pri" disabled={picked === null || !reason.trim() || reset.isPending} onClick={() => reset.mutate()}>
            <Icon name="rewind" />
            {t("wfResetGo")}
          </button>
          <button className="btn" onClick={onClose}>
            {t("cancel")}
          </button>
        </div>
      )}
    </Overlay>
  );
}

function Details({ wf, ui, namespace, onDone }: { wf: WorkflowRead; ui: string | null; namespace: string | undefined; onDone: () => void }) {
  const { t, relative } = useI18n();
  const [reason, setReason] = useState("");
  const [resetting, setResetting] = useState(false);
  const detail = useQuery({
    queryKey: ["admin-workflow", wf.workflow_id],
    queryFn: () => api<WorkflowDetail>(`/v1/admin/workflows/${encodeURIComponent(wf.workflow_id)}`),
  });
  const stop = useMutation({
    mutationFn: (how: "cancel" | "terminate") =>
      api(`/v1/admin/workflows/${encodeURIComponent(wf.workflow_id)}/${how}`, how === "terminate" ? { body: { reason } } : { method: "POST" }),
    onSuccess: onDone,
  });
  // The detail is fresher, and is all there is for a workflow opened by its id.
  const w: WorkflowRead = detail.data ?? wf;
  const link = w.run_id ? temporalLink(ui, namespace, w) : null;
  const running = w.status === "running";
  const steps = detail.data?.pending_activities ?? [];
  return (
    <div className="wfopen wf">
      <dl className="facts grid2">
        <dt>{t("wfColWorkflow")}</dt>
        <dd className="ltr">{w.workflow_id}</dd>
        {w.type && (
          <>
            <dt>{t("wfColType")}</dt>
            <dd className="ltr">{w.type}</dd>
          </>
        )}
        {w.status && (
          <>
            <dt>{t("colState")}</dt>
            <dd>
              <StatusBadge status={w.status} />
            </dd>
          </>
        )}
        {w.started_at && (
          <>
            <dt>{t("wfColStarted")}</dt>
            <dd>{relative(w.started_at)}</dd>
          </>
        )}
        {w.closed_at && (
          <>
            <dt>{t("wfClosed")}</dt>
            <dd>{relative(w.closed_at)}</dd>
          </>
        )}
        {w.history_length > 0 && (
          <>
            <dt>{t("wfEvents")}</dt>
            <dd className="num">{w.history_length}</dd>
          </>
        )}
      </dl>
      {detail.isLoading && <Loading />}
      <ErrorNote error={detail.error} />
      {steps.length > 0 && (
        <div>
          <h3>{t("wfPending")}</h3>
          <ul className="list" style={{ display: "grid", gap: 8 }}>
            {steps.map((a, i) => (
              <Step key={`${a.activity_id ?? a.type}-${i}`} workflowId={w.workflow_id} step={a} running={running} />
            ))}
          </ul>
        </div>
      )}
      <div className="row">
        {link && (
          <a className="btn sm" href={link} target="_blank" rel="noreferrer">
            <Icon name="external" />
            {t("wfOpenTemporal")}
          </a>
        )}
        {w.run_id && (
          <button className="btn sm" onClick={() => setResetting(true)}>
            <Icon name="rewind" />
            {t("wfResetOpen")}
          </button>
        )}
        {running && (
          <>
            <button className="btn sm" disabled={stop.isPending} onClick={() => window.confirm(t("wfCancelConfirm")) && stop.mutate("cancel")}>
              {t("wfCancel")}
            </button>
            <input className="in" style={{ width: "auto" }} value={reason} placeholder={t("wfTerminateReason")} aria-label={t("wfTerminateReason")} onChange={(e) => setReason(e.target.value)} />
            <button
              className="btn sm danger"
              disabled={!reason.trim() || stop.isPending}
              onClick={() => window.confirm(t("wfTerminateConfirm")) && stop.mutate("terminate")}
            >
              {t("wfTerminate")}
            </button>
          </>
        )}
      </div>
      <ErrorNote error={stop.error} />
      {stop.isSuccess && <p className="muted">{t("wfStopped")}</p>}
      {resetting && (
        <ResetDialog
          workflowId={w.workflow_id}
          onClose={() => setResetting(false)}
          onDone={() => {
            onDone();
            void detail.refetch();
          }}
        />
      )}
    </div>
  );
}

/** The run's own page, when this person can open it (a space they're in). */
function RunLink({ wf, orgNames }: { wf: WorkflowRead; orgNames: Record<string, string> }) {
  const { t } = useI18n();
  const session = useSession();
  const navigate = useNavigate();
  if (!wf.org_id) return <span className="muted">–</span>;
  const own = session.me && wf.org_id === `personal:${session.me.user_id}`;
  const space = own ? session.spaces.find((s) => s.personal) : session.spaces.find((s) => s.id === wf.org_id);
  const label = wf.org_id.startsWith("personal:") ? t("personalOf") : orgNames[wf.org_id] || wf.org_id;
  if (!space || !wf.swarmforge_run_id) return <span>{label}</span>;
  return (
    <button
      className="linkish"
      onClick={() => {
        if (space.id !== session.current?.id) session.setSpace(space.id);
        navigate(`/runs/${wf.swarmforge_run_id}`);
      }}
    >
      {label} · {t("wfRun")}
    </button>
  );
}

// --- the workflow list ------------------------------------------------------------

function WorkflowsTab({ status, setStatus, ui, namespace, orgNames }: { status: Status; setStatus: (s: Status) => void; ui: string | null; namespace?: string; orgNames: Record<string, string> }) {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const [params] = useSearchParams();
  const [type, setType] = useState("");
  const [idPrefix, setIdPrefix] = useState("");
  const [queryDraft, setQueryDraft] = useState("");
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<string | null>(params.get("workflow"));
  useEffect(() => setOpen(params.get("workflow")), [params]);
  const list = useInfiniteQuery({
    queryKey: ["admin-workflows", status, type, idPrefix, query],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const q = new URLSearchParams({ limit: "50" });
      if (status !== "all") q.set("status", status);
      if (type) q.set("type", type);
      if (idPrefix.trim()) q.set("id_prefix", idPrefix.trim());
      if (query.trim()) q.set("query", query.trim());
      if (pageParam) q.set("page_token", pageParam);
      return api<WorkflowPage>(`/v1/admin/workflows?${q}`);
    },
    getNextPageParam: (last) => last.next_page_token,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  // A workflow opened from a run's page shows even when it's not in the list yet.
  const asked = params.get("workflow");
  const rows = asked && !items.some((w) => w.workflow_id === asked) ? [{ workflow_id: asked, run_id: "", type: "", status: "", task_queue: "", started_at: null, closed_at: null, history_length: 0, swarmforge_run_id: null, org_id: null }, ...items] : items;
  const presets: { label: Key; apply: () => void }[] = [
    {
      label: "wfPresetFailedDay",
      apply: () => {
        setStatus("failed");
        setQuery(`CloseTime > '${isoAgo(86_400_000)}'`);
        setQueryDraft(`CloseTime > '${isoAgo(86_400_000)}'`);
      },
    },
    {
      label: "wfPresetLong",
      apply: () => {
        setStatus("running");
        setQuery(`StartTime < '${isoAgo(3_600_000)}'`);
        setQueryDraft(`StartTime < '${isoAgo(3_600_000)}'`);
      },
    },
    {
      label: "wfPresetScheduled",
      apply: () => {
        setType("ScheduledRunWorkflow");
      },
    },
    {
      label: "wfPresetClear",
      apply: () => {
        setType("");
        setIdPrefix("");
        setQuery("");
        setQueryDraft("");
        setStatus("running");
      },
    },
  ];
  return (
    <section className="panel">
      <div className="filters">
        <div className="seg" role="group" aria-label={t("wfFilter")}>
          {STATUSES.map((s) => (
            <button key={s} aria-pressed={status === s} onClick={() => setStatus(s)}>
              {t(`wfs_${s}` as Key)}
            </button>
          ))}
        </div>
        <select className="in" value={type} aria-label={t("wfColType")} onChange={(e) => setType(e.target.value)}>
          <option value="">{t("wfAnyType")}</option>
          {TYPES.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>
        <input className="in ltr" dir="ltr" value={idPrefix} placeholder={t("wfIdSearch")} aria-label={t("wfIdSearch")} onChange={(e) => setIdPrefix(e.target.value)} />
      </div>
      <form
        className="filters"
        onSubmit={(e) => {
          e.preventDefault();
          setQuery(queryDraft);
        }}
      >
        <input className="in ltr" dir="ltr" value={queryDraft} placeholder="StartTime > '2026-12-01T00:00:00Z'" aria-label={t("wfQuery")} onChange={(e) => setQueryDraft(e.target.value)} />
        <button className="btn">
          <Icon name="search" />
          {t("wfQueryRun")}
        </button>
      </form>
      <div className="presets" aria-label={t("wfPresets")}>
        {presets.map((p) => (
          <button key={p.label} type="button" onClick={p.apply}>
            {t(p.label)}
          </button>
        ))}
      </div>
      <ErrorNote error={list.error} onRetry={() => list.refetch()} />
      {list.isLoading ? (
        <Loading />
      ) : rows.length === 0 ? (
        <EmptyState icon="flow" title={t("wfNone")} hint={t("wfNoneHint")} />
      ) : (
        <div className="scroll">
          <table className="orgs">
            <thead>
              <tr>
                <th>{t("wfColWorkflow")}</th>
                <th>{t("colState")}</th>
                <th>{t("wfColOrg")}</th>
                <th>{t("wfColStarted")}</th>
                <th className="num">{t("wfEvents")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((wf) => (
                <Fragment key={wf.workflow_id}>
                  <tr className={open === wf.workflow_id ? "open" : undefined}>
                    <td>
                      <button className="linkish ltr" aria-expanded={open === wf.workflow_id} onClick={() => setOpen(open === wf.workflow_id ? null : wf.workflow_id)}>
                        {wf.workflow_id}
                      </button>
                      {wf.type && <small className="muted ltr">{wf.type}</small>}
                    </td>
                    <td>{wf.status && <StatusBadge status={wf.status} />}</td>
                    <td>
                      <RunLink wf={wf} orgNames={orgNames} />
                    </td>
                    <td>{wf.started_at ? relative(wf.started_at) : ""}</td>
                    <td className="num">{wf.history_length || ""}</td>
                  </tr>
                  {open === wf.workflow_id && (
                    <tr className="more">
                      <td colSpan={5}>
                        <Details
                          wf={wf}
                          ui={ui}
                          namespace={namespace}
                          onDone={() => {
                            void client.invalidateQueries({ queryKey: ["admin-workflows"] });
                            void client.invalidateQueries({ queryKey: ["admin-temporal"] });
                          }}
                        />
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {list.hasNextPage && (
        <button className="btn" disabled={list.isFetchingNextPage} onClick={() => list.fetchNextPage()}>
          {t("wfMore")}
        </button>
      )}
    </section>
  );
}

// --- schedules --------------------------------------------------------------------

function SchedulesTab({ orgNames }: { orgNames: Record<string, string> }) {
  const { t, relative } = useI18n();
  const schedules = useQuery({ queryKey: ["admin-schedules"], queryFn: () => api<TemporalSchedule[]>("/v1/admin/temporal/schedules") });
  const trigger = useMutation({
    mutationFn: (id: string) => api(`/v1/admin/temporal/schedules/${encodeURIComponent(id)}/trigger`, { method: "POST" }),
  });
  const items = schedules.data ?? [];
  return (
    <section className="panel">
      <div className="ph">
        <h2>{t("wfSchedules")}</h2>
        <span className="muted">{t("wfSchedulesHint")}</span>
      </div>
      <ErrorNote error={schedules.error} onRetry={() => schedules.refetch()} />
      <ErrorNote error={trigger.error} />
      {trigger.isSuccess && (
        <div className="note good" role="status">
          <span className="grow">{t("wfTriggered")}</span>
        </div>
      )}
      {schedules.isLoading ? (
        <Loading />
      ) : items.length === 0 ? (
        <EmptyState icon="clock" title={t("wfNoSchedules")} hint={t("wfNoSchedulesHint")} />
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>{t("wfSchedule")}</th>
                <th>{t("wfColOrg")}</th>
                <th>{t("wfNextRun")}</th>
                <th>{t("wfLastRun")}</th>
                <th>{t("colState")}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {items.map((s) => (
                <tr key={s.schedule_id}>
                  <td>
                    {s.swarm_name ? (
                      <>
                        <strong>{s.swarm_name}</strong>
                        {s.name && <small className="muted"> · {s.name}</small>}
                      </>
                    ) : (
                      <span className="ltr">{s.schedule_id}</span>
                    )}
                    {s.workflow_type && <small className="muted ltr block">{s.workflow_type}</small>}
                  </td>
                  <td>{s.org_id ? (s.org_id.startsWith("personal:") ? t("personalOf") : orgNames[s.org_id] || <span className="ltr">{s.org_id}</span>) : "–"}</td>
                  <td>{s.next_runs[0] ? relative(s.next_runs[0]) : "–"}</td>
                  <td>{s.last_run_at ? relative(s.last_run_at) : "–"}</td>
                  <td>{s.paused ? <span className="badge part">{t("wfSchedPaused")}</span> : <span className="badge ok">{t("wfSchedOn")}</span>}</td>
                  <td>
                    <button className="btn sm" disabled={trigger.isPending} onClick={() => window.confirm(t("wfTriggerConfirm")) && trigger.mutate(s.schedule_id)}>
                      <Icon name="play" />
                      {t("wfTrigger")}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// --- the page ---------------------------------------------------------------------

export function SystemWorkflows() {
  const { t } = useI18n();
  const [params, setParams] = useSearchParams();
  const tab: Tab = params.get("workflow") || params.get("status") ? "workflows" : ((params.get("tab") as Tab | null) ?? "overview");
  const status = (params.get("status") as Status | null) ?? (params.get("workflow") ? "all" : "running");
  const temporal = useQuery({ queryKey: ["admin-temporal"], queryFn: () => api<TemporalRead>("/v1/admin/temporal"), refetchInterval: 30_000 });
  const overview = useQuery({ queryKey: ["admin-overview"], queryFn: () => api<AdminOverview>("/v1/admin/overview"), staleTime: 60_000 });
  const orgs = useQuery({ queryKey: ["admin-orgs"], queryFn: () => api<SystemOrgs>("/v1/admin/orgs"), staleTime: 60_000 });
  const orgNames = Object.fromEntries((orgs.data?.organizations ?? []).filter((o) => o.name).map((o) => [o.id, o.name as string]));
  const ui = overview.data?.consoles.temporal_ui ?? null;
  const tp = temporal.data;
  const workersMissing = tp ? !(tp.workers.workflow ?? []).length || !(tp.workers.activity ?? []).length : false;
  const setTab = (next: Tab) => setParams(next === "overview" ? {} : { tab: next });
  const setStatus = (s: Status) => setParams(s === "running" ? { tab: "workflows" } : { status: s });
  return (
    <div className="wrap system">
      <SysHead
        icon="flow"
        title={t("wfTitle")}
        sub={t("wfSub")}
        meta={
          tp && (
            <>
              <HealthBadge status={tp.healthy && !workersMissing ? "ok" : tp.healthy ? "degraded" : "unavailable"} />
              {tp.server_version && <Chip label={t("wfServer")} value={tp.server_version} mono />}
              <Chip label={t("wfNamespace")} value={tp.namespace} mono />
              {tp.retention_days !== null && <Chip label={t("wfKeeps")} value={t("wfRetentionDays", { n: Math.round(tp.retention_days) })} />}
            </>
          )
        }
      >
        {ui && (
          <a className="btn" href={ui} target="_blank" rel="noreferrer">
            <Icon name="external" />
            {t("wfOpenTemporal")}
          </a>
        )}
      </SysHead>
      <ErrorNote error={temporal.error} onRetry={() => temporal.refetch()} />
      {tp && workersMissing && tab !== "overview" && (
        <div className="note bad" role="status">
          <span className="grow">{t("wfWorkersNone")}</span>
          <Link className="btn sm" to="/system/workflows">
            {t("wfWorkers")}
          </Link>
        </div>
      )}
      <Tabs<Tab>
        label={t("wfTitle")}
        value={tab}
        onChange={setTab}
        tabs={[
          { id: "overview", label: t("wfTabOverview") },
          { id: "workflows", label: t("wfTabWorkflows"), count: tp?.running_workflows },
          { id: "schedules", label: t("wfTabSchedules") },
        ]}
      />
      {tab === "overview" && (temporal.isLoading ? <Loading /> : tp ? <OverviewTab temporal={tp} onShow={setStatus} /> : null)}
      {tab === "workflows" && <WorkflowsTab status={status} setStatus={setStatus} ui={ui} namespace={tp?.namespace} orgNames={orgNames} />}
      {tab === "schedules" && <SchedulesTab orgNames={orgNames} />}
    </div>
  );
}
