import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { Swarm } from "../lib/types";
import { ErrorNote, Loading, PageHead } from "./common";

export function Swarms() {
  const { t, relative } = useI18n();
  const session = useSession();
  const swarms = useQuery({ queryKey: ["swarms"], queryFn: () => api<Swarm[]>("/v1/swarms?limit=500") });
  return (
    <div className="wrap">
      <PageHead title={t("swarmsTitle")} sub={t("swarmsSub")}>
        {session.canEdit && (
          <Link className="btn pri" to="/swarms/new">
            {t("newSwarm")}
          </Link>
        )}
      </PageHead>
      <ErrorNote error={swarms.error} onRetry={() => swarms.refetch()} />
      {swarms.isLoading ? (
        <Loading />
      ) : swarms.data?.length ? (
        <div className="grid">
          {swarms.data.map((swarm) => (
            <article className="panel" key={swarm.id}>
              <h2>
                <Link className="lk" to={`/swarms/${swarm.id}`}>
                  {swarm.name}
                </Link>
              </h2>
              {swarm.description && <p className="muted">{swarm.description}</p>}
              <div className="chips">
                {swarm.agents.map((a) => (
                  <span className="chip" key={a.name}>
                    {a.name}
                  </span>
                ))}
              </div>
              <div className="row">
                <span className="muted grow">
                  {t("agentsCount", { n: swarm.agents.length })} · {t("version", { n: swarm.version })} ·{" "}
                  {relative(swarm.updated_at)}
                </span>
                {session.canEdit && (
                  <Link className="btn sm" to={`/runs/new?swarm=${swarm.id}`}>
                    {t("run")}
                  </Link>
                )}
              </div>
            </article>
          ))}
        </div>
      ) : (
        <div className="panel">
          <p className="empty">{t("noSwarms")}</p>
        </div>
      )}
    </div>
  );
}
