// /app/system/integrations: everything this installation connects to, in
// one place. First the services people connect for themselves (Slack,
// Atlassian Confluence): the platform's own app for each, set here with a
// guide instead of environment variables, and a switch that turns one off
// for everyone. Then the platform's own parts (sign-in, Temporal,
// monitoring, mail), each with its state and the page that manages it.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { ErrorNote, Loading } from "../pages/common";
import { CopyValue, Overlay, Strong } from "../pages/Overlay";
import { Icon } from "../shell/icons";
import type { IconName } from "../shell/icons";
import { EmptyState, HealthBadge, SysHead } from "./common";
import type { AdminOverview, HealthStatus, IntegrationAddress, IntegrationApp } from "./types";

const GUIDES: Record<string, { console: string; steps: Key[] }> = {
  slack: {
    console: "https://api.slack.com/apps",
    steps: ["intSlack1", "intSlack2", "intSlack3", "intSlack4", "intSlack5", "intSlack6"],
  },
  confluence: {
    console: "https://developer.atlassian.com/console/myapps/",
    steps: ["intAtl1", "intAtl2", "intAtl2b", "intAtl3", "intAtl4", "intAtl5"],
  },
  bitbucket: {
    console: "https://bitbucket.org/account/workspaces/",
    steps: ["intBb1", "intBb2", "intBb3", "intBb4"],
  },
  microsoft365: {
    console: "https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade",
    steps: ["intMs1", "intMs2", "intMs3", "intMs4", "intMsConsent"],
  },
};

const LOGO: Record<string, string> = { slack: "S", confluence: "A", bitbucket: "B", microsoft365: "M" };

function stateOf(app: IntegrationApp): { cls: string; label: Key } {
  if (!app.enabled) return { cls: "mut", label: "intStateOff" };
  if (app.available) return { cls: "ok", label: "intStateOn" };
  return { cls: "part", label: "intStateNotSet" };
}

