import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { atLeast, levelOf, roleLevel } from "../lib/access";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { Swarm, SwarmAccess, SwarmDirectoryEntry } from "../lib/types";
import { ErrorNote, Loading, PageHead } from "./common";
import { LevelName } from "./SwarmAccess";

/** For org admins: restricted swarms they don't reach, to join with a
 * reason (recorded in the audit log). */
function RestrictedSwarms() {
  const { t } = useI18n();
  const client = useQueryClient();
  const navigate = useNavigate();
  const directory = useQuery({
    queryKey: ["swarm-directory"],
    queryFn: () => api<SwarmDirectoryEntry[]>("/v1/access/swarms"),
    retry: false,
  });
  const join = useMutation({
    mutationFn: ({ id, reason }: { id: string; reason: string }) =>
      api<SwarmAccess>(`/v1/swarms/${id}/access/join`, { body: { reason } }),
    onSuccess: (_, { id }) => {
      client.invalidateQueries({ queryKey: ["swarms"] });
      client.invalidateQueries({ queryKey: ["swarm-directory"] });
      navigate(`/swarms/${id}`);
    },
  });
  const closed = (directory.data ?? []).filter((s) => s.visibility === "restricted" && !s.my_access);
  if (!closed.length) return null;
  return (
    <section className="panel" aria-labelledby="restricted-title">
      <h2 id="restricted-title">{t("restrictedSwarms")}</h2>
      <p className="muted">{t("restrictedSwarmsSub")}</p>
      <ErrorNote error={join.error} />
      <div className="list">
        {closed.map((s) => (
          <div className="item" key={s.swarm_id}>
            <div className="t">
              <strong>{s.name}</strong>
            </div>
            <button
              className="btn sm"
              disabled={join.isPending}
              onClick={() => {
                const reason = window.prompt(t("joinReason"))?.trim();
                if (reason) join.mutate({ id: s.swarm_id, reason });
              }}
            >
              {t("join")}
            </button>
          </div>
        ))}
      </div>
    </section>
  );
}

export function Swarms() {
  const { t, relative } = useI18n();
  const session = useSession();
  const swarms = useQuery({ queryKey: ["swarms"], queryFn: () => api<Swarm[]>("/v1/swarms?limit=500") });
  const fallback = roleLevel(session.canEdit, session.isAdmin);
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
              {swarm.visibility && !session.isPersonal && (
                <div className="chips">
                  <span className="badge mut">{t(`vis_${swarm.visibility}` as Key)}</span>
                  {swarm.my_access && (
                    <span className="badge part">
                      <LevelName level={swarm.my_access} />
                    </span>
                  )}
                </div>
              )}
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
                {atLeast(levelOf(swarm, fallback), "run") && (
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
      {session.isAdmin && !session.isPersonal && <RestrictedSwarms />}
    </div>
  );
}
