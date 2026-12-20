// Connecting an organization's sign-in provider, guided: a card for each
// kind (Entra ID, Google Workspace, Okta, Keycloak, AD FS, Active
// Directory, OpenLDAP, any other OIDC or SAML provider) opens a panel with
// the exact steps at the provider and the values to copy, a short form
// for the few values to bring back, and then a real test sign-in. The
// steps and the forms' bodies are in idpGuides.ts; the full forms of each
// protocol stay one click away (IdpForms.tsx).
import { useMutation } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { LdapTestResult, OrgIdentityProvider, SignInTestStart } from "../lib/types";
import { AddLdap, AddOidc, AddSaml, Field, deniedAddress, errorText } from "./IdpForms";
import { LOGOS } from "./idpLogos";
import { GUIDES, domainToBaseDn, entraProblems, guideFor, parseEntraOutput, say, toRequest } from "./idpGuides";
import type { Guide, GuideContext, ProviderKey, Step } from "./idpGuides";
import { CopyValue, Overlay, Strong } from "./Overlay";
import { ErrorNote } from "./common";

/** Where the browser goes for a test sign-in; replaced in tests. */
export const browser = {
  assign(url: string) {
    window.location.assign(url);
  },
  post(url: string, fields: Record<string, string>) {
    const form = document.createElement("form");
    form.method = "POST";
    form.action = url;
    for (const [name, value] of Object.entries(fields)) {
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = name;
      input.value = value;
      form.appendChild(input);
    }
    document.body.appendChild(form);
    form.submit();
  },
};

const MARK: Record<ProviderKey, string> = {
  entra: "En",
  google: "G",
  okta: "Ok",
  keycloak: "Kc",
  adfs: "FS",
  ad: "AD",
  openldap: "L",
  oidc: "ID",
  saml: "SA",
};

/** The provider's logo where there is one (idpLogos.ts), else letters. */
export function ProviderMark({ providerKey }: { providerKey: ProviderKey }) {
  const logo = LOGOS[providerKey];
  if (!logo) {
    return (
      <span className="lg" aria-hidden="true">
        {MARK[providerKey]}
      </span>
    );
  }
  return (
    <span className="lg logo" aria-hidden="true">
      <svg viewBox="0 0 24 24" focusable="false">
        <path d={logo.d} fill={logo.color} />
      </svg>
    </span>
  );
}

export function ProviderCards({ onPick }: { onPick: (key: ProviderKey) => void }) {
  const { lang } = useI18n();
  return (
    <div className="pcards">
      {GUIDES.map((g) => (
        <button key={g.key} type="button" className="pcard" onClick={() => onPick(g.key)}>
          <ProviderMark providerKey={g.key} />
          <span className="grow">
            <strong>{g.name}</strong> <span className="badge mut">{g.protocol.toUpperCase()}</span>
            <small>{say(lang, g.blurb)}</small>
          </span>
        </button>
      ))}
    </div>
  );
}

function StepList({ steps, ctx }: { steps: Step[]; ctx: GuideContext }) {
  const { lang, t } = useI18n();
  const vars = Object.fromEntries(Object.entries(ctx.values).map(([k, v]) => [k, v || "…"]));
  return (
    <ol className="steps">
      {steps.map((step, i) => {
        const copy = step.copy?.(ctx);
        return (
          <li key={i}>
            <p>
              <Strong text={say(lang, step.text, vars)} />
            </p>
            {copy ? <CopyValue value={copy} block={step.block} /> : null}
            {step.link && (
              <a className="btn sm" href={step.link.href(ctx)} target="_blank" rel="noopener noreferrer" title={t("idpOpenLink")}>
                {say(lang, step.link.label)} ↗
              </a>
            )}
          </li>
        );
      })}
    </ol>
  );
}

/** A real sign-in through an OIDC or SAML provider: the browser goes to
 * the provider and comes back to the Sign-in page with the result. */