function SetupDialog({ app, onClose }: { app: IntegrationApp; onClose: () => void }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const guide = GUIDES[app.provider];
  const [clientId, setClientId] = useState(app.source === "admin" ? (app.client_id ?? "") : "");
  const [secret, setSecret] = useState("");
  const [signing, setSigning] = useState("");
  const [enabled, setEnabled] = useState(app.enabled);
  const [products, setProducts] = useState<string[]>(app.products ?? []);
  const save = useMutation({
    mutationFn: () =>
      api<IntegrationApp>(`/v1/admin/integrations/${app.provider}`, {
        method: "PUT",
        body: {
          enabled,
          client_id: clientId.trim() || null,
          ...(secret.trim() ? { client_secret: secret.trim() } : {}),
          ...(app.uses_signing_secret && signing.trim() ? { signing_secret: signing.trim() } : {}),
          ...(app.product_choices ? { products } : {}),
        },
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["admin-integrations"] });
      onClose();
    },
  });
  return (
    <Overlay title={t("intSetupTitle", { name: app.display_name })} sub={t("intSetupSub")} onClose={onClose}>
      {app.create_app_url && (
        <section className="quick" aria-labelledby="quick-title">
          <h3 id="quick-title">{t("intQuickTitle")}</h3>
          <p>
            <Strong text={t("intQuickSlack", { events: app.public_address && app.events_url ? t("intQuickSlackEvents") : "" })} />
          </p>
          <a className="btn pri" href={app.create_app_url} target="_blank" rel="noreferrer">
            <Icon name="external" />
            {t("intQuickSlackOpen")}
          </a>
          {app.public_address === false && <p className="hint">{t("intQuickPrivate")}</p>}
          {app.manifest && (
            <details>
              <summary>{t("intManifest")}</summary>
              <CopyValue value={JSON.stringify(app.manifest, null, 2)} />
            </details>
          )}
        </section>
      )}
      {guide && (
        <details open={!app.create_app_url}>
          <summary>{t("intStepByStep")}</summary>
          <ol className="stepsx">
            {guide.steps.map((key) => (
              <li key={key}>
                <Strong text={t(key)} />
                {key === "intMs1" && app.setup_script ? <CopyValue value={app.setup_script} block /> : null}
                {key === "intMs2" && (
                  <>
                    <CopyValue value={app.redirect_uri} />
                    {(app.extra_redirect_uris ?? []).map((uri) => (
                      <CopyValue key={uri} value={uri} />
                    ))}
                  </>
                )}
                {key === "intMs3" && <CopyValue value={app.scopes.join(" ")} />}
                {key === "intSlack1" || key === "intAtl1" || key === "intBb1" || key === "intMs2" ? (
                  <div>
                    <a className="lk" href={guide.console} target="_blank" rel="noreferrer">
                      {guide.console} ↗
                    </a>
                  </div>
                ) : null}
                {(key === "intSlack2" || key === "intAtl3" || key === "intBb2") && <CopyValue value={app.redirect_uri} />}
                {key === "intSlack3" || key === "intAtl2" || key === "intBb3" ? <CopyValue value={app.scopes.join(app.provider === "slack" ? "," : " ")} /> : null}
                {key === "intSlack4" && app.events_url && <CopyValue value={app.events_url} />}
              </li>
            ))}
          </ol>
        </details>
      )}
      <form
        className="mailform"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        {app.product_choices && (
          <fieldset className="field">
            <legend>{t("intProducts")}</legend>
            <div className="chips">
              {app.product_choices.map((choice) => (
                <label key={choice.id} className="chip">
                  <input
                    type="checkbox"
                    checked={products.includes(choice.id)}
                    onChange={(e) => setProducts(e.target.checked ? [...products, choice.id] : products.filter((p) => p !== choice.id))}
                  />
                  {choice.name}
                </label>
              ))}
            </div>
            <p className="hint">{t("intProductsHint")}</p>
          </fieldset>
        )}
        <div className="field">
          <label htmlFor="int-id">{t("intClientId")}</label>
          <input id="int-id" className="in ltr" dir="ltr" autoComplete="off" value={clientId} onChange={(e) => setClientId(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="int-secret">{t("intClientSecret")}</label>
          <input id="int-secret" className="in ltr" dir="ltr" type="password" autoComplete="new-password" value={secret} onChange={(e) => setSecret(e.target.value)} />
          {app.has_client_secret && <p className="hint">{t("intSecretKept")}</p>}
        </div>
        {app.uses_signing_secret && (
          <div className="field">
            <label htmlFor="int-sign">{t("intSigningSecret")}</label>
            <input id="int-sign" className="in ltr" dir="ltr" type="password" autoComplete="new-password" value={signing} onChange={(e) => setSigning(e.target.value)} />
            <p className="hint">{app.has_signing_secret ? t("intSecretKept") : t("intSigningHint")}</p>
          </div>
        )}
        <label className="row">
          <input type="checkbox" className="switch" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
          <span>{t("intEnabled")}</span>
        </label>
        <ErrorNote error={save.error} />
        <div className="row">
          <button className="btn pri" disabled={save.isPending}>
            {t("intSave")}
          </button>
          <button type="button" className="btn" onClick={onClose}>
            {t("cancel")}
          </button>
        </div>
      </form>
    </Overlay>
  );
}

function AppCard({ app }: { app: IntegrationApp }) {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const state = stateOf(app);
  const toggle = useMutation({
    mutationFn: (enabled: boolean) =>
      api<IntegrationApp>(`/v1/admin/integrations/${app.provider}`, {
        method: "PUT",
        body: { enabled, client_id: app.source === "admin" ? app.client_id : null },
      }),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["admin-integrations"] }),
  });
  const reset = useMutation({
    mutationFn: () => api<IntegrationApp>(`/v1/admin/integrations/${app.provider}`, { method: "DELETE" }),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["admin-integrations"] }),
  });
  return (
    <article className="panel app-card" aria-labelledby={`app-${app.provider}`}>
      <div className="top">
        <span className={`app-logo ${app.provider}`} aria-hidden="true">
          {LOGO[app.provider] ?? app.display_name.slice(0, 1)}
        </span>
        <div className="grow">
          <h2 id={`app-${app.provider}`}>{app.display_name}</h2>
          <small className="muted">{t(`intSource_${app.source}` as Key)}</small>
        </div>
        <span className={`badge ${state.cls}`}>
          <span className="dot" aria-hidden="true" />
          {t(state.label)}
        </span>
      </div>
      <p className="muted">{t(`intAbout_${app.provider}` as Key)}</p>
      <dl className="facts grid2">
        <dt>{t("intClientId")}</dt>
        <dd className="ltr">{app.client_id || "–"}</dd>
        <dt>{t("intPeople")}</dt>
        <dd className="num">{app.connected_users}</dd>
        {app.updated_at && (
          <>
            <dt>{t("intChanged")}</dt>
            <dd>{relative(app.updated_at)}</dd>
          </>
        )}
      </dl>
      <div className="tools" aria-label={t("intTools")}>
        {app.tools.map((tool) => (
          <code key={tool} className="ltr">
            {tool}
          </code>
        ))}
      </div>
      <ErrorNote error={toggle.error ?? reset.error} />
      <div className="foot">
        <button className="btn pri" onClick={() => setOpen(true)}>
          <Icon name="gear" />
          {app.source === "none" ? t("intSetUp") : t("intEdit")}
        </button>
        <label className="row" style={{ gap: 8 }}>
          <input
            type="checkbox"
            className="switch"
            checked={app.enabled}
            disabled={toggle.isPending}
            aria-label={t("intEnabled")}
            onChange={(e) => toggle.mutate(e.target.checked)}
          />
          <span className="muted small" style={{ margin: 0 }}>
            {t("intEnabledShort")}
          </span>
        </label>
        {app.source === "admin" && (
          <button className="btn sm" disabled={reset.isPending} onClick={() => window.confirm(t("intResetConfirm")) && reset.mutate()}>
            {t("intReset")}
          </button>
        )}
      </div>
      {open && <SetupDialog app={app} onClose={() => setOpen(false)} />}
    </article>
  );
}

