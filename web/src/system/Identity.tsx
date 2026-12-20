// /app/system/identity: how everyone signs in, for the whole installation
// (Zitadel's default rules): the ways in, and Google or Microsoft with
// their steps beside the form. An organization's own rules and providers
// are on its sign-in page (chapter 11).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { loadConfig } from "../lib/auth";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { ErrorNote, Loading } from "../pages/common";
import { CopyButton, SysHead } from "./common";

interface LoginSettings {
  password_login: boolean;
  self_registration: boolean;
  external_login: boolean;
  mfa_required: boolean;
  hide_password_reset: boolean;
  passkeys: boolean;
}

interface Provider {
  id: string;
  name: string;
  kind: string;
  state: string;
  on_login_page: boolean;
}

interface IdentityRead {
  settings_configured: boolean;
  login: LoginSettings | null;
  providers: Provider[] | null;
}

type Kind = "google" | "microsoft";
type Tenant = "organizations" | "common" | "consumers" | "one";

const METHODS: (keyof LoginSettings)[] = ["password_login", "passkeys", "mfa_required", "external_login", "self_registration", "hide_password_reset"];
// Turning these on (or password sign-in off) changes how everyone gets in: asked first.
const ASK_ON: (keyof LoginSettings)[] = ["mfa_required", "self_registration"];

export function providerBody(kind: Kind, form: { clientId: string; secret: string; tenant: Tenant; tenantId: string; autoCreate: boolean }) {
  return {
    kind,
    client_id: form.clientId.trim(),
    client_secret: form.secret.trim(),
    ...(kind === "microsoft" ? { tenant: form.tenant === "one" ? form.tenantId.trim() : form.tenant } : {}),
    auto_create_users: form.autoCreate,
  };
}

/** Text with **bold** parts (what to click or pick). */
function Bold({ text }: { text: string }) {
  const parts = text.split(/\*\*(.+?)\*\*/g);
  return <>{parts.map((part, i) => (i % 2 ? <strong key={i}>{part}</strong> : part))}</>;
}

function Methods({ login }: { login: LoginSettings }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const change = useMutation({
    mutationFn: (changes: Partial<LoginSettings>) => api<LoginSettings>("/v1/admin/identity/login", { method: "PATCH", body: changes }),
    onSuccess: (data) =>
      client.setQueryData<IdentityRead>(["admin-identity"], (old) => (old ? { ...old, login: data } : old)),
  });
  return (
    <section className="panel" aria-labelledby="methods-title">
      <h2 id="methods-title">{t("idMethods")}</h2>
      <p className="muted">{t("idMethodsHint")}</p>
      <ul className="list">
        {METHODS.map((key) => {
          const on = login[key];
          return (
            <li key={key} className="item">
              <span className="t">
                <label htmlFor={`lp-${key}`}>{t(`lp_${key}` as Key)}</label>
                <small>{t(`lp_${key}Hint` as Key)}</small>
              </span>
              <input
                id={`lp-${key}`}
                type="checkbox"
                role="switch"
                className="switch"
                checked={on}
                disabled={change.isPending}
                onChange={(e) => {
                  const next = e.target.checked;
                  const risky = (next && ASK_ON.includes(key)) || (!next && key === "password_login");
                  if (risky && !window.confirm(t(next ? "idOnConfirm" : "idOffConfirm"))) return;
                  change.mutate({ [key]: next });
                }}
              />
            </li>
          );
        })}
      </ul>
      <ErrorNote error={change.error} />
      {change.isSuccess && <p className="muted">{t("idSaved")}</p>}
    </section>
  );
}

