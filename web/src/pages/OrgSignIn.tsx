// Sign-in: how people of this organization sign in (/v1/org/identity,
// app/api/routers/org_identity.py). An org admin connects the
// organization's own directory (LDAP / Active Directory), OIDC or SAML
// provider, tests it with a real person, shares the "sign in as this
// organization" link, and can turn password sign-in off once the
// directory works. Secrets (the bind password, the client secret) are
// sent once and never shown again.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { loadConfig, orgSignInLink } from "../lib/auth";
import { useI18n } from "../lib/i18n";
import type {
  LdapTestResult,
  OidcCheckResult,
  OrgIdentity,
  OrgIdentityProvider,
  OrgLoginSettings,
} from "../lib/types";
import { CopyButton } from "./CopyButton";
import { ErrorNote, Loading, PageHead } from "./common";

const KEY = ["org-identity"];

/** One per line (commas work too); blanks dropped. */
export function lines(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export interface LdapForm {
  name: string;
  servers: string;
  start_tls: boolean;
  base_dn: string;
  bind_dn: string;
  bind_password: string;
  user_filters: string;
  user_object_classes: string;
  root_ca_pem: string;
  auto_create_users: boolean;
  id_attribute: string;
  first_name_attribute: string;
  last_name_attribute: string;
  display_name_attribute: string;
  email_attribute: string;
  username_attribute: string;
}

export const EMPTY_LDAP: LdapForm = {
  name: "",
  servers: "",
  start_tls: false,
  base_dn: "",
  bind_dn: "",
  bind_password: "",
  user_filters: "sAMAccountName, mail",
  user_object_classes: "user",
  root_ca_pem: "",
  auto_create_users: true,
  id_attribute: "objectGUID",
  first_name_attribute: "givenName",
  last_name_attribute: "sn",
  display_name_attribute: "displayName",
  email_attribute: "mail",
  username_attribute: "sAMAccountName",
};

export function toLdapBody(form: LdapForm) {
  return {
    name: form.name.trim(),
    servers: lines(form.servers),
    start_tls: form.start_tls,
    base_dn: form.base_dn.trim(),
    bind_dn: form.bind_dn.trim(),
    bind_password: form.bind_password,
    user_filters: lines(form.user_filters),
    user_object_classes: lines(form.user_object_classes),
    root_ca_pem: form.root_ca_pem.trim() || null,
    auto_create_users: form.auto_create_users,
    id_attribute: form.id_attribute.trim(),
    first_name_attribute: form.first_name_attribute.trim(),
    last_name_attribute: form.last_name_attribute.trim(),
    display_name_attribute: form.display_name_attribute.trim(),
    email_attribute: form.email_attribute.trim(),
    username_attribute: form.username_attribute.trim(),
  };
}

export interface OidcForm {
  name: string;
  issuer: string;
  client_id: string;
  client_secret: string;
  scopes: string;
  id_token_mapping: boolean;
  auto_create_users: boolean;
}

export const EMPTY_OIDC: OidcForm = {
  name: "",
  issuer: "",
  client_id: "",
  client_secret: "",
  scopes: "openid profile email",
  id_token_mapping: false,
  auto_create_users: true,
};

export function toOidcBody(form: OidcForm) {
  return {
    name: form.name.trim(),
    issuer: form.issuer.trim(),
    client_id: form.client_id.trim(),
    client_secret: form.client_secret,
    scopes: form.scopes.split(/[\s,]+/).filter(Boolean),
    id_token_mapping: form.id_token_mapping,
    auto_create_users: form.auto_create_users,
  };
}

export interface SamlForm {
  name: string;
  source: "url" | "xml";
  metadata_url: string;
  metadata_xml: string;
  binding: "redirect" | "post";
  signed_requests: boolean;
  name_id_format: "persistent" | "email" | "transient";
  transient_mapping_attribute: string;
  auto_create_users: boolean;
}

export const EMPTY_SAML: SamlForm = {
  name: "",
  source: "url",
  metadata_url: "",
  metadata_xml: "",
  binding: "redirect",
  signed_requests: false,
  name_id_format: "persistent",
  transient_mapping_attribute: "",
  auto_create_users: true,
};

export function toSamlBody(form: SamlForm) {
  return {
    name: form.name.trim(),
    ...(form.source === "url" ? { metadata_url: form.metadata_url.trim() } : { metadata_xml: form.metadata_xml }),
    binding: form.binding,
    signed_requests: form.signed_requests,
    name_id_format: form.name_id_format,
    ...(form.name_id_format === "transient"
      ? { transient_mapping_attribute: form.transient_mapping_attribute.trim() }
      : {}),
    auto_create_users: form.auto_create_users,
  };
}

/** The sign-in service can't reach a provider at a private address the install didn't list. */
function deniedAddress(text: string | null | undefined): boolean {
  return /address is denied/.test(text ?? "");
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : "";
}

const KIND_LABELS = { ldap: "idpLdap", oidc: "idpOidc", saml: "idpSaml" } as const;

function Field({
  id,
  label,
  children,
  hint,
}: {
  id: string;
  label: string;
  children: React.ReactNode;
  hint?: string;
}) {
  return (
    <div className="field">
      <label className="l" htmlFor={id}>
        {label}
      </label>
      {children}
      {hint && <small className="muted">{hint}</small>}
    </div>
  );
}

function providerSummary(p: OrgIdentityProvider): string {
  const d = p.details as Record<string, unknown>;
  if (p.kind === "ldap") {
    const servers = Array.isArray(d.servers) ? (d.servers as string[]).join(", ") : "";
    return [servers, String(d.base_dn ?? "")].filter(Boolean).join(" · ");
  }
  if (p.kind === "oidc") return String(d.issuer ?? "");
  if (p.kind === "saml") return String(d.idp_entity_id ?? "");
  return "";
}

function ProviderRow({ provider, onChanged }: { provider: OrgIdentityProvider; onChanged: () => void }) {
  const { t } = useI18n();
  const [testing, setTesting] = useState(false);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const path = `/v1/org/identity/providers/${encodeURIComponent(provider.id)}`;
  const ldapTest = useMutation({
    mutationFn: () => api<LdapTestResult>(`${path}/test`, { method: "POST", body: { username, password } }),
    onSettled: () => setPassword(""),
  });
  const oidcCheck = useMutation({ mutationFn: () => api<OidcCheckResult>(`${path}/test`, { method: "POST" }) });
  const remove = useMutation({ mutationFn: () => api<void>(path, { method: "DELETE" }), onSuccess: onChanged });
  const isLdap = provider.kind === "ldap";
  const result = ldapTest.data;
  const d = provider.details as Record<string, unknown>;
  const spEntityId = provider.kind === "saml" ? String(d.sp_entity_id ?? "") : "";
  const spAcs = provider.kind === "saml" ? String(d.sp_acs_url ?? "") : "";
  return (
    <li className="item">
      <div className="t">
        <span>
          {provider.name} <span className="badge">{provider.kind in KIND_LABELS ? t(KIND_LABELS[provider.kind as keyof typeof KIND_LABELS]) : provider.kind}</span>
          {!provider.on_login_page && <span className="badge need"> {t("idpNotOnPage")}</span>}
        </span>
        <small className="ltr" dir="ltr">
          {providerSummary(provider)}
        </small>
        <small>{provider.auto_create_users ? t("idpAutoCreateOn") : t("idpAutoCreateOff")}</small>
        {spEntityId && (
          <>
            <small className="muted">{t("idpSamlRegister")}</small>
            <div className="row">
              <small>{t("idpSamlEntityId")}</small>
              <code dir="ltr">{spEntityId}</code>
              <CopyButton text={spEntityId} />
            </div>
            {spAcs && (
              <div className="row">
                <small>{t("idpSamlAcs")}</small>
                <code dir="ltr">{spAcs}</code>
                <CopyButton text={spAcs} />
              </div>
            )}
          </>
        )}
        <ErrorNote error={remove.error ?? ldapTest.error ?? oidcCheck.error} />
        {isLdap && testing && (
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault();
              ldapTest.mutate();
            }}
          >
            <input
              aria-label={t("idpTestUser")}
              placeholder={t("idpTestUser")}
              className="in ltr"
              dir="ltr"
              autoComplete="off"
              required
              maxLength={200}
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
            <input
              aria-label={t("idpTestPassword")}
              placeholder={t("idpTestPassword")}
              className="in ltr"
              dir="ltr"
              type="password"
              autoComplete="off"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
            <button type="submit" className="btn sm pri" disabled={ldapTest.isPending}>
              {t("idpTestRun")}
            </button>
          </form>
        )}
        {result && (
          <small role="status" className={result.ok ? "" : "bad"}>
            {result.ok
              ? t("idpTestOk", {
                  name: result.display_name || result.username || "",
                  email: result.email || "-",
                }) + (result.existing_user ? ` ${t("idpTestExisting")}` : ` ${t("idpTestNew")}`)
              : t("checkFail", { error: result.reason ?? "" })}
          </small>
        )}
        {oidcCheck.data && (
          <small role="status" className={oidcCheck.data.ok ? "" : "bad"}>
            {oidcCheck.data.ok
              ? t("idpCheckOk", { host: oidcCheck.data.sign_in_host ?? "" })
              : t("checkFail", { error: oidcCheck.data.reason ?? "" }) +
                (deniedAddress(oidcCheck.data.reason) ? ` ${t("idpCheckInternal")}` : "")}
          </small>
        )}
      </div>
      <div className="row">
        {isLdap ? (
          <button type="button" className="btn sm" onClick={() => setTesting((v) => !v)}>
            {t("idpTest")}
          </button>
        ) : (
          <button type="button" className="btn sm" disabled={oidcCheck.isPending} onClick={() => oidcCheck.mutate()}>
            {t("idpCheck")}
          </button>
        )}
        <button
          type="button"
          className="btn sm danger"
          disabled={remove.isPending}
          onClick={() => window.confirm(t("idpConfirmRemove", { name: provider.name })) && remove.mutate()}
        >
          {t("delete")}
        </button>
      </div>
    </li>
  );
}

