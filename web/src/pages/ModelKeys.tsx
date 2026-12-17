// Model keys: cloud provider keys and local model servers, kept by the
// API encrypted (app/api/routers/model_credentials.py). A key is sent
// once and never shown again, only its last characters.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { ModelKey, ModelKeyCheck } from "../lib/types";
import { ErrorNote, Loading, PageHead } from "./common";

interface Form {
  name: string;
  kind: "api_key" | "local";
  provider: string;
  api_key: string;
  api_base: string;
  is_default: boolean;
}

const empty: Form = { name: "", kind: "api_key", provider: "", api_key: "", api_base: "", is_default: false };

function KeyForm({ existing, onDone }: { existing?: ModelKey; onDone: () => void }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [form, setForm] = useState<Form>(
    existing
      ? {
          name: existing.name,
          kind: existing.kind,
          provider: existing.provider ?? "",
          api_key: "",
          api_base: existing.api_base ?? "",
          is_default: existing.is_default,
        }
      : empty,
  );
  const save = useMutation({
    mutationFn: () => {
      const common = {
        name: form.name.trim(),
        provider: form.provider.trim() || null,
        api_base: form.api_base.trim() || null,
        is_default: form.is_default,
      };
      if (existing) {
        return api<ModelKey>(`/v1/model-credentials/${existing.id}`, {
          method: "PATCH",
          body: { ...common, ...(form.api_key ? { api_key: form.api_key } : {}) },
        });
      }
      return api<ModelKey>("/v1/model-credentials", {
        body: { ...common, kind: form.kind, api_key: form.api_key || null },
      });
    },
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["keys"] });
      onDone();
    },
  });
  const set = (patch: Partial<Form>) => setForm((f) => ({ ...f, ...patch }));
  return (
    <form
      className="panel"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <h2>{existing ? existing.name : t("newKey")}</h2>
      <ErrorNote error={save.error} />
      <div className="f2">
        <div className="field">
          <label className="l" htmlFor="k-name">{t("name")}</label>
          <input id="k-name" className="in" dir="auto" required maxLength={200} value={form.name} onChange={(e) => set({ name: e.target.value })} />
        </div>
        <div className="field">
          <label className="l" htmlFor="k-kind">{t("kind")}</label>
          <select id="k-kind" className="in" disabled={Boolean(existing)} value={form.kind} onChange={(e) => set({ kind: e.target.value as Form["kind"] })}>
            <option value="api_key">{t("kindApi")}</option>
            <option value="local">{t("kindLocal")}</option>
          </select>
        </div>
        <div className="field">
          <label className="l" htmlFor="k-provider">{t("provider")}</label>
          <input id="k-provider" className="in ltr" dir="ltr" placeholder={form.kind === "local" ? "ollama" : "anthropic"} value={form.provider} onChange={(e) => set({ provider: e.target.value })} />
        </div>
      </div>
      {form.kind === "local" && (
        <div className="field">
          <label className="l" htmlFor="k-base">{t("apiBase")}</label>
          <input id="k-base" className="in ltr" dir="ltr" required type="url" placeholder="http://ollama:11434" value={form.api_base} onChange={(e) => set({ api_base: e.target.value })} />
        </div>
      )}
      <div className="field">
        <label className="l" htmlFor="k-key">{existing ? t("keyReplace") : t("apiKey")}</label>
        <input
          id="k-key"
          className="in ltr"
          dir="ltr"
          type="password"
          autoComplete="off"
          required={!existing && form.kind === "api_key"}
          value={form.api_key}
          onChange={(e) => set({ api_key: e.target.value })}
        />
      </div>
      <label className="chip">
        <input type="checkbox" checked={form.is_default} onChange={(e) => set({ is_default: e.target.checked })} />
        {t("makeDefault")}
      </label>
      <div className="row">
        <span className="grow" />
        <button type="button" className="btn" onClick={onDone}>{t("cancel")}</button>
        <button type="submit" className="btn pri" disabled={save.isPending}>{t("save")}</button>
      </div>
    </form>
  );
}

function KeyRow({ item, canChange, onEdit }: { item: ModelKey; canChange: boolean; onEdit: () => void }) {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const check = useMutation({ mutationFn: () => api<ModelKeyCheck>(`/v1/model-credentials/${item.id}/check`, { method: "POST" }) });
  const remove = useMutation({
    mutationFn: () => api<void>(`/v1/model-credentials/${item.id}`, { method: "DELETE" }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["keys"] }),
  });
  return (
    <div className="item">
      <div className="t">
        <strong>{item.name}</strong> {item.is_default && <span className="badge ok">{t("isDefault")}</span>}
        <small>
          {item.kind === "local" ? t("kindLocal") : t("kindApi")}
          {item.provider && <> · <span className="ltr">{item.provider}</span></>}
          {item.api_base && <> · <span className="ltr">{item.api_base}</span></>}
          {item.secret_hint && <> · <span className="ltr">…{item.secret_hint}</span></>}
          {" · "}
          {t("lastUsed")}: {item.last_used_at ? relative(item.last_used_at) : t("never")}
        </small>
        {check.data && (
          <small role="status" className={check.data.ok ? "" : "bad"}>
            {check.data.ok
              ? t("checkOk", { models: check.data.models.slice(0, 8).join(", ") || "—" })
              : t("checkFail", { error: check.data.error ?? "" })}
          </small>
        )}
        <ErrorNote error={check.error ?? remove.error} />
      </div>
      {canChange && (
        <div className="row">
          <button className="btn sm" disabled={check.isPending} onClick={() => check.mutate()}>{t("check")}</button>
          <button className="btn sm" onClick={onEdit}>{t("edit")}</button>
          <button
            className="btn sm danger"
            disabled={remove.isPending}
            onClick={() => window.confirm(t("confirmDelete", { name: item.name })) && remove.mutate()}
          >
            {t("delete")}
          </button>
        </div>
      )}
    </div>
  );
}

export function ModelKeys() {
  const { t } = useI18n();
  const session = useSession();
  const keys = useQuery({ queryKey: ["keys"], queryFn: () => api<ModelKey[]>("/v1/model-credentials") });
  const [editing, setEditing] = useState<string | null>(null); // "new" or a key id
  // Keys are an admin's to change (an editor uses them).
  const canChange = session.isAdmin;
  return (
    <div className="wrap">
      <PageHead title={t("keysTitle")} sub={t("keysSub")}>
        {canChange && editing !== "new" && (
          <button className="btn pri" onClick={() => setEditing("new")}>{t("newKey")}</button>
        )}
      </PageHead>
      {editing === "new" && <KeyForm onDone={() => setEditing(null)} />}
      <ErrorNote error={keys.error} onRetry={() => keys.refetch()} />
      <section className="panel">
        {keys.isLoading ? (
          <Loading />
        ) : keys.data?.length ? (
          <div className="list">
            {keys.data.map((item) =>
              editing === item.id ? (
                <KeyForm key={item.id} existing={item} onDone={() => setEditing(null)} />
              ) : (
                <KeyRow key={item.id} item={item} canChange={canChange} onEdit={() => setEditing(item.id)} />
              ),
            )}
          </div>
        ) : (
          <p className="empty">{t("noKeys")}</p>
        )}
      </section>
    </div>
  );
}