function AddProvider({ kind, callback, onAdded }: { kind: Kind; callback: string | null; onAdded: (name: string) => void }) {
  const { t } = useI18n();
  const [form, setForm] = useState({ clientId: "", secret: "", tenant: "organizations" as Tenant, tenantId: "", autoCreate: false });
  const set = (patch: Partial<typeof form>) => setForm((f) => ({ ...f, ...patch }));
  const add = useMutation({
    mutationFn: () => api<Provider>("/v1/admin/identity/providers", { body: providerBody(kind, form) }),
    onSuccess: (data) => onAdded(data.name),
  });
  const steps: Key[] = kind === "google" ? ["idg_1", "idg_2", "idg_3", "idg_4", "idg_5"] : ["idm_1", "idm_2", "idm_3", "idm_4", "idm_5"];
  const callbackStep: Key = kind === "google" ? "idg_4" : "idm_3";
  const ready = form.clientId.trim() && form.secret.trim() && (kind === "google" || form.tenant !== "one" || form.tenantId.trim());
  return (
    <div className="cols even setup">
      <div className="guide">
        <h3>{t("smSteps")}</h3>
        <ol>
          {steps.map((key) => (
            <li key={key}>
              <Bold text={t(key)} />
              {key === callbackStep && callback && (
                <div className="copyline">
                  <code className="ltr grow" dir="ltr">
                    {callback}
                  </code>
                  <CopyButton text={callback} />
                </div>
              )}
            </li>
          ))}
        </ol>
        <a
          className="btn sm"
          href={kind === "google" ? "https://console.cloud.google.com/apis/credentials" : "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade"}
          target="_blank"
          rel="noreferrer"
        >
          {t(kind === "google" ? "idg_link" : "idm_link")} ↗
        </a>
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          add.mutate();
        }}
      >
        <div className="field">
          <label htmlFor="idp-client">{t("idClientId")}</label>
          <input id="idp-client" className="in ltr" dir="ltr" autoComplete="off" value={form.clientId} onChange={(e) => set({ clientId: e.target.value })} />
        </div>
        <div className="field">
          <label htmlFor="idp-secret">{t("idClientSecret")}</label>
          <input id="idp-secret" className="in ltr" dir="ltr" type="password" autoComplete="new-password" value={form.secret} onChange={(e) => set({ secret: e.target.value })} />
        </div>
        {kind === "microsoft" && (
          <div className="field">
            <label htmlFor="idp-tenant">{t("idTenant")}</label>
            <select id="idp-tenant" className="in" value={form.tenant} onChange={(e) => set({ tenant: e.target.value as Tenant })}>
              <option value="organizations">{t("idTenantOrgs")}</option>
              <option value="one">{t("idTenantOne")}</option>
              <option value="common">{t("idTenantCommon")}</option>
              <option value="consumers">{t("idTenantConsumers")}</option>
            </select>
            {form.tenant === "one" && (
              <input
                className="in ltr"
                dir="ltr"
                aria-label={t("idTenantId")}
                placeholder={t("idTenantId")}
                value={form.tenantId}
                onChange={(e) => set({ tenantId: e.target.value })}
                style={{ marginTop: 8 }}
              />
            )}
          </div>
        )}
        <label className="row field">
          <input type="checkbox" checked={form.autoCreate} onChange={(e) => set({ autoCreate: e.target.checked })} />
          {t("idAutoCreate")}
        </label>
        <p className="hint">{t("idAutoCreateHint")}</p>
        <ErrorNote error={add.error} />
        <button className="btn pri" disabled={!ready || add.isPending}>
          {t("idAddSave")}
        </button>
      </form>
    </div>
  );
}

function Providers({ providers, externalOn }: { providers: Provider[]; externalOn: boolean }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [kind, setKind] = useState<Kind | null>(null);
  const [added, setAdded] = useState<string | null>(null);
  const config = useQuery({ queryKey: ["config"], queryFn: () => loadConfig(), staleTime: Infinity });
  const callback = config.data?.authority ? `${config.data.authority.replace(/\/$/, "")}/idps/callback` : null;
  const remove = useMutation({
    mutationFn: (id: string) => api(`/v1/admin/identity/providers/${encodeURIComponent(id)}`, { method: "DELETE" }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["admin-identity"] }),
  });
  return (
    <section className="panel" aria-labelledby="prov-title">
      <h2 id="prov-title">{t("idProviders")}</h2>
      {!externalOn && providers.length > 0 && <p className="hint">{t("lp_external_loginHint")}</p>}
      {added && (
        <div className="note good" role="status">
          <span className="grow">{t("idAdded", { name: added })}</span>
        </div>
      )}
      {providers.length === 0 ? (
        <p className="muted">{t("idProvidersNone")}</p>
      ) : (
        <ul className="list">
          {providers.map((p) => (
            <li key={p.id} className="item">
              <span className="t">
                {p.name}
                <small className="ltr">{p.kind}</small>
              </span>
              {p.on_login_page && <span className="badge ok">{t("idOnPage")}</span>}
              <button
                className="btn sm danger"
                disabled={remove.isPending}
                onClick={() => window.confirm(t("idRemoveConfirm", { name: p.name })) && remove.mutate(p.id)}
              >
                {t("idRemove")}
              </button>
            </li>
          ))}
        </ul>
      )}
      <ErrorNote error={remove.error} />
      <h3>{t("idAdd")}</h3>
      <div className="grid cards" role="radiogroup" aria-label={t("idAdd")}>
        {(["google", "microsoft"] as Kind[]).map((card) => (
          <button key={card} role="radio" aria-checked={kind === card} className={`pcard${kind === card ? " on" : ""}`} onClick={() => setKind(card)}>
            <strong>{t(`idp_${card}` as Key)}</strong>
            <small>{t(`idp_${card}Blurb` as Key)}</small>
          </button>
        ))}
      </div>
      {kind && (
        <AddProvider
          key={kind}
          kind={kind}
          callback={callback}
          onAdded={(name) => {
            setAdded(name);
            setKind(null);
            void client.invalidateQueries({ queryKey: ["admin-identity"] });
          }}
        />
      )}
    </section>
  );
}

export function SystemIdentity() {
  const { t } = useI18n();
  const identity = useQuery({ queryKey: ["admin-identity"], queryFn: () => api<IdentityRead>("/v1/admin/identity") });
  const data = identity.data;
  return (
    <div className="wrap system">
      <SysHead icon="lock" title={t("idTitle")} sub={t("idSub")} />
      <ErrorNote error={identity.error} onRetry={() => identity.refetch()} />
      {identity.isLoading && <Loading />}
      {data && !data.settings_configured && (
        <div className="note" role="status">
          <span className="grow">{t("idNoSettings")}</span>
        </div>
      )}
      {data?.login && <Methods login={data.login} />}
      {data?.providers && <Providers providers={data.providers} externalOn={Boolean(data.login?.external_login)} />}
    </div>
  );
}