function AddLdap({ onAdded }: { onAdded: () => void }) {
  const { t } = useI18n();
  const [form, setForm] = useState<LdapForm>(EMPTY_LDAP);
  const set = (patch: Partial<LdapForm>) => setForm((f) => ({ ...f, ...patch }));
  const add = useMutation({
    mutationFn: () => api<OrgIdentityProvider>("/v1/org/identity/providers/ldap", { method: "POST", body: toLdapBody(form) }),
    onSuccess: () => {
      setForm(EMPTY_LDAP);
      onAdded();
    },
  });
  return (
    <form
      className="panel"
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate();
      }}
    >
      <h2>{t("idpAddLdap")}</h2>
      <p className="muted">{t("idpLdapHint")}</p>
      <ErrorNote error={add.error} />
      <div className="f2">
        <Field id="l-name" label={t("name")}>
          <input id="l-name" className="in" dir="auto" required maxLength={200} placeholder={t("idpLdapNamePh")} value={form.name} onChange={(e) => set({ name: e.target.value })} />
        </Field>
        <Field id="l-servers" label={t("idpServers")} hint={t("idpServersHint")}>
          <textarea id="l-servers" className="in ltr" dir="ltr" rows={2} required placeholder="ldaps://dc1.corp.example:636" value={form.servers} onChange={(e) => set({ servers: e.target.value })} />
        </Field>
        <Field id="l-base" label={t("idpBaseDn")}>
          <input id="l-base" className="in ltr" dir="ltr" required maxLength={500} placeholder="DC=corp,DC=example" value={form.base_dn} onChange={(e) => set({ base_dn: e.target.value })} />
        </Field>
        <Field id="l-bind" label={t("idpBindDn")} hint={t("idpBindDnHint")}>
          <input id="l-bind" className="in ltr" dir="ltr" required maxLength={500} placeholder="svc-swarmforge@corp.example" value={form.bind_dn} onChange={(e) => set({ bind_dn: e.target.value })} />
        </Field>
        <Field id="l-pass" label={t("idpBindPassword")}>
          <input id="l-pass" className="in ltr" dir="ltr" type="password" autoComplete="new-password" required value={form.bind_password} onChange={(e) => set({ bind_password: e.target.value })} />
        </Field>
        <Field id="l-filters" label={t("idpUserFilters")} hint={t("idpUserFiltersHint")}>
          <input id="l-filters" className="in ltr" dir="ltr" required value={form.user_filters} onChange={(e) => set({ user_filters: e.target.value })} />
        </Field>
      </div>
      <label className="chip">
        <input type="checkbox" checked={form.start_tls} onChange={(e) => set({ start_tls: e.target.checked })} />
        {t("idpStartTls")}
      </label>
      <label className="chip">
        <input type="checkbox" checked={form.auto_create_users} onChange={(e) => set({ auto_create_users: e.target.checked })} />
        {t("idpAutoCreate")}
      </label>
      <details>
        <summary>{t("idpAdvanced")}</summary>
        <div className="f2">
          <Field id="l-classes" label={t("idpObjectClasses")}>
            <input id="l-classes" className="in ltr" dir="ltr" value={form.user_object_classes} onChange={(e) => set({ user_object_classes: e.target.value })} />
          </Field>
          {(
            [
              ["id_attribute", "idpAttrId"],
              ["username_attribute", "idpAttrUsername"],
              ["email_attribute", "idpAttrEmail"],
              ["first_name_attribute", "idpAttrFirst"],
              ["last_name_attribute", "idpAttrLast"],
              ["display_name_attribute", "idpAttrDisplay"],
            ] as const
          ).map(([key, label]) => (
            <Field key={key} id={`l-${key}`} label={t(label)}>
              <input id={`l-${key}`} className="in ltr" dir="ltr" required maxLength={100} value={form[key]} onChange={(e) => set({ [key]: e.target.value })} />
            </Field>
          ))}
        </div>
        <Field id="l-ca" label={t("idpRootCa")} hint={t("idpRootCaHint")}>
          <textarea id="l-ca" className="in ltr" dir="ltr" rows={4} placeholder="-----BEGIN CERTIFICATE-----" value={form.root_ca_pem} onChange={(e) => set({ root_ca_pem: e.target.value })} />
        </Field>
      </details>
      <div className="row">
        <span className="grow" />
        <button type="submit" className="btn pri" disabled={add.isPending}>
          {t("add")}
        </button>
      </div>
    </form>
  );
}