export function TrySignIn({ provider, primary }: { provider: OrgIdentityProvider; primary?: boolean }) {
  const { t } = useI18n();
  const start = useMutation({
    mutationFn: () =>
      api<SignInTestStart>(`/v1/org/identity/providers/${encodeURIComponent(provider.id)}/sign-in-test`, { method: "POST" }),
    onSuccess: (started) => {
      if (started.ok && started.auth_url) browser.assign(started.auth_url);
      else if (started.ok && started.form_url) browser.post(started.form_url, started.form_fields ?? {});
    },
  });
  const failed = start.data && !start.data.ok ? start.data.reason ?? "" : null;
  return (
    <>
      <button type="button" className={`btn sm${primary ? " pri" : ""}`} disabled={start.isPending} onClick={() => start.mutate()}>
        {t("idpTryRun")}
      </button>
      <ErrorNote error={start.error} />
      {failed !== null && (
        <small role="status" className="bad">
          {t("checkFail", { error: failed })}
          {deniedAddress(failed) ? ` ${t("idpCheckInternal")}` : ""}
        </small>
      )}
    </>
  );
}

/** Tries a directory with one person's user name and password. */
export function LdapTry({ provider }: { provider: OrgIdentityProvider }) {
  const { t } = useI18n();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const test = useMutation({
    mutationFn: () =>
      api<LdapTestResult>(`/v1/org/identity/providers/${encodeURIComponent(provider.id)}/test`, {
        method: "POST",
        body: { username, password },
      }),
    onSettled: () => setPassword(""),
  });
  const result = test.data;
  return (
    <>
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          test.mutate();
        }}
      >
        <input aria-label={t("idpTestUser")} placeholder={t("idpTestUser")} className="in ltr" dir="ltr" autoComplete="off" required maxLength={200} value={username} onChange={(e) => setUsername(e.target.value)} />
        <input aria-label={t("idpTestPassword")} placeholder={t("idpTestPassword")} className="in ltr" dir="ltr" type="password" autoComplete="off" required value={password} onChange={(e) => setPassword(e.target.value)} />
        <button type="submit" className="btn sm pri" disabled={test.isPending}>
          {t("idpTestRun")}
        </button>
      </form>
      <ErrorNote error={test.error} />
      {result && (
        <small role="status" className={result.ok ? "" : "bad"}>
          {result.ok
            ? t("idpTestOk", { name: result.display_name || result.username || "", email: result.email || "-" }) +
              (result.existing_user ? ` ${t("idpTestExisting")}` : ` ${t("idpTestNew")}`)
            : t("checkFail", { error: result.reason ?? "" })}
        </small>
      )}
    </>
  );
}

function initialValues(guide: Guide): Record<string, string> {
  const values: Record<string, string> = { auto_create_users: "true" };
  for (const field of guide.fields ?? []) values[field.key] = field.initial ?? "";
  return values;
}

