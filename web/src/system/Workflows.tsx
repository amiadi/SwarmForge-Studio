// /app/system/workflows: Temporal inside the system area. Whether workers
// are taking runs, how long finished workflows are kept, and every
// workflow with its run and space, which can be inspected, cancelled or
// terminated. Links go both ways: into the Temporal UI, and to the run's
// own page.
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { S, useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { useSession } from "../lib/session";
import { ErrorNote, Loading, PageHead } from "../pages/common";
import { HealthBadge } from "./common";
import type { AdminOverview, SystemOrgs, TemporalRead, WorkflowDetail, WorkflowPage, WorkflowRead } from "./types";

const STATUSES = ["running", "failed", "completed", "canceled", "terminated", "timed_out", "all"] as const;
const RETENTION = [1, 3, 7, 14, 30, 90, 365];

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

function Summary({ temporal, ui }: { temporal: TemporalRead; ui: string | null }) {
  const { t, relative } = useI18n();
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
  const workflowWorkers = temporal.workers.workflow ?? [];
  const activityWorkers = temporal.workers.activity ?? [];
  const none = !workflowWorkers.length || !activityWorkers.length;
  const options = RETENTION.includes(shown) ? RETENTION : [...RETENTION, shown].sort((a, b) => a - b);
  return (
    <section className="panel">
      <div className="row">
        <h2 className="grow">
          {t("wfNamespace")}: <span className="ltr">{temporal.namespace}</span>
        </h2>
        <HealthBadge status={temporal.healthy && !none ? "ok" : temporal.healthy ? "degraded" : "unavailable"} />
      </div>
      <div className="stats">
        <div className="panel stat">
          <b className="num">{temporal.running_workflows}</b>
          <span>{t("wfRunning")}</span>
        </div>
        <div className="panel stat">
          <b className="num">{temporal.failed_last_day}</b>
          <span>{t("wfFailedDay")}</span>
        </div>
      </div>
      <h3>{t("wfWorkers")}</h3>
      {none && (
        <div className="note bad" role="status">
          <span className="grow">{t("wfWorkersNone")}</span>
        </div>
      )}
      <div className="workers">
        <span>{t("wfWorkersFor", { kind: t("wfKindWorkflow"), n: workflowWorkers.length })}</span>
        <span>{t("wfWorkersFor", { kind: t("wfKindActivity"), n: activityWorkers.length })}</span>
      </div>
      <ul className="list">
        {[...workflowWorkers, ...activityWorkers]
          .filter((w, i, all) => all.findIndex((x) => x.identity === w.identity) === i)
          .map((w) => (
            <li key={w.identity} className="item">
              <span className="t ltr">{w.identity}</span>
              {w.last_seen && <small className="muted">{relative(w.last_seen)}</small>}
            </li>
          ))}
      </ul>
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
      {ui && (
        <a className="btn" href={ui} target="_blank" rel="noreferrer">
          {t("wfOpenTemporal")} ↗
        </a>
      )}
    </section>
  );
}

function Details({ wf, ui, namespace, onDone }: { wf: WorkflowRead; ui: string | null; namespace: string | undefined; onDone: () => void }) {
  const { t } = useI18n();
  const [reason, setReason] = useState("");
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
  return (
    <div className="orgmore wf">
      <dl className="facts">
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
      </dl>
      {w.history_length > 0 && <p className="muted">{t("wfHistory", { n: w.history_length })}</p>}
      {detail.isLoading && <Loading />}
      <ErrorNote error={detail.error} />
      {detail.data && detail.data.pending_activities.length > 0 && (
        <div>
          <h3>{t("wfPending")}</h3>
          <ul className="list">
            {detail.data.pending_activities.map((a, i) => (
              <li key={`${a.type}-${i}`} className="item">
                <span className="t">
                  <span className="ltr">{a.type}</span>
                  {a.last_failure && (
                    <small>
                      {t("wfLastFailure")}: <span className="ltr">{a.last_failure}</span>
                    </small>
                  )}
                </span>
                <span className="badge mut">{t("wfAttempt", { n: a.attempt })}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="row">
        {link && (
          <a className="btn sm" href={link} target="_blank" rel="noreferrer">
            {t("wfOpenTemporal")} ↗
          </a>
        )}
        {w.status === "running" && (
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

export function SystemWorkflows() {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const [params, setParams] = useSearchParams();
  const status = (params.get("status") as (typeof STATUSES)[number] | null) ?? (params.get("workflow") ? "all" : "running");
  const [open, setOpen] = useState<string | null>(params.get("workflow"));
  useEffect(() => setOpen(params.get("workflow")), [params]);
  const temporal = useQuery({ queryKey: ["admin-temporal"], queryFn: () => api<TemporalRead>("/v1/admin/temporal") });
  const overview = useQuery({ queryKey: ["admin-overview"], queryFn: () => api<AdminOverview>("/v1/admin/overview"), staleTime: 60_000 });
  const orgs = useQuery({ queryKey: ["admin-orgs"], queryFn: () => api<SystemOrgs>("/v1/admin/orgs"), staleTime: 60_000 });
  const orgNames = Object.fromEntries((orgs.data?.organizations ?? []).filter((o) => o.name).map((o) => [o.id, o.name as string]));
  const list = useInfiniteQuery({
    queryKey: ["admin-workflows", status],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => {
      const q = new URLSearchParams({ limit: "50" });
      if (status !== "all") q.set("status", status);
      if (pageParam) q.set("page_token", pageParam);
      return api<WorkflowPage>(`/v1/admin/workflows?${q}`);
    },
    getNextPageParam: (last) => last.next_page_token,
  });
  const ui = overview.data?.consoles.temporal_ui ?? null;
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  // A workflow opened from a run's page shows even when it's not in the list yet.
  const asked = params.get("workflow");
  const rows = asked && !items.some((w) => w.workflow_id === asked) ? [{ workflow_id: asked, run_id: "", type: "", status: "", task_queue: "", started_at: null, closed_at: null, history_length: 0, swarmforge_run_id: null, org_id: null }, ...items] : items;
  return (
    <div className="wrap system">
      <PageHead title={t("wfTitle")} sub={t("wfSub")} />
      <ErrorNote error={temporal.error} onRetry={() => temporal.refetch()} />
      {temporal.data && <Summary temporal={temporal.data} ui={ui} />}
      <section className="panel">
        <div className="row toolbar">
          <h2 className="grow">{t("wfColWorkflow")}</h2>
          <div className="seg" role="group" aria-label={t("wfFilter")}>
            {STATUSES.map((s) => (
              <button
                key={s}
                aria-pressed={status === s}
                onClick={() => {
                  setParams(s === "running" ? {} : { status: s });
                }}
              >
                {t(`wfs_${s}` as Key)}
              </button>
            ))}
          </div>
        </div>
        <ErrorNote error={list.error} onRetry={() => list.refetch()} />
        {list.isLoading ? (
          <Loading />
        ) : rows.length === 0 ? (
          <p className="empty">{t("wfNone")}</p>
        ) : (
          <div className="scroll">
            <table className="orgs">
              <thead>
                <tr>
                  <th>{t("wfColWorkflow")}</th>
                  <th>{t("colState")}</th>
                  <th>{t("wfColOrg")}</th>
                  <th>{t("wfColStarted")}</th>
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
                    </tr>
                    {open === wf.workflow_id && (
                      <tr className="more">
                        <td colSpan={4}>
                          <Details
                            wf={wf}
                            ui={ui}
                            namespace={temporal.data?.namespace}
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
    </div>
  );
}
