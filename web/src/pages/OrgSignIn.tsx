// Sign-in: how people of this organization sign in (/v1/org/identity,
// app/api/routers/org_identity.py). An org admin connects the
// organization's own directory (LDAP / Active Directory), OIDC or SAML
// provider through a guided panel (ConnectProvider.tsx), tries it with a
// real sign-in (the provider sends the browser back here with
// ?idp_test=<id>&id=…&token=…, or &error=…), shares the "sign in as this
// organization" link, and can turn password sign-in off once the
// directory works. Secrets (the bind password, the client secret) are
// sent once and never shown again.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { loadConfig, orgSignInLink } from "../lib/auth";
import { useI18n } from "../lib/i18n";
import type {
  OidcCheckResult,
  OrgIdentity,
  OrgIdentityProvider,
  OrgLoginSettings,
  SignInTestResult,
} from "../lib/types";
import { CopyButton } from "./CopyButton";
import { ErrorNote, Loading, PageHead } from "./common";
import { ConnectProvider, LdapTry, ProviderCards, TrySignIn } from "./ConnectProvider";
import { deniedAddress } from "./IdpForms";
import { failureHint, presetName, say } from "./idpGuides";
import type { ProviderKey } from "./idpGuides";

export { EMPTY_LDAP, EMPTY_OIDC, EMPTY_SAML, lines, toLdapBody, toOidcBody, toSamlBody } from "./IdpForms";
export type { LdapForm, OidcForm, SamlForm } from "./IdpForms";

const KEY = ["org-identity"];

const KIND_LABELS = { ldap: "idpLdap", oidc: "idpOidc", saml: "idpSaml" } as const;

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
  const path = `/v1/org/identity/providers/${encodeURIComponent(provider.id)}`;
  const oidcCheck = useMutation({ mutationFn: () => api<OidcCheckResult>(`${path}/test`, { method: "POST" }) });
  const remove = useMutation({ mutationFn: () => api<void>(path, { method: "DELETE" }), onSuccess: onChanged });
  const isLdap = provider.kind === "ldap";
  const d = provider.details as Record<string, unknown>;
  const spEntityId = provider.kind === "saml" ? String(d.sp_entity_id ?? "") : "";
  const spAcs = provider.kind === "saml" ? String(d.sp_acs_url ?? "") : "";
  const preset = presetName(d.preset);
  return (
    <li className="item">
      <div className="t">
        <span>
          {provider.name} <span className="badge">{provider.kind in KIND_LABELS ? t(KIND_LABELS[provider.kind as keyof typeof KIND_LABELS]) : provider.kind}</span>
          {preset && <span className="badge mut"> {preset}</span>}
          {!provider.on_login_page && <span className="badge need"> {t("idpNotOnPage")}</span>}
        </span>
        <small className="ltr" dir="ltr">
          {providerSummary(provider)}
        </small>
        <small>{provider.auto_create_users ? t("idpAutoCreateOn") : t("idpAutoCreateOff")}</small>
        {isLdap && d.id_attribute_binary === true && (
          <small className="bad">{t("idpBinaryId", { attr: String(d.id_attribute ?? "") })}</small>
        )}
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
        <ErrorNote error={remove.error ?? oidcCheck.error} />
        {isLdap && testing && <LdapTry provider={provider} />}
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
          <>
            <TrySignIn provider={provider} />
            <button type="button" className="btn sm" disabled={oidcCheck.isPending} onClick={() => oidcCheck.mutate()}>
              {t("idpCheckQuick")}
            </button>
          </>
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

/** The result of a test sign-in, when the provider has sent the browser
 * back here. The sign-in's id and token leave the address at once. */
function SignInTestOutcome({ providers }: { providers: OrgIdentityProvider[] }) {
  const { lang, t } = useI18n();
  const [params, setParams] = useSearchParams();
  const [seen] = useState(() => ({
    idp: params.get("idp_test"),
    intent: params.get("id"),
    token: params.get("token"),
    error: params.get("error_description") || params.get("error"),
  }));
  const [open, setOpen] = useState(Boolean(seen.idp));
  const read = useMutation({
    mutationFn: () =>
      api<SignInTestResult>(`/v1/org/identity/providers/${encodeURIComponent(seen.idp ?? "")}/sign-in-test/result`, {
        method: "POST",
        body: { intent_id: seen.intent, token: seen.token },
      }),
  });
  const started = useRef(false);
  useEffect(() => {
    if (!seen.idp || started.current) return;
    started.current = true;
    setParams({}, { replace: true });
    if (!seen.error && seen.intent && seen.token) read.mutate();
  }, [seen, setParams, read]);
  if (!open || !seen.idp) return null;
  const name = providers.find((p) => p.id === seen.idp)?.name ?? "";
  const result = read.data;
  const reason = seen.error ?? (result && !result.ok ? result.reason ?? "" : null) ?? (read.error ? String((read.error as Error).message) : null);
  const hint = reason ? failureHint(reason) : null;
  return (
    <section className="panel" aria-live="polite">
      <div className="row">
        <h2 className="grow">
          {read.isPending
            ? t("idpTestReading")
            : reason !== null
              ? t("idpTestFailTitle", { name })
              : result?.ok
                ? t("idpTestOkTitle", { name })
                : t("idpTestReading")}
        </h2>
        <button type="button" className="btn sm" onClick={() => setOpen(false)} aria-label={t("close")}>
          ✕
        </button>
      </div>
      {reason !== null && (
        <div className="note bad" role="alert">
          <span className="grow">
            {reason || t("idpTestNoReason")}
            {hint && (
              <>
                <br />
                <strong>{say(lang, hint)}</strong>
              </>
            )}
            {deniedAddress(reason) ? ` ${t("idpCheckInternal")}` : ""}
          </span>
        </div>
      )}
      {result?.ok && (
        <>
          <div className="note good" role="status">
            <span className="grow">
              {t("idpTestSaw", { name: result.display_name || result.username || "-", email: result.email || "-" })}{" "}
              {result.existing_user ? t("idpTestExisting") : t("idpTestNew")}
            </span>
          </div>
          {result.missing.includes("email") && (
            <p>
              <small className="bad">{t("idpTestMissingEmail")}</small>
            </p>
          )}
          {result.missing.includes("name") && <p className="muted">{t("idpTestMissingName")}</p>}
        </>
      )}
    </section>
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
  const [adding, setAdding] = useState<ProviderKey | null>(null);
  const refresh = () => void client.invalidateQueries({ queryKey: KEY });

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
          <SignInTestOutcome providers={data.providers ?? []} />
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
          </section>

          <section className="panel">
            <h2>{t("idpConnectTitle")}</h2>
            <p className="muted">{t("idpConnectSub")}</p>
            <ProviderCards onPick={setAdding} />
          </section>
          {adding && (
            <ConnectProvider
              providerKey={adding}
              callback={callback ?? "https://auth.<domain>/idps/callback"}
              onAdded={() => void client.invalidateQueries({ queryKey: KEY })}
              onClose={() => setAdding(null)}
            />
          )}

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
