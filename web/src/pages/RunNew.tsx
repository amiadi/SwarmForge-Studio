import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { atLeast, levelOf, roleLevel } from "../lib/access";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { ModelKey, Readiness, Run, Swarm } from "../lib/types";
import { ErrorNote, Loading, PageHead } from "./common";
import { MissingList } from "./MissingList";

export function RunNew() {
  const { t } = useI18n();
  const session = useSession();
  const navigate = useNavigate();
  const client = useQueryClient();
  const [params] = useSearchParams();
  const swarms = useQuery({ queryKey: ["swarms"], queryFn: () => api<Swarm[]>("/v1/swarms") });
  // Only the swarms the caller may run.
  const fallback = roleLevel(session.canEdit, session.isAdmin);
  const runnable = (swarms.data ?? []).filter((s) => atLeast(levelOf(s, fallback), "run"));
  const keys = useQuery({ queryKey: ["keys"], queryFn: () => api<ModelKey[]>("/v1/model-credentials") });
  const [swarmId, setSwarmId] = useState(params.get("swarm") ?? "");
  const [task, setTask] = useState("");
  const [keyId, setKeyId] = useState("");
  // Every swarm the caller can see is listed; one they can't run says why.
  const all = swarms.data ?? [];
  const chosen = swarmId || runnable[0]?.id || all[0]?.id || "";
  const ready = useQuery({
    queryKey: ["readiness", chosen, keyId],
    queryFn: () =>
      api<Readiness>(
        `/v1/swarms/${chosen}/readiness${keyId ? `?credential_id=${encodeURIComponent(keyId)}` : ""}`,
      ),
    enabled: Boolean(chosen),
  });
  const blocked = ready.data ? !ready.data.ready : false;

  const start = useMutation({
    mutationFn: () =>
      api<Run>(`/v1/swarms/${chosen}/runs`, {
        body: { task, ...(keyId ? { credential: { kind: "stored", credential_id: keyId } } : {}) },
      }),
    onSuccess: (run) => {
      client.invalidateQueries({ queryKey: ["runs"] });
      navigate(`/runs/${run.id}`);
    },
  });

  if (swarms.isLoading) return <div className="wrap"><Loading /></div>;
  return (
    <div className="wrap">
      <PageHead title={t("newRun")} crumb={{ to: "/runs", label: t("runsTitle") }} />
      {swarms.data?.length !== 0 && runnable.length === 0 && <div className="note">{t("noRunnableSwarms")}</div>}
      {swarms.data?.length === 0 ? (
        <div className="panel">
          <p className="empty">{t("noSwarms")}</p>
          <Link className="btn pri" to="/swarms/new">{t("newSwarm")}</Link>
        </div>
      ) : (
        <form
          className="panel"
          onSubmit={(e) => {
            e.preventDefault();
            start.mutate();
          }}
        >
          <ErrorNote error={start.error} />
          <div className="f2">
            <div className="field">
              <label className="l" htmlFor="run-swarm">{t("swarm")}</label>
              <select id="run-swarm" className="in" value={chosen} onChange={(e) => setSwarmId(e.target.value)}>
                {all.map((s) => (
                  <option key={s.id} value={s.id}>{s.name}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label className="l" htmlFor="run-key">{t("keyToUse")}</label>
              <select id="run-key" className="in" value={keyId} onChange={(e) => setKeyId(e.target.value)}>
                <option value="">{t("defaultKey")}</option>
                {(keys.data ?? []).map((k) => (
                  <option key={k.id} value={k.id}>{k.name}</option>
                ))}
              </select>
            </div>
          </div>
          <div className="field">
            <label className="l" htmlFor="run-task">{t("task")}</label>
            <textarea
              id="run-task"
              className="in"
              dir="auto"
              required
              rows={6}
              placeholder={t("taskHint")}
              value={task}
              onChange={(e) => setTask(e.target.value)}
            />
          </div>
          {ready.data && !ready.data.ready && <MissingList missing={ready.data.missing} />}
          <button
            className="btn pri"
            type="submit"
            disabled={blocked || !task.trim() || !chosen || start.isPending}
            aria-describedby={blocked ? "run-missing" : undefined}
          >
            {t("startRun")}
          </button>
        </form>
      )}
    </div>
  );
}