function AddOidc({ onAdded, callback }: { onAdded: () => void; callback: string | null }) {
  const { t } = useI18n();
  const [form, setForm] = useState<OidcForm>(EMPTY_OIDC);
  const set = (patch: Partial<OidcForm>) => setForm((f) => ({ ...f, ...patch }));
  const add = useMutation({
    mutationFn: () => api<OrgIdentityProvider>("/v1/org/identity/providers/oidc", { method: "POST", body: toOidcBody(form) }),
    onSuccess: () => {
      setForm(EMPTY_OIDC);
      onAdded();
    },
  });
  return (
    <form
      className="panel"
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate();
      }}
    >
      <h2>{t("idpAddOidc")}</h2>
      <p className="muted">{t("idpOidcHint")}</p>
      {callback && (
        <div className="row">
          <small>{t("idpRedirectUri")}</small>
          <code dir="ltr">{callback}</code>
          <CopyButton text={callback} />
        </div>
      )}
      <ErrorNote error={add.error} />
      <div className="f2">
        <Field id="o-name" label={t("name")}>
          <input id="o-name" className="in" dir="auto" required maxLength={200} placeholder="Entra ID" value={form.name} onChange={(e) => set({ name: e.target.value })} />
        </Field>
        <Field id="o-issuer" label={t("idpIssuer")}>
          <input id="o-issuer" className="in ltr" dir="ltr" type="url" required maxLength={500} placeholder="https://login.microsoftonline.com/<tenant>/v2.0" value={form.issuer} onChange={(e) => set({ issuer: e.target.value })} />
        </Field>
        <Field id="o-client" label={t("idpClientId")}>
          <input id="o-client" className="in ltr" dir="ltr" required maxLength={500} value={form.client_id} onChange={(e) => set({ client_id: e.target.value })} />
        </Field>
        <Field id="o-secret" label={t("idpClientSecret")}>
          <input id="o-secret" className="in ltr" dir="ltr" type="password" autoComplete="new-password" required value={form.client_secret} onChange={(e) => set({ client_secret: e.target.value })} />
        </Field>
        <Field id="o-scopes" label={t("idpScopes")}>
          <input id="o-scopes" className="in ltr" dir="ltr" required value={form.scopes} onChange={(e) => set({ scopes: e.target.value })} />
        </Field>
      </div>
      <label className="chip">
        <input type="checkbox" checked={form.auto_create_users} onChange={(e) => set({ auto_create_users: e.target.checked })} />
        {t("idpAutoCreate")}
      </label>
      <label className="chip">
        <input type="checkbox" checked={form.id_token_mapping} onChange={(e) => set({ id_token_mapping: e.target.checked })} />
        {t("idpIdTokenMapping")}
      </label>
      <div className="row">
        <span className="grow" />
        <button type="submit" className="btn pri" disabled={add.isPending}>
          {t("add")}
        </button>
      </div>
    </form>
  );
}

