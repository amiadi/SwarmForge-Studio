import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { apiFull, api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { ModelKey, Run, Swarm } from "../lib/types";
import { spaceLabel } from "../shell/Layout";
import { ErrorNote, Loading, PageHead } from "./common";
import { NeedsYou } from "./NeedsYou";
import { RunRows } from "./Runs";

async function count(path: string): Promise<number> {
  const { headers, data } = await apiFull<unknown[]>(path);
  return Number(headers.get("X-Total-Count") ?? data.length);
}

export function Home() {
  const { t } = useI18n();
  const session = useSession();
  const stats = useQuery({
    queryKey: ["home-stats"],
    queryFn: async () => {
      const [running, pending, failed, swarms, keys] = await Promise.all([
        count("/v1/runs?status=running&limit=1"),
        count("/v1/runs?status=pending&limit=1"),
        count("/v1/runs?status=failed&limit=1"),
        count("/v1/swarms?limit=1"),
        api<ModelKey[]>("/v1/model-credentials").then((k) => k.length),
      ]);
      return { active: running + pending, failed, swarms, keys };
    },
    refetchInterval: 15_000,
  });
  const recent = useQuery({
    queryKey: ["runs", "recent"],
    queryFn: () => api<Run[]>("/v1/runs?limit=8"),
    refetchInterval: 10_000,
  });
  const swarms = useQuery({ queryKey: ["swarms"], queryFn: () => api<Swarm[]>("/v1/swarms") });
  const s = stats.data;
  const firstSteps = s && (s.keys === 0 || s.swarms === 0) && session.canEdit;
  return (
    <div className="wrap">
      <PageHead
        title={t("homeTitle", { name: session.displayName || "" })}
        sub={t("homeSub", { space: spaceLabel(session.current, t) })}
      >
        {session.canEdit && (
          <Link className="btn pri" to={swarms.data?.length ? "/runs/new" : "/swarms/new"}>
            {swarms.data?.length ? t("newRun") : t("newSwarm")}
          </Link>
        )}
      </PageHead>
      <NeedsYou />
      <ErrorNote error={stats.error} onRetry={() => stats.refetch()} />
      <div className="stats">
        <Link className="panel stat card" to="/runs?status=running">
          <b>{s ? s.active : "–"}</b>
          <span>{t("statActive")}</span>
        </Link>
        <Link className="panel stat card" to="/swarms">
          <b>{s ? s.swarms : "–"}</b>
          <span>{t("statSwarms")}</span>
        </Link>
        <Link className="panel stat card" to="/runs?status=failed">
          <b>{s ? s.failed : "–"}</b>
          <span>{t("statFailed")}</span>
        </Link>
        <Link className="panel stat card" to="/keys">
          <b>{s ? s.keys : "–"}</b>
          <span>{t("statKeys")}</span>
        </Link>
      </div>
      {firstSteps && (
        <section className="panel">
          <h2>{t("quickStart")}</h2>
          <ol className="list">
            <li className="item">
              <span className="n">1</span>
              <Link className="lk t" to="/keys">{t("qsKey")}</Link>
              {s.keys > 0 && <span className="badge ok">✓</span>}
            </li>
            <li className="item">
              <span className="n">2</span>
              <Link className="lk t" to="/swarms/new">{t("qsSwarm")}</Link>
              {s.swarms > 0 && <span className="badge ok">✓</span>}
            </li>
            <li className="item">
              <span className="n">3</span>
              <Link className="lk t" to="/runs/new">{t("qsRun")}</Link>
            </li>
          </ol>
        </section>
      )}
      <section className="panel">
        <div className="row">
          <h2 className="grow">{t("recentRuns")}</h2>
          <Link className="lk" to="/runs">
            {t("allRuns")}
          </Link>
        </div>
        {recent.isLoading ? (
          <Loading />
        ) : recent.data?.length ? (
          <RunRows runs={recent.data} />
        ) : (
          <p className="empty">{t("noRunsYet")}</p>
        )}
      </section>
    </div>
  );
}
