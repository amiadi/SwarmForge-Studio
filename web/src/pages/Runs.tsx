import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, apiFull } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { Run, RunStatus, Swarm } from "../lib/types";
import { ErrorNote, Loading, PageHead, StatusBadge } from "./common";

const PAGE = 50;
const STATUSES: RunStatus[] = ["running", "pending", "succeeded", "failed", "cancelled"];

export function RunRows({ runs }: { runs: Run[] }) {
  const { t, relative, dateTime } = useI18n();
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            <th>{t("task")}</th>
            <th className="hide-s">{t("swarm")}</th>
            <th>{t("status")}</th>
            <th className="hide-s">{t("started")}</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <tr key={run.id}>
              <td>
                <Link className="lk" to={`/runs/${run.id}`}>
                  {run.task.length > 90 ? `${run.task.slice(0, 90)}…` : run.task}
                </Link>
              </td>
              <td className="hide-s">{run.swarm_name ?? "—"}</td>
              <td>
                <span className="row">
                  <StatusBadge status={run.status} />
                  {run.trigger === "schedule" && <span className="badge mut">{t("scheduled")}</span>}
                </span>
              </td>
              <td className="hide-s" title={dateTime(run.created_at)}>
                {relative(run.created_at)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Runs() {
  const { t } = useI18n();
  const session = useSession();
  const [params, setParams] = useSearchParams();
  const status = params.get("status") ?? "";
  const swarmId = params.get("swarm") ?? "";
  const mine = params.get("mine") === "1";
  const q = params.get("q") ?? "";
  const [search, setSearch] = useState(q);
  useEffect(() => setSearch(q), [q]);

  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  };

  const swarms = useQuery({ queryKey: ["swarms"], queryFn: () => api<Swarm[]>("/v1/swarms") });
  const runs = useInfiniteQuery({
    queryKey: ["runs", { status, swarmId, mine, q }],
    initialPageParam: 0,
    queryFn: async ({ pageParam }) => {
      const query = new URLSearchParams({ limit: String(PAGE), offset: String(pageParam) });
      if (status) query.set("status", status);
      if (swarmId) query.set("swarm_id", swarmId);
      if (mine) query.set("mine", "true");
      if (q) query.set("q", q);
      const { data, headers } = await apiFull<Run[]>(`/v1/runs?${query}`);
      return { runs: data, total: Number(headers.get("X-Total-Count") ?? data.length), offset: pageParam };
    },
    getNextPageParam: (last) =>
      last.offset + last.runs.length < last.total ? last.offset + last.runs.length : undefined,
    refetchInterval: 10_000,
  });
  const all = runs.data?.pages.flatMap((p) => p.runs) ?? [];
  const total = runs.data?.pages[0]?.total ?? 0;

  return (
    <div className="wrap">
      <PageHead title={t("runsTitle")} sub={t("runsSub")}>
        {session.canEdit && (
          <Link className="btn pri" to="/runs/new">
            {t("newRun")}
          </Link>
        )}
      </PageHead>
      <div className="panel">
        <form
          className="row"
          role="search"
          onSubmit={(e) => {
            e.preventDefault();
            set("q", search.trim());
          }}
        >
          <input
            className="in grow"
            type="search"
            dir="auto"
            placeholder={t("searchRuns")}
            aria-label={t("searchRuns")}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <select className="in" aria-label={t("status")} value={status} onChange={(e) => set("status", e.target.value)}>
            <option value="">{t("all")}</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {t(`st_${s}` as Key)}
              </option>
            ))}
          </select>
          <select className="in" aria-label={t("swarm")} value={swarmId} onChange={(e) => set("swarm", e.target.value)}>
            <option value="">{t("navSwarms")}: {t("all")}</option>
            {(swarms.data ?? []).map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
          <label className="chip">
            <input type="checkbox" checked={mine} onChange={(e) => set("mine", e.target.checked ? "1" : "")} />
            {t("mine")}
          </label>
        </form>
      </div>
      <div className="panel">
        <ErrorNote error={runs.error} onRetry={() => runs.refetch()} />
        {runs.isLoading ? <Loading /> : all.length ? <RunRows runs={all} /> : <p className="empty">{t("noRuns")}</p>}
        {all.length > 0 && (
          <div className="row">
            <span className="muted grow">{t("shownOf", { shown: all.length, total })}</span>
            {runs.hasNextPage && (
              <button className="btn" disabled={runs.isFetchingNextPage} onClick={() => runs.fetchNextPage()}>
                {t("loadMore")}
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