function AddSaml({ onAdded }: { onAdded: () => void }) {
  const { t } = useI18n();
  const [form, setForm] = useState<SamlForm>(EMPTY_SAML);
  const set = (patch: Partial<SamlForm>) => setForm((f) => ({ ...f, ...patch }));
  const add = useMutation({
    mutationFn: () => api<OrgIdentityProvider>("/v1/org/identity/providers/saml", { method: "POST", body: toSamlBody(form) }),
    onSuccess: () => {
      setForm(EMPTY_SAML);
      onAdded();
    },
  });
  return (
    <form
      className="panel"
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate();
      }}
    >
      <h2>{t("idpAddSaml")}</h2>
      <p className="muted">{t("idpSamlHint")}</p>
      <ErrorNote error={add.error} />
      {deniedAddress(errorText(add.error)) && <small className="bad">{t("idpCheckInternal")}</small>}
      <Field id="s-name" label={t("name")}>
        <input id="s-name" className="in" dir="auto" required maxLength={200} placeholder="ADFS" value={form.name} onChange={(e) => set({ name: e.target.value })} />
      </Field>
      <div className="row" role="radiogroup" aria-label={t("idpSamlMetadata")}>
        <label className="chip">
          <input type="radio" name="s-source" checked={form.source === "url"} onChange={() => set({ source: "url" })} />
          {t("idpSamlFromUrl")}
        </label>
        <label className="chip">
          <input type="radio" name="s-source" checked={form.source === "xml"} onChange={() => set({ source: "xml" })} />
          {t("idpSamlFromXml")}
        </label>
      </div>
      {form.source === "url" ? (
        <Field id="s-url" label={t("idpSamlMetadataUrl")} hint={t("idpSamlMetadataUrlHint")}>
          <input
            id="s-url"
            className="in ltr"
            dir="ltr"
            type="url"
            required
            maxLength={200}
            placeholder="https://adfs.example.com/FederationMetadata/2007-06/FederationMetadata.xml"
            value={form.metadata_url}
            onChange={(e) => set({ metadata_url: e.target.value })}
          />
        </Field>
      ) : (
        <Field id="s-xml" label={t("idpSamlMetadataXml")} hint={t("idpSamlMetadataXmlHint")}>
          <input
            type="file"
            accept=".xml,application/xml,text/xml,application/samlmetadata+xml"
            aria-label={t("idpSamlMetadataFile")}
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) void file.text().then((text) => set({ metadata_xml: text }));
            }}
          />
          <textarea
            id="s-xml"
            className="in ltr"
            dir="ltr"
            rows={6}
            required
            maxLength={500000}
            value={form.metadata_xml}
            onChange={(e) => set({ metadata_xml: e.target.value })}
          />
        </Field>
      )}
      <div className="f2">
        <Field id="s-binding" label={t("idpSamlBinding")}>
          <select id="s-binding" className="in" value={form.binding} onChange={(e) => set({ binding: e.target.value as SamlForm["binding"] })}>
            <option value="redirect">HTTP-Redirect</option>
            <option value="post">HTTP-POST</option>
          </select>
        </Field>
        <Field id="s-nameid" label={t("idpSamlNameId")}>
          <select
            id="s-nameid"
            className="in"
            value={form.name_id_format}
            onChange={(e) => set({ name_id_format: e.target.value as SamlForm["name_id_format"] })}
          >
            <option value="persistent">{t("idpSamlNameIdPersistent")}</option>
            <option value="email">{t("idpSamlNameIdEmail")}</option>
            <option value="transient">{t("idpSamlNameIdTransient")}</option>
          </select>
        </Field>
        {form.name_id_format === "transient" && (
          <Field id="s-transient" label={t("idpSamlTransientAttr")}>
            <input
              id="s-transient"
              className="in ltr"
              dir="ltr"
              required
              maxLength={200}
              value={form.transient_mapping_attribute}
              onChange={(e) => set({ transient_mapping_attribute: e.target.value })}
            />
          </Field>
        )}
      </div>
      <label className="chip">
        <input type="checkbox" checked={form.signed_requests} onChange={(e) => set({ signed_requests: e.target.checked })} />
        {t("idpSamlSigned")}
      </label>
      <label className="chip">
        <input type="checkbox" checked={form.auto_create_users} onChange={(e) => set({ auto_create_users: e.target.checked })} />
        {t("idpAutoCreate")}
      </label>
      <div className="row">
        <span className="grow" />
        <button type="submit" className="btn pri" disabled={add.isPending}>
          {t("add")}
        </button>
      </div>
    </form>
  );
}

