// Creating or editing a swarm: its agents in order, each with a model,
// instructions and tools. Saving an existing one sends the version it
// was loaded at (If-Match), so two people can't overwrite each other.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { atLeast, levelOf, roleLevel } from "../lib/access";
import { api, ApiError, apiFull } from "../lib/api";
import { loadConfig } from "../lib/auth";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { Agent, Swarm, Tool } from "../lib/types";
import { ErrorNote, Loading, PageHead } from "./common";
import { ModelField, useLocalServers } from "./ModelField";
import { SwarmSchedules } from "./Schedules";
import { NewSwarmAccess, SwarmAccessPanel } from "./SwarmAccess";
import type { NewAccess } from "./SwarmAccess";

const DEFAULT_TURN_SECONDS = 300;

const blankAgent = (n: number): Agent => ({
  name: `agent-${n}`,
  model: "",
  system_prompt: "",
  tool_names: [],
  max_tool_rounds: 5,
});

interface Draft {
  name: string;
  description: string;
  max_steps: number;
  turn_timeout_seconds: number;
  agents: Agent[];
}

function ToolPicker({
  tools,
  value,
  onChange,
  disabled,
}: {
  tools: Tool[];
  value: string[];
  onChange: (names: string[]) => void;
  disabled: boolean;
}) {
  const { t } = useI18n();
  if (!tools.length) return <p className="muted">{t("noTools")}</p>;
  const known = new Set(tools.map((tool) => tool.name));
  const unknown = value.filter((name) => !known.has(name));
  return (
    <div className="chips toolpick">
      {tools.map((tool) => {
        const on = value.includes(tool.name);
        const title = [tool.description, tool.refusal ? `${t("toolBlocked")}: ${tool.refusal}` : "", tool.stale ? t("toolStale") : ""]
          .filter(Boolean)
          .join("\n");
        return (
          <label key={tool.name} className={`chip${tool.allowed ? "" : " no"}`} title={title}>
            <input
              type="checkbox"
              checked={on}
              disabled={disabled || (!tool.allowed && !on)}
              onChange={(e) =>
                onChange(e.target.checked ? [...value, tool.name] : value.filter((n) => n !== tool.name))
              }
            />
            <span className="ltr">{tool.name}</span>
          </label>
        );
      })}
      {unknown.map((name) => (
        <label key={name} className="chip no">
          <input type="checkbox" checked disabled={disabled} onChange={() => onChange(value.filter((n) => n !== name))} />
          <span className="ltr">{name}</span>
        </label>
      ))}
    </div>
  );
}