function originOf(url: string): string {
  try {
    return new URL(url).origin;
  } catch {
    return url;
  }
}

/** The system's own address: Slack's and Confluence's redirect addresses
 * hang on it, and so does where people come back to after connecting. */
function AddressPanel() {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const address = useQuery({
    queryKey: ["admin-integrations-address"],
    queryFn: () => api<IntegrationAddress>("/v1/admin/integrations/address"),
  });
  const [base, setBase] = useState<string | null>(null);
  const [returns, setReturns] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const save = useMutation({
    mutationFn: (body: { public_base_url: string | null; return_origins: string[] }) =>
      api<IntegrationAddress>("/v1/admin/integrations/address", { method: "PUT", body }),
    onSuccess: (data) => {
      client.setQueryData(["admin-integrations-address"], data);
      void client.invalidateQueries({ queryKey: ["admin-integrations"] });
      void client.invalidateQueries({ queryKey: ["admin-overview"] });
      setBase(null);
      setReturns(null);
      setSaved(true);
    },
  });
  if (address.isLoading) return <Loading />;
  if (!address.data) return <ErrorNote error={address.error} onRetry={() => address.refetch()} />;
  const data = address.data;
  const here = window.location.origin;
  const baseValue = base ?? (data.source === "admin" ? data.public_base_url : "");
  const returnsValue = returns ?? data.return_origins.join("\n");
  const mismatch = data.source !== "default" && originOf(data.public_base_url) !== here;
  const labels: Record<string, Key> = {
    slack: "pubAddrCallback_slack",
    confluence: "pubAddrCallback_confluence",
    bitbucket: "pubAddrCallback_bitbucket",
    microsoft365: "pubAddrCallback_microsoft365",
  };
  return (
    <section className="panel" aria-labelledby="addr-title">
      <div className="ph">
        <h2 id="addr-title">{t("pubAddrTitle")}</h2>
        <span className={`badge ${data.source === "default" ? "need" : "ok"}`}>
          <span className="dot" aria-hidden="true" />
          {t(`pubAddrSource_${data.source}` as Key)}
        </span>
      </div>
      <p className="muted">{t("pubAddrHint")}</p>
      <p className="ltr" dir="ltr">
        <strong>{data.public_base_url}</strong>
        {data.updated_at && <small className="muted"> · {relative(data.updated_at)}</small>}
      </p>
      {data.source === "default" && (
        <div className="note bad" role="alert">
          <span className="grow">{t("pubAddrNotSet", { url: data.public_base_url })}</span>
        </div>
      )}
      {mismatch && (
        <div className="note" role="alert">
          <span className="grow">{t("pubAddrMismatch", { url: data.public_base_url, here })}</span>
        </div>
      )}
      <form
        className="mailform"
        onSubmit={(e) => {
          e.preventDefault();
          setSaved(false);
          save.mutate({
            public_base_url: baseValue.trim() || null,
            return_origins: returnsValue.split(/\s+/).filter(Boolean),
          });
        }}
      >
        <div className="field">
          <label htmlFor="addr-base">{t("pubAddrLabel")}</label>
          <div className="row">
            <input
              id="addr-base"
              className="in ltr grow"
              dir="ltr"
              placeholder={data.environment_value ?? "https://api.example.com"}
              value={baseValue}
              onChange={(e) => setBase(e.target.value)}
            />
            <button type="button" className="btn sm" onClick={() => setBase(here)}>
              {t("pubAddrUseHere")}
            </button>
          </div>
          {data.environment_value && <p className="hint ltr" dir="auto">{t("pubAddrEnvIs", { url: data.environment_value })}</p>}
        </div>
        <div className="field">
          <label htmlFor="addr-returns">{t("pubAddrReturns")}</label>
          <textarea
            id="addr-returns"
            className="in ltr"
            dir="ltr"
            rows={2}
            value={returnsValue}
            onChange={(e) => setReturns(e.target.value)}
          />
          <p className="hint">{t("pubAddrReturnsHint")}</p>
          {data.environment_return_origins.length > 0 && (
            <p className="hint ltr" dir="auto">{t("pubAddrEnvReturns", { list: data.environment_return_origins.join(", ") })}</p>
          )}
        </div>
        <ErrorNote error={save.error} />
        {saved && !save.isPending && <p role="status">{t("pubAddrSaved")}</p>}
        <div className="row">
          <button className="btn pri" disabled={save.isPending}>
            {t("pubAddrSave")}
          </button>
          {data.source === "admin" && (
            <button
              type="button"
              className="btn"
              disabled={save.isPending}
              onClick={() => {
                setSaved(false);
                save.mutate({ public_base_url: null, return_origins: [] });
              }}
            >
              {t("pubAddrReset")}
            </button>
          )}
        </div>
      </form>
      <h3>{t("pubAddrCallbacks")}</h3>
      <dl className="facts">
        {Object.entries(data.callback_urls).map(([provider, url]) => (
          <div key={provider}>
            <dt>{labels[provider] ? t(labels[provider]) : provider}</dt>
            <dd>
              <CopyValue value={url} />
            </dd>
          </div>
        ))}
        <div>
          <dt>{t("pubAddrEvents")}</dt>
          <dd>
            <CopyValue value={data.slack_events_url} />
          </dd>
        </div>
      </dl>
      <p className="hint">{t("pubAddrChanged")}</p>
    </section>
  );
}

