// The full forms for an organization's own directory (LDAP), OIDC and
// SAML providers (/v1/org/identity/providers/*). Shown in the guided
// "connect" overlay (ConnectProvider.tsx) for "other" providers and behind
// "the full form" for the guided ones. Secrets are sent once and never
// shown again.
import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { OrgIdentityProvider } from "../lib/types";
import { CopyButton } from "./CopyButton";
import { ErrorNote } from "./common";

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
  id_attribute: "sAMAccountName",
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
export function deniedAddress(text: string | null | undefined): boolean {
  return /address is denied/.test(text ?? "");
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : "";
}

export function Field({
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

export function AddLdap({ onAdded, bare, initial }: { onAdded: (p: OrgIdentityProvider) => void; bare?: boolean; initial?: Partial<LdapForm> }) {
  const { t } = useI18n();
  const [form, setForm] = useState<LdapForm>({ ...EMPTY_LDAP, ...initial });
  const set = (patch: Partial<LdapForm>) => setForm((f) => ({ ...f, ...patch }));
  const add = useMutation({
    mutationFn: () => api<OrgIdentityProvider>("/v1/org/identity/providers/ldap", { method: "POST", body: toLdapBody(form) }),
    onSuccess: (added) => {
      setForm(EMPTY_LDAP);
      onAdded(added);
    },
  });
  return (
    <form
      className={bare ? "" : "panel"}
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate();
      }}
    >
      {!bare && <h2>{t("idpAddLdap")}</h2>}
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
            <Field key={key} id={`l-${key}`} label={t(label)} hint={key === "id_attribute" ? t("idpAttrIdHint") : undefined}>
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

export function AddOidc({ onAdded, callback, bare, initial }: { onAdded: (p: OrgIdentityProvider) => void; callback: string | null; bare?: boolean; initial?: Partial<OidcForm> }) {
  const { t } = useI18n();
  const [form, setForm] = useState<OidcForm>({ ...EMPTY_OIDC, ...initial });
  const set = (patch: Partial<OidcForm>) => setForm((f) => ({ ...f, ...patch }));
  const add = useMutation({
    mutationFn: () => api<OrgIdentityProvider>("/v1/org/identity/providers/oidc", { method: "POST", body: toOidcBody(form) }),
    onSuccess: (added) => {
      setForm(EMPTY_OIDC);
      onAdded(added);
    },
  });
  return (
    <form
      className={bare ? "" : "panel"}
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate();
      }}
    >
      {!bare && <h2>{t("idpAddOidc")}</h2>}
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

export function AddSaml({ onAdded, bare, initial }: { onAdded: (p: OrgIdentityProvider) => void; bare?: boolean; initial?: Partial<SamlForm> }) {
  const { t } = useI18n();
  const [form, setForm] = useState<SamlForm>({ ...EMPTY_SAML, ...initial });
  const set = (patch: Partial<SamlForm>) => setForm((f) => ({ ...f, ...patch }));
  const add = useMutation({
    mutationFn: () => api<OrgIdentityProvider>("/v1/org/identity/providers/saml", { method: "POST", body: toSamlBody(form) }),
    onSuccess: (added) => {
      setForm(EMPTY_SAML);
      onAdded(added);
    },
  });
  return (
    <form
      className={bare ? "" : "panel"}
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate();
      }}
    >
      {!bare && <h2>{t("idpAddSaml")}</h2>}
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