export function SwarmEdit() {
  const { id } = useParams();
  const isNew = !id || id === "new";
  const { t } = useI18n();
  const session = useSession();
  const navigate = useNavigate();
  const client = useQueryClient();
  const loaded = useQuery({
    queryKey: ["swarm", id],
    enabled: !isNew,
    queryFn: async () => {
      const { data, headers } = await apiFull<Swarm>(`/v1/swarms/${id}`);
      return { swarm: data, etag: headers.get("ETag") ?? "" };
    },
  });
  // The caller's level on this swarm decides what they may do with it.
  const level = isNew ? null : levelOf(loaded.data?.swarm, roleLevel(session.canEdit, session.isAdmin));
  const readOnly = isNew ? !session.canEdit : !atLeast(level, "edit");
  const tools = useQuery({ queryKey: ["tools"], queryFn: () => api<Tool[]>("/v1/tools") });
  const servers = useLocalServers(!readOnly);
  const config = useQuery({ queryKey: ["config"], queryFn: () => loadConfig() });
  const maxTurnMinutes = config.data?.max_turn_timeout_seconds ? config.data.max_turn_timeout_seconds / 60 : undefined;
  const [draft, setDraft] = useState<Draft>({ name: "", description: "", max_steps: 50, turn_timeout_seconds: DEFAULT_TURN_SECONDS, agents: [blankAgent(1)] });
  const [conflict, setConflict] = useState(false);
  const [access, setAccess] = useState<NewAccess>({ visibility: "private", org_level: "view", owner_team_id: "" });

  useEffect(() => {
    const s = loaded.data?.swarm;
    if (s) {
      setDraft({
        name: s.name,
        description: s.description ?? "",
        max_steps: s.max_steps,
        turn_timeout_seconds: s.turn_timeout_seconds ?? DEFAULT_TURN_SECONDS,
        agents: s.agents,
      });
    }
  }, [loaded.data]);

  const save = useMutation({
    mutationFn: async () => {
      const body = {
        name: draft.name.trim(),
        description: draft.description.trim() || null,
        max_steps: draft.max_steps,
        turn_timeout_seconds: draft.turn_timeout_seconds,
        agents: draft.agents.map((a) => ({ ...a, name: a.name.trim(), model: a.model.trim() })),
      };
      if (isNew) {
        const shared = session.isPersonal
          ? {}
          : {
              visibility: access.visibility,
              org_level: access.org_level,
              ...(access.owner_team_id ? { owner_team_id: access.owner_team_id } : {}),
            };
        return api<Swarm>("/v1/swarms", { body: { ...body, ...shared } });
      }
      return api<Swarm>(`/v1/swarms/${id}`, {
        method: "PUT",
        body,
        headers: loaded.data?.etag ? { "If-Match": loaded.data.etag } : undefined,
      });
    },
    onSuccess: (swarm) => {
      setConflict(false);
      client.invalidateQueries({ queryKey: ["swarms"] });
      client.invalidateQueries({ queryKey: ["swarm", swarm.id] });
      if (isNew) navigate(`/swarms/${swarm.id}`, { replace: true });
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 412) {
        setConflict(true);
        loaded.refetch();
      }
    },
  });
  const remove = useMutation({
    mutationFn: () => api<void>(`/v1/swarms/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["swarms"] });
      navigate("/swarms");
    },
  });

  const setAgent = (i: number, patch: Partial<Agent>) =>
    setDraft((d) => ({ ...d, agents: d.agents.map((a, j) => (j === i ? { ...a, ...patch } : a)) }));
  const moveAgent = (i: number, by: number) =>
    setDraft((d) => {
      const agents = [...d.agents];
      const [agent] = agents.splice(i, 1);
      agents.splice(i + by, 0, agent);
      return { ...d, agents };
    });

  if (!isNew && loaded.isLoading) return <div className="wrap"><Loading /></div>;
  if (!isNew && !loaded.data) return <div className="wrap"><ErrorNote error={loaded.error} /></div>;

  const deleteError =
    remove.error instanceof ApiError && remove.error.status === 409 ? new Error(t("deleteSwarmActive")) : remove.error;
  return (
    <div className="wrap">
      <PageHead
        title={isNew ? t("newSwarm") : draft.name || loaded.data?.swarm.name}
        crumb={{ to: "/swarms", label: t("swarmsTitle") }}
        sub={!isNew && loaded.data ? t("version", { n: loaded.data.swarm.version }) : undefined}
      >
        {!isNew && atLeast(level, "run") && (
          <button className="btn" onClick={() => navigate(`/runs/new?swarm=${id}`)}>
            {t("run")}
          </button>
        )}
        {!isNew && atLeast(level, "own") && (
          <button
            className="btn danger"
            disabled={remove.isPending}
            onClick={() =>
              window.confirm(`${t("confirmDelete", { name: draft.name })}\n${t("deleteSwarmWarn")}`) && remove.mutate()
            }
          >
            {t("delete")}
          </button>
        )}
      </PageHead>
      {readOnly && <div className="note">{isNew ? t("readOnly") : t("swarmViewOnly")}</div>}
      {conflict && <div className="note bad" role="alert">{t("changedElsewhere")}</div>}
      <ErrorNote error={deleteError} />
      <form
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <fieldset disabled={readOnly} className="plain">
          <section className="panel">
            <div className="f2">
              <div className="field">
                <label className="l" htmlFor="sw-name">{t("swarmName")}</label>
                <input id="sw-name" className="in" dir="auto" required maxLength={200} value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
              </div>
              <div className="field">
                <label className="l" htmlFor="sw-steps">{t("maxSteps")}</label>
                <input id="sw-steps" className="in" type="number" min={1} required value={draft.max_steps} onChange={(e) => setDraft({ ...draft, max_steps: Number(e.target.value) })} />
              </div>
              <div className="field">
                <label className="l" htmlFor="sw-turn">{t("turnTimeout")}</label>
                {/* Kept in seconds; the API can set a part of a minute. */}
                <input
                  id="sw-turn"
                  className="in"
                  type="number"
                  min={1}
                  step="any"
                  required
                  aria-describedby="sw-turn-hint"
                  value={draft.turn_timeout_seconds ? draft.turn_timeout_seconds / 60 : ""}
                  onChange={(e) => setDraft({ ...draft, turn_timeout_seconds: Math.round(Number(e.target.value) * 60) })}
                />
                <small id="sw-turn-hint" className="muted">
                  {t("turnTimeoutHint")}
                  {maxTurnMinutes ? ` ${t("turnTimeoutMax", { max: maxTurnMinutes })}` : ""}
                </small>
              </div>
            </div>
            <div className="field">
              <label className="l" htmlFor="sw-desc">{t("description")}</label>
              <input id="sw-desc" className="in" dir="auto" value={draft.description} onChange={(e) => setDraft({ ...draft, description: e.target.value })} />
            </div>
          </section>
          <section className="panel">
            <h2>{t("agents")}</h2>
            {draft.agents.map((agent, i) => (
              <div className="agent" key={i}>
                <div className="row">
                  <span className="n">{i + 1}</span>
                  <strong className="grow">{agent.name || t("agent", { n: i + 1 })}</strong>
                  <button type="button" className="btn sm" disabled={i === 0} onClick={() => moveAgent(i, -1)} aria-label={`${t("moveUp")} ${agent.name}`}>↑</button>
                  <button type="button" className="btn sm" disabled={i === draft.agents.length - 1} onClick={() => moveAgent(i, 1)} aria-label={`${t("moveDown")} ${agent.name}`}>↓</button>
                  <button
                    type="button"
                    className="btn sm"
                    disabled={draft.agents.length === 1}
                    onClick={() => setDraft((d) => ({ ...d, agents: d.agents.filter((_, j) => j !== i) }))}
                  >
                    {t("remove")}
                  </button>
                </div>
                <div className="f2">
                  <div className="field">
                    <label className="l" htmlFor={`ag-name-${i}`}>{t("agentName")}</label>
                    <input id={`ag-name-${i}`} className="in" dir="auto" required value={agent.name} onChange={(e) => setAgent(i, { name: e.target.value })} />
                  </div>
                  <div className="field">
                    <label className="l" htmlFor={`ag-model-${i}`}>{t("model")}</label>
                    <ModelField id={`ag-model-${i}`} value={agent.model} servers={servers} onChange={(model) => setAgent(i, { model })} />
                  </div>
                  <div className="field">
                    <label className="l" htmlFor={`ag-rounds-${i}`}>{t("toolRounds")}</label>
                    <input id={`ag-rounds-${i}`} className="in" type="number" min={0} value={agent.max_tool_rounds} onChange={(e) => setAgent(i, { max_tool_rounds: Number(e.target.value) })} />
                  </div>
                </div>
                <div className="field">
                  <label className="l" htmlFor={`ag-prompt-${i}`}>{t("prompt")}</label>
                  <textarea id={`ag-prompt-${i}`} className="in" dir="auto" required rows={4} value={agent.system_prompt} onChange={(e) => setAgent(i, { system_prompt: e.target.value })} />
                </div>
                <div className="field">
                  <span className="l">{t("tools")}</span>
                  <ToolPicker tools={tools.data ?? []} value={agent.tool_names} disabled={readOnly} onChange={(names) => setAgent(i, { tool_names: names })} />
                </div>
              </div>
            ))}
            <button type="button" className="btn" onClick={() => setDraft((d) => ({ ...d, agents: [...d.agents, blankAgent(d.agents.length + 1)] }))}>
              + {t("addAgent")}
            </button>
          </section>
          {isNew && <NewSwarmAccess value={access} onChange={setAccess} />}
          <ErrorNote error={save.error instanceof ApiError && save.error.status === 412 ? null : save.error} />
          {save.isSuccess && !isNew && <div className="note good" role="status">{t("saved")}</div>}
          <div className="row panel">
            <button className="btn pri" type="submit" disabled={save.isPending}>{t("save")}</button>
            <button type="button" className="btn" onClick={() => navigate("/swarms")}>{t("cancel")}</button>
          </div>
        </fieldset>
      </form>
      {!isNew && id && <SwarmAccessPanel swarmId={id} />}
      {!isNew && id && <SwarmSchedules swarmId={id} level={level} />}
    </div>
  );
}