function Platform({ overview }: { overview: AdminOverview | undefined }) {
  const { t } = useI18n();
  const status = (name: string): HealthStatus | null => overview?.services.find((s) => s.name === name)?.status ?? null;
  const parts: { name: string; to: string; icon: IconName; title: Key; about: Key }[] = [
    { name: "zitadel", to: "/system/identity", icon: "lock", title: "intPIdentity", about: "intPIdentityAbout" },
    { name: "temporal", to: "/system/workflows", icon: "flow", title: "intPTemporal", about: "intPTemporalAbout" },
    { name: "grafana", to: "/system/monitoring", icon: "chart", title: "intPMonitoring", about: "intPMonitoringAbout" },
    { name: "mail", to: "/system/mail", icon: "mail", title: "intPMail", about: "intPMailAbout" },
    { name: "postgres", to: "/system/deployment", icon: "server", title: "intPDatabase", about: "intPDatabaseAbout" },
  ];
  return (
    <section className="panel platform" aria-labelledby="platform-title">
      <div className="ph">
        <h2 id="platform-title">{t("intPlatform")}</h2>
        <span className="muted">{t("intPlatformHint")}</span>
      </div>
      <div className="jump">
        {parts.map((part) => {
          const s = status(part.name);
          return (
            <Link key={part.name} to={part.to}>
              <span className="kpi-ic info" aria-hidden="true">
                <Icon name={part.icon} />
              </span>
              <span className="grow">
                <strong>{t(part.title)}</strong>
                <small>{t(part.about)}</small>
                {s && (
                  <span style={{ display: "block", marginTop: 6 }}>
                    <HealthBadge status={s} />
                  </span>
                )}
              </span>
            </Link>
          );
        })}
      </div>
    </section>
  );
}

export function SystemIntegrations() {
  const { t } = useI18n();
  const apps = useQuery({ queryKey: ["admin-integrations"], queryFn: () => api<IntegrationApp[]>("/v1/admin/integrations") });
  const overview = useQuery({ queryKey: ["admin-overview"], queryFn: () => api<AdminOverview>("/v1/admin/overview"), staleTime: 60_000 });
  const list = apps.data ?? [];
  const on = list.filter((a) => a.available).length;
  return (
    <div className="wrap system">
      <SysHead icon="puzzle" title={t("intTitle")} sub={t("intSub")} meta={apps.data && <span className="chip">{t("intCount", { n: on, all: list.length })}</span>} />
      <AddressPanel />
      <section aria-labelledby="apps-title">
        <div className="ph">
          <h2 id="apps-title">{t("intApps")}</h2>
          <span className="muted">{t("intAppsHint")}</span>
        </div>
        <ErrorNote error={apps.error} onRetry={() => apps.refetch()} />
        {apps.isLoading ? <Loading /> : list.length === 0 ? <EmptyState icon="puzzle" title={t("intNone")} /> : (
          <div className="apps">
            {list.map((app) => (
              <AppCard key={app.provider} app={app} />
            ))}
          </div>
        )}
      </section>
      <Platform overview={overview.data} />
    </div>
  );
}