function LoginSettings({ login, hasProviders }: { login: OrgLoginSettings; hasProviders: boolean }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [form, setForm] = useState(login);
  const refresh = () => client.invalidateQueries({ queryKey: KEY });
  const save = useMutation({
    mutationFn: () =>
      api<OrgLoginSettings>("/v1/org/identity/login", {
        method: "PATCH",
        body: { password_login: form.password_login, external_login: form.external_login, mfa_required: form.mfa_required },
      }),
    onSuccess: (saved) => {
      setForm(saved);
      void refresh();
    },
  });
  const reset = useMutation({
    mutationFn: () => api<OrgLoginSettings>("/v1/org/identity/login", { method: "DELETE" }),
    onSuccess: (saved) => {
      setForm(saved);
      void refresh();
    },
  });
  return (
    <form
      className="panel"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <h2>{t("idpLoginTitle")}</h2>
      <p className="muted">{login.own_settings ? t("idpLoginOwn") : t("idpLoginDefault")}</p>
      <ErrorNote error={save.error ?? reset.error} />
      <label className="chip">
        <input type="checkbox" checked={form.password_login} onChange={(e) => setForm({ ...form, password_login: e.target.checked })} />
        {t("idpPasswordLogin")}
      </label>
      {!form.password_login && <small className="muted">{t("idpPasswordOffHint")}</small>}
      <label className="chip">
        <input type="checkbox" checked={form.external_login} onChange={(e) => setForm({ ...form, external_login: e.target.checked })} />
        {t("idpExternalLogin")}
      </label>
      {!form.external_login && hasProviders && <small className="bad">{t("idpExternalOffHint")}</small>}
      <label className="chip">
        <input type="checkbox" checked={form.mfa_required} onChange={(e) => setForm({ ...form, mfa_required: e.target.checked })} />
        {t("idpMfaRequired")}
      </label>
      <div className="row">
        {save.isSuccess && !save.isPending && (
          <span className="muted" role="status">
            {t("saved")}
          </span>
        )}
        <span className="grow" />
        {login.own_settings && (
          <button
            type="button"
            className="btn"
            disabled={reset.isPending}
            onClick={() => window.confirm(t("idpConfirmReset")) && reset.mutate()}
          >
            {t("idpReset")}
          </button>
        )}
        <button type="submit" className="btn pri" disabled={save.isPending}>
          {t("save")}
        </button>
      </div>
    </form>
  );
}

