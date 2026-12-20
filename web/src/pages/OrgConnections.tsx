// The organization's connections (app/api/routers/connections.py):
// GitHub and Slack apps and webhooks that start a swarm, and outgoing
// webhooks that hear when a run ends. Editors add them, admins remove
// them. Secrets go in once and are never shown again; an incoming
// webhook's address holds its secret, so it's shown only right after
// it's made.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { ModelKey, OrgConnection, OrgConnectionCreated, Swarm } from "../lib/types";
import { CopyButton } from "./CopyButton";
import { ErrorNote, Loading } from "./common";

type Kind = OrgConnection["kind"];
const KINDS: Kind[] = ["github", "slack", "webhook_inbound", "webhook_outbound"];

function randomSecret(): string {
  const bytes = new Uint8Array(24);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** The address the other side calls, for the kinds that are called. */
export function inboundUrl(origin: string, created: OrgConnectionCreated): string | null {
  if (created.kind === "github") return `${origin}/v1/webhooks/github/${created.id}`;
  if (created.kind === "slack") return `${origin}/v1/webhooks/slack/${created.id}`;
  if (created.kind === "webhook_inbound" && created.webhook_token) {
    return `${origin}/v1/webhooks/trigger/${created.webhook_token}`;
  }
  return null;
}

export function connectionBody(form: {
  kind: Kind;
  name: string;
  swarmId: string;
  keyId: string;
  token: string;
  webhookSecret: string;
  botToken: string;
  signingSecret: string;
  callbackUrl: string;
}) {
  const runCredential = form.keyId ? { run_credential: { kind: "stored", credential_id: form.keyId } } : {};
  const name = form.name.trim();
  switch (form.kind) {
    case "github":
      return {
        kind: form.kind,
        name,
        config: { swarm_id: form.swarmId },
        secret: { token: form.token.trim(), webhook_secret: form.webhookSecret.trim(), ...runCredential },
      };
    case "slack":
      return {
        kind: form.kind,
        name,
        config: { swarm_id: form.swarmId },
        secret: { bot_token: form.botToken.trim(), signing_secret: form.signingSecret.trim(), ...runCredential },
      };
    case "webhook_inbound":
      return {
        kind: form.kind,
        name,
        config: { swarm_id: form.swarmId },
        ...(form.keyId ? { secret: runCredential } : {}),
      };
    case "webhook_outbound":
      return { kind: form.kind, name, config: { callback_url: form.callbackUrl.trim() } };
  }
}

function AddForm({ onDone }: { onDone: () => void }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const swarms = useQuery({ queryKey: ["swarms"], queryFn: () => api<Swarm[]>("/v1/swarms") });
  const keys = useQuery({ queryKey: ["keys"], queryFn: () => api<ModelKey[]>("/v1/model-credentials") });
  const [form, setForm] = useState({
    kind: "webhook_inbound" as Kind,
    name: "",
    swarmId: "",
    keyId: "",
    token: "",
    webhookSecret: randomSecret(),
    botToken: "",
    signingSecret: "",
    callbackUrl: "",
  });
  const set = (patch: Partial<typeof form>) => setForm((f) => ({ ...f, ...patch }));
  const create = useMutation({
    mutationFn: () => api<OrgConnectionCreated>("/v1/connections", { body: connectionBody(form) }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["org-connections"] }),
  });
  const created = create.data;
  if (created) {
    const url = inboundUrl(window.location.origin, created);
    return (
      <div className="panel">
        <div className="note good" role="status">
          <span className="grow">{t("connCreated", { name: created.name })}</span>
        </div>
        {url && (
          <>
            <p>{t("connSetUrl")}</p>
            <div className="row">
              <code className="ltr grow secret">{url}</code>
              <CopyButton text={url} />
            </div>
            {created.kind === "github" && (
              <>
                <p>{t("ghWebhookSecret")}</p>
                <div className="row">
                  <code className="ltr grow secret">{form.webhookSecret}</code>
                  <CopyButton text={form.webhookSecret} />
                </div>
              </>
            )}
            {(created.kind === "webhook_inbound" || created.kind === "github") && (
              <p className="muted">{t("connUrlOnce")}</p>
            )}
          </>
        )}
        <div className="row">
          <span className="grow" />
          <button className="btn pri" onClick={onDone}>{t("close")}</button>
        </div>
      </div>
    );
  }
  const needsSwarm = form.kind !== "webhook_outbound";
  const noSwarms = needsSwarm && swarms.isSuccess && swarms.data.length === 0;
  return (
    <form
      className="panel"
      onSubmit={(e) => {
        e.preventDefault();
        create.mutate();
      }}
    >
      <h2>{t("addConnection")}</h2>
      <ErrorNote error={create.error} />
      <div className="f2">
        <div className="field">
          <label className="l" htmlFor="c-kind">{t("connKind")}</label>
          <select id="c-kind" className="in" value={form.kind} onChange={(e) => set({ kind: e.target.value as Kind })}>
            {KINDS.map((k) => (
              <option key={k} value={k}>{t(`kind_${k}` as Key)}</option>
            ))}
          </select>
        </div>
        <div className="field">
          <label className="l" htmlFor="c-name">{t("name")}</label>
          <input id="c-name" className="in" dir="auto" required maxLength={200} value={form.name} onChange={(e) => set({ name: e.target.value })} />
        </div>
        {needsSwarm && (
          <>
            <div className="field">
              <label className="l" htmlFor="c-swarm">{t("connSwarm")}</label>
              <select id="c-swarm" className="in" required value={form.swarmId} onChange={(e) => set({ swarmId: e.target.value })}>
                <option value="" disabled>—</option>
                {(swarms.data ?? []).map((s) => (
                  <option key={s.id} value={s.id}>{s.name}</option>
                ))}
              </select>
              {noSwarms && <small className="muted">{t("noSwarmsForConn")}</small>}
            </div>
            <div className="field">
              <label className="l" htmlFor="c-key">{t("connKey")}</label>
              <select id="c-key" className="in" value={form.keyId} onChange={(e) => set({ keyId: e.target.value })}>
                <option value="">{t("defaultKey")}</option>
                {(keys.data ?? []).map((k) => (
                  <option key={k.id} value={k.id}>{k.name}</option>
                ))}
              </select>
            </div>
          </>
        )}
      </div>
      {form.kind === "github" && (
        <div className="f2">
          <div className="field">
            <label className="l" htmlFor="c-gh-token">{t("ghToken")}</label>
            <input id="c-gh-token" className="in ltr" dir="ltr" type="password" autoComplete="off" required value={form.token} onChange={(e) => set({ token: e.target.value })} />
          </div>
          <div className="field">
            <label className="l" htmlFor="c-gh-secret">{t("ghWebhookSecret")}</label>
            <input id="c-gh-secret" className="in ltr" dir="ltr" required minLength={16} value={form.webhookSecret} onChange={(e) => set({ webhookSecret: e.target.value })} />
            <small className="muted">{t("ghWebhookSecretHint")}</small>
          </div>
        </div>
      )}
      {form.kind === "slack" && <p className="muted small">{t("kind_slackHint")}</p>}
      {form.kind === "slack" && (
        <div className="f2">
          <div className="field">
            <label className="l" htmlFor="c-bot">{t("slackBotToken")}</label>
            <input id="c-bot" className="in ltr" dir="ltr" type="password" autoComplete="off" required value={form.botToken} onChange={(e) => set({ botToken: e.target.value })} />
          </div>
          <div className="field">
            <label className="l" htmlFor="c-signing">{t("slackSigning")}</label>
            <input id="c-signing" className="in ltr" dir="ltr" type="password" autoComplete="off" required value={form.signingSecret} onChange={(e) => set({ signingSecret: e.target.value })} />
          </div>
        </div>
      )}
      {form.kind === "webhook_outbound" && (
        <div className="field">
          <label className="l" htmlFor="c-callback">{t("callbackUrl")}</label>
          <input id="c-callback" className="in ltr" dir="ltr" type="url" required placeholder="https://" value={form.callbackUrl} onChange={(e) => set({ callbackUrl: e.target.value })} />
        </div>
      )}
      <div className="row">
        <span className="grow" />
        <button type="button" className="btn" onClick={onDone}>{t("cancel")}</button>
        <button type="submit" className="btn pri" disabled={create.isPending || noSwarms}>{t("add")}</button>
      </div>
    </form>
  );
}

