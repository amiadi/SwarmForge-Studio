import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { ModelKey, Run, Swarm } from "../lib/types";
import { ErrorNote, Loading, PageHead } from "./common";

export function RunNew() {
  const { t } = useI18n();
  const session = useSession();
  const navigate = useNavigate();
  const client = useQueryClient();
  const [params] = useSearchParams();
  const swarms = useQuery({ queryKey: ["swarms"], queryFn: () => api<Swarm[]>("/v1/swarms") });
  const keys = useQuery({ queryKey: ["keys"], queryFn: () => api<ModelKey[]>("/v1/model-credentials") });
  const [swarmId, setSwarmId] = useState(params.get("swarm") ?? "");
  const [task, setTask] = useState("");
  const [keyId, setKeyId] = useState("");
  const chosen = swarmId || swarms.data?.[0]?.id || "";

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
      {!session.canEdit && <div className="note">{t("readOnly")}</div>}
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
                {(swarms.data ?? []).map((s) => (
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
          <button className="btn pri" type="submit" disabled={!session.canEdit || !task.trim() || !chosen || start.isPending}>
            {t("startRun")}
          </button>
        </form>
      )}
    </div>
  );
}