export function OrgSignIn() {
  const { t } = useI18n();
  const client = useQueryClient();
  const identity = useQuery({ queryKey: KEY, queryFn: () => api<OrgIdentity>("/v1/org/identity") });
  const config = useQuery({ queryKey: ["config"], queryFn: () => loadConfig(), staleTime: Infinity, retry: 1 });
  const [adding, setAdding] = useState<"ldap" | "oidc" | "saml" | null>(null);
  const refresh = () => {
    setAdding(null);
    void client.invalidateQueries({ queryKey: KEY });
  };

  if (identity.isLoading) {
    return (
      <div className="wrap">
        <Loading />
      </div>
    );
  }
  const data = identity.data;
  const callback = config.data?.authority ? `${config.data.authority.replace(/\/$/, "")}/idps/callback` : null;
  return (
    <div className="wrap">
      <PageHead title={t("signInTitle")} sub={t("signInSub")} />
      <ErrorNote error={identity.error} onRetry={() => identity.refetch()} />
      {data && !data.configured && (
        <div className="note" role="status">
          {t("idpNotConfigured")}
        </div>
      )}
      {data?.configured && data.org && (
        <>
          <section className="panel">
            <h2>{t("idpLinkTitle")}</h2>
            <p className="muted">{t("idpLinkHint", { org: data.org.name })}</p>
            <div className="row">
              <code dir="ltr" className="grow">
                {orgSignInLink(data.org.id)}
              </code>
              <CopyButton text={orgSignInLink(data.org.id)} />
            </div>
          </section>

          <section className="panel">
            <h2>{t("idpProvidersTitle")}</h2>
            {(data.providers ?? []).length === 0 ? (
              <p className="empty">{t("idpNone")}</p>
            ) : (
              <ul className="list">
                {(data.providers ?? []).map((p) => (
                  <ProviderRow key={p.id} provider={p} onChanged={refresh} />
                ))}
              </ul>
            )}
            {(data.shared_providers ?? []).length > 0 && (
              <>
                <p className="muted">{t("idpShared")}</p>
                <ul className="list">
                  {(data.shared_providers ?? []).map((p) => (
                    <li className="item" key={p.id}>
                      <div className="t">
                        <span>
                          {p.name} <span className="badge mut">{p.kind}</span>
                        </span>
                      </div>
                    </li>
                  ))}
                </ul>
              </>
            )}
            <div className="row">
              <button type="button" className={`btn${adding === "ldap" ? " pri" : ""}`} onClick={() => setAdding(adding === "ldap" ? null : "ldap")}>
                {t("idpAddLdap")}
              </button>
              <button type="button" className={`btn${adding === "oidc" ? " pri" : ""}`} onClick={() => setAdding(adding === "oidc" ? null : "oidc")}>
                {t("idpAddOidc")}
              </button>
              <button type="button" className={`btn${adding === "saml" ? " pri" : ""}`} onClick={() => setAdding(adding === "saml" ? null : "saml")}>
                {t("idpAddSaml")}
              </button>
            </div>
          </section>
          {adding === "ldap" && <AddLdap onAdded={refresh} />}
          {adding === "oidc" && <AddOidc onAdded={refresh} callback={callback} />}
          {adding === "saml" && <AddSaml onAdded={refresh} />}

          {data.login && (
            <LoginSettings
              key={JSON.stringify(data.login)}
              login={data.login}
              hasProviders={(data.providers ?? []).length > 0}
            />
          )}
        </>
      )}
    </div>
  );
}