export function OrgConnections() {
  const { t, relative } = useI18n();
  const session = useSession();
  const client = useQueryClient();
  const [adding, setAdding] = useState(false);
  const list = useQuery({ queryKey: ["org-connections"], queryFn: () => api<OrgConnection[]>("/v1/connections") });
  const remove = useMutation({
    mutationFn: (id: string) => api<void>(`/v1/connections/${id}`, { method: "DELETE" }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["org-connections"] }),
  });
  return (
    <section className="panel">
      <div className="row">
        <h2 className="grow">{t("orgConnections")}</h2>
        {session.canEdit && !adding && (
          <button className="btn sm pri" onClick={() => setAdding(true)}>{t("addConnection")}</button>
        )}
      </div>
      <p className="muted">{t("orgConnectionsHint")}</p>
      {adding && <AddForm onDone={() => setAdding(false)} />}
      <ErrorNote error={list.error ?? remove.error} />
      {list.isLoading ? (
        <Loading />
      ) : list.data?.length ? (
        <ul className="list">
          {list.data.map((c) => (
            <li className="item" key={c.id}>
              <div className="t">
                <strong>{c.name}</strong>
                <small>
                  {t(`kind_${c.kind}` as Key)} · {relative(c.created_at)}
                  {typeof c.config.callback_url === "string" && (
                    <>
                      {" · "}
                      <span className="ltr">{c.config.callback_url}</span>
                    </>
                  )}
                </small>
              </div>
              {session.isAdmin && (
                <button
                  className="btn sm danger"
                  disabled={remove.isPending}
                  onClick={() => window.confirm(t("confirmDelete", { name: c.name })) && remove.mutate(c.id)}
                >
                  {t("delete")}
                </button>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty">{t("noOrgConnections")}</p>
      )}
    </section>
  );
}
