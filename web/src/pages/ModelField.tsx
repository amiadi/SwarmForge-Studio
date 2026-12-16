// The model of one agent in the swarm editor. When the space has a saved
// self-hosted server (Ollama, vLLM, LM Studio), the field is a list of the
// models that server offers, saved as `openai/<name>` so litellm reaches
// the server's OpenAI-compatible API; "Another model" keeps free typing,
// which must name the provider (`provider/model`).
import { useQueries, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { ModelKey, ModelKeyCheck } from "../lib/types";

export const OTHER = "__other__";

// litellm needs `provider/model`; a vLLM name may itself hold a slash.
export const MODEL_PATTERN = "\\S+/\\S+";

export function serverModel(name: string): string {
  return `openai/${name}`;
}

export interface LocalServer {
  key: ModelKey;
  models: string[];
  error: string | null;
  loading: boolean;
}

/** The saved self-hosted servers and the models each one offers. */
export function useLocalServers(enabled: boolean): LocalServer[] {
  const keys = useQuery({
    queryKey: ["keys"],
    enabled,
    queryFn: () => api<ModelKey[]>("/v1/model-credentials"),
  });
  const local = (keys.data ?? []).filter((k) => k.kind === "local");
  const lists = useQueries({
    queries: local.map((key) => ({
      queryKey: ["server-models", key.id, key.api_base],
      queryFn: () => api<ModelKeyCheck>(`/v1/model-credentials/${key.id}/models`),
      staleTime: 60_000,
      retry: false,
    })),
  });
  return local.map((key, i) => {
    const q = lists[i];
    const answer = q?.data;
    return {
      key,
      models: answer?.ok ? answer.models : [],
      error: answer && !answer.ok ? answer.error : q?.error ? String((q.error as Error).message) : null,
      loading: !!q?.isLoading,
    };
  });
}

export function ModelField({
  id,
  value,
  onChange,
  servers,
}: {
  id: string;
  value: string;
  onChange: (model: string) => void;
  servers: LocalServer[];
}) {
  const { t } = useI18n();
  const offered = servers.flatMap((s) => s.models.map(serverModel));
  const listed = offered.includes(value);
  const [typing, setTyping] = useState(!listed && value !== "");
  // A swarm loaded after the lists arrive: show its model where it fits.
  useEffect(() => {
    if (offered.includes(value)) setTyping(false);
    else if (value) setTyping(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value, offered.join("\n")]);

  const input = (
    <input
      id={servers.length ? `${id}-text` : id}
      className="in ltr"
      required
      dir="ltr"
      pattern={MODEL_PATTERN}
      title={t("modelNeedsPrefix")}
      aria-label={servers.length ? t("otherModel") : undefined}
      value={value}
      onChange={(e) => onChange(e.target.value)}
    />
  );
  if (!servers.length) {
    return (
      <>
        {input}
        <p className="hint">{t("modelHint")}</p>
      </>
    );
  }
  return (
    <>
      <select
        id={id}
        className="in ltr"
        dir="ltr"
        required={!typing}
        value={typing ? OTHER : listed ? value : ""}
        onChange={(e) => {
          if (e.target.value === OTHER) {
            setTyping(true);
            if (listed) onChange("");
          } else {
            setTyping(false);
            onChange(e.target.value);
          }
        }}
      >
        <option value="">{t("pickModel")}</option>
        {servers.map((s) => (
          <optgroup key={s.key.id} label={s.key.name}>
            {s.models.map((m) => (
              <option key={m} value={serverModel(m)}>{m}</option>
            ))}
          </optgroup>
        ))}
        <option value={OTHER}>{t("otherModel")}</option>
      </select>
      {typing && input}
      {servers
        .filter((s) => s.error)
        .map((s) => (
          <p key={s.key.id} className="hint">
            {t("serverModelsFailed", { name: s.key.name, error: s.error ?? "" })}
          </p>
        ))}
      {servers.some((s) => s.loading) && <p className="hint">{t("serverModelsLoading")}</p>}
      <p className="hint">{typing ? t("modelHint") : t("serverModelHint")}</p>
    </>
  );
}