function GuidedForm({ guide, callback, onAdded }: { guide: Guide; callback: string; onAdded: (p: OrgIdentityProvider) => void }) {
  const { lang, t } = useI18n();
  const [values, setValues] = useState(() => initialValues(guide));
  // Fields the admin changed by hand aren't filled in from others again.
  const [touched, setTouched] = useState<Set<string>>(new Set());
  const [pasted, setPasted] = useState<"good" | "bad" | null>(null);
  const set = (key: string, value: string) => {
    setTouched((s) => new Set(s).add(key));
    setValues((v) => {
      const next = { ...v, [key]: value };
      if (guide.key === "ad" && key === "domain") {
        const domain = value.trim();
        const derived: Record<string, string> = {
          servers: domain ? `ldaps://${domain}:636` : "",
          base_dn: domainToBaseDn(domain),
          bind_dn: domain ? `svc-swarmforge@${domain}` : "",
        };
        for (const [k, d] of Object.entries(derived)) if (!touched.has(k)) next[k] = d;
      }
      return next;
    });
  };
  const problems = guide.key === "entra" ? entraProblems(values) : [];
  const ctx: GuideContext = { callback, values };
  const add = useMutation({
    mutationFn: () => {
      const { path, body } = toRequest(guide.key, values);
      return api<OrgIdentityProvider>(path, { method: "POST", body });
    },
    onSuccess: onAdded,
  });
  const fields = guide.fields ?? [];
  const missing = fields.some((f) => !f.optional && !(values[f.key] ?? "").trim());
  const manual = <StepList steps={guide.steps} ctx={ctx} />;
  const quick = guide.quick && (
    <section className="sect">
      <h3>{say(lang, guide.quick.title)}</h3>
      <StepList steps={guide.quick.steps} ctx={ctx} />
      {guide.quick.paste && (
        <Field id="g-paste" label={say(lang, guide.quick.paste.label)} hint={say(lang, guide.quick.paste.hint)}>
          <textarea
            id="g-paste"
            className="in ltr"
            dir="ltr"
            rows={4}
            onChange={(e) => {
              const found = parseEntraOutput(e.target.value);
              setPasted(e.target.value.trim() ? (found ? "good" : "bad") : null);
              if (found) setValues((v) => ({ ...v, ...found }));
            }}
          />
        </Field>
      )}
      {pasted === "good" && (
        <small role="status" className="good">
          {t("idpPasteGood")}
        </small>
      )}
      {pasted === "bad" && (
        <small role="status" className="bad">
          {t("idpPasteBad")}
        </small>
      )}
    </section>
  );
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate();
      }}
    >
      {guide.quick?.paste ? (
        <>
          {quick}
          <details className="sect">
            <summary>{t("idpByHand")}</summary>
            {manual}
          </details>
        </>
      ) : (
        <>
          <section className="sect">
            <h3>{t("idpStepsTitle")}</h3>
            {manual}
          </section>
          {quick}
        </>
      )}
      <section className="sect">
        <h3>{t("idpValuesTitle")}</h3>
        <ErrorNote error={add.error} />
        {deniedAddress(errorText(add.error)) && <small className="bad">{t("idpCheckInternal")}</small>}
        <div className="f2">
          {fields.map((f) => {
            const id = `g-${f.key}`;
            const problem = problems.find(([k]) => k === f.key);
            const common = {
              id,
              className: `in${f.ltr ? " ltr" : ""}`,
              dir: f.ltr ? "ltr" : "auto",
              required: !f.optional,
              placeholder: f.placeholder,
              value: values[f.key] ?? "",
              "aria-invalid": problem ? true : undefined,
              "aria-describedby": problem ? `${id}-p` : undefined,
            } as const;
            return (
              <Field key={f.key} id={id} label={say(lang, f.label)} hint={f.hint ? say(lang, f.hint) : undefined}>
                {f.multiline ? (
                  <textarea {...common} rows={f.key === "root_ca_pem" ? 4 : 2} onChange={(e) => set(f.key, e.target.value)} />
                ) : (
                  <input
                    {...common}
                    type={f.secret ? "password" : "text"}
                    autoComplete={f.secret ? "new-password" : "off"}
                    maxLength={f.secret ? 2000 : 500}
                    onChange={(e) => set(f.key, e.target.value)}
                  />
                )}
                {problem && (
                  <small id={`${id}-p`} className="bad">
                    {say(lang, problem[1])}
                  </small>
                )}
              </Field>
            );
          })}
        </div>
        <label className="chip">
          <input
            type="checkbox"
            checked={values.auto_create_users !== "false"}
            onChange={(e) => setValues((v) => ({ ...v, auto_create_users: String(e.target.checked) }))}
          />
          {t("idpAutoCreate")}
        </label>
      </section>
      <div className="row">
        <span className="grow" />
        <button type="submit" className="btn pri" disabled={add.isPending || missing || problems.length > 0}>
          {t("idpConnect")}
        </button>
      </div>
    </form>
  );
}

function FullForm({ guide, callback, onAdded }: { guide: Guide; callback: string; onAdded: (p: OrgIdentityProvider) => void }) {
  if (guide.protocol === "ldap") {
    return <AddLdap bare onAdded={onAdded} initial={guide.key === "openldap" ? { user_filters: "uid, mail", user_object_classes: "inetOrgPerson" } : undefined} />;
  }
  if (guide.protocol === "saml") return <AddSaml bare onAdded={onAdded} />;
  return <AddOidc bare onAdded={onAdded} callback={callback} />;
}

function AfterConnect({ guide, provider, callback, onDone }: { guide: Guide; provider: OrgIdentityProvider; callback: string; onDone: () => void }) {
  const { t } = useI18n();
  const d = provider.details as Record<string, unknown>;
  const ctx: GuideContext = {
    callback,
    values: {
      sp_entity_id: String(d.sp_entity_id ?? ""),
      sp_acs_url: String(d.sp_acs_url ?? ""),
      // Zitadel serves its service-provider metadata at the entity id.
      sp_metadata: String(d.sp_entity_id ?? ""),
    },
  };
  // A guided SAML card has its own steps; any SAML provider needs these two.
  const after = guide.after ?? (provider.kind === "saml" ? guideFor("saml").after : undefined);
  return (
    <>
      <div className="note good" role="status">
        {t("idpConnected", { name: provider.name })}
      </div>
      {after && ctx.values.sp_entity_id && (
        <section className="sect">
          <h3>{t("idpThenAtProvider")}</h3>
          <StepList steps={after} ctx={ctx} />
        </section>
      )}
      <section className="sect">
        <h3>{t("idpTryTitle")}</h3>
        {provider.kind === "ldap" ? (
          <>
            <p className="muted">{t("idpTryLdapHint")}</p>
            <LdapTry provider={provider} />
          </>
        ) : (
          <>
            <p className="muted">{t("idpTryHint")}</p>
            <div className="row">
              <TrySignIn provider={provider} primary />
            </div>
          </>
        )}
        {provider.kind === "oidc" && <p className="muted">{t("idpSecretExpires")}</p>}
      </section>
      <div className="row">
        <span className="grow" />
        <button type="button" className="btn" onClick={onDone}>
          {t("idpDone")}
        </button>
      </div>
    </>
  );
}

export function ConnectProvider({
  providerKey,
  callback,
  onAdded,
  onClose,
}: {
  providerKey: ProviderKey;
  callback: string;
  onAdded: () => void;
  onClose: () => void;
}) {
  const { lang, t } = useI18n();
  const guide = useMemo(() => guideFor(providerKey), [providerKey]);
  const [full, setFull] = useState(guide.fields === null);
  const [added, setAdded] = useState<OrgIdentityProvider | null>(null);
  const done = (provider: OrgIdentityProvider) => {
    setAdded(provider);
    onAdded();
  };
  return (
    <Overlay
      title={
        <span className="row">
          <ProviderMark providerKey={guide.key} />
          {t("idpConnectWith", { name: guide.name })}
        </span>
      }
      sub={say(lang, guide.blurb)}
      onClose={onClose}
    >
      {added ? (
        <AfterConnect guide={guide} provider={added} callback={callback} onDone={onClose} />
      ) : (
        <>
          <div className="note">
            <span>
              <strong>{t("idpYouNeed")}: </strong>
              {say(lang, guide.needs)}
            </span>
          </div>
          {full ? (
            <>
              {guide.fields === null && (
                <section className="sect">
                  <h3>{t("idpStepsTitle")}</h3>
                  <StepList steps={guide.steps} ctx={{ callback, values: {} }} />
                </section>
              )}
              <FullForm guide={guide} callback={callback} onAdded={done} />
            </>
          ) : (
            <GuidedForm guide={guide} callback={callback} onAdded={done} />
          )}
          {guide.fields !== null && (
            <button type="button" className="link" onClick={() => setFull((v) => !v)}>
              {full ? t("idpGuidedForm") : t("idpFullForm")}
            </button>
          )}
        </>
      )}
    </Overlay>
  );
}
