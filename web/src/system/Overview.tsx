// /app/system: the system overview. What needs attention first, then the
// health of every part, then the whole installation's use, day by day.
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { S, useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { ErrorNote, Loading } from "../pages/common";
import { Icon } from "../shell/icons";
import type { IconName } from "../shell/icons";
import { DayBars, formatMoney, formatNumber } from "./Chart";
import { Chip, HealthBadge, Kpi, SysHead, consoleFor, serviceName } from "./common";
import type { AdminOverview, AttentionItem, Consoles, SystemStats } from "./types";

const RANGES = [7, 14, 30, 90];

export function localZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

/** Where to fix an attention item: a page here, else the tool's console. */
function fixFor(item: AttentionItem): { to?: string; href?: string } | null {
  if (item.code === "alert_firing" || item.code === "alerts_no_recipient") return { to: "/system/monitoring" };
  if (item.code === "no_mail") return { to: "/system/mail" };
  if (item.code === "no_workers") return { to: "/system/workflows" };
  if (item.code === "no_public_address") return { to: "/system/integrations" };
  return null;
}

function Attention({ overview }: { overview: AdminOverview }) {
  const { t } = useI18n();
  const items = overview.attention;
  const bar = (
    <div className={`statusbar ${items.length ? "need" : "ok"}`} role="status">
      <span className="big">
        <span className="sysicon" aria-hidden="true">
          <Icon name={items.length ? "alert" : "check"} />
        </span>
        {items.length ? t("sysNeedsCount", { n: items.length }) : t("sysAllGood")}
      </span>
      <span className="dots">
        {overview.services.map((service) => (
          <span key={service.name}>
            <i className={service.status} aria-hidden="true" />
            {serviceName(service.name, t)}
          </span>
        ))}
      </span>
    </div>
  );
  if (!items.length) return bar;
  return (
    <section className="panel attention" aria-labelledby="att-title">
      {bar}
      <h2 id="att-title" style={{ margin: "14px 0 8px" }}>{t("sysNeedsTitle")}</h2>
      <ul className="list">
        {items.map((item, i) => {
          const message = `att_${item.code}` in S ? t(`att_${item.code}` as Key, { title: item.message }) : item.message;
          const hint = `att_${item.code}Fix` in S ? t(`att_${item.code}Fix` as Key) : null;
          const fix = fixFor(item);
          return (
            <li key={`${item.code}-${i}`} className="item">
              <span className="badge need" aria-hidden="true">!</span>
              <span className="t">
                {message}
                {hint && <small>{hint}</small>}
              </span>
              {fix?.href && (
                <a className="btn sm" href={fix.href} target="_blank" rel="noreferrer">
                  {t("sysFix")}
                </a>
              )}
              {fix?.to && (
                <Link className="btn sm" to={fix.to}>
                  {t("sysFix")}
                </Link>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

const SERVICE_ICON: Record<string, IconName> = {
  postgres: "server",
  temporal: "flow",
  zitadel: "lock",
  grafana: "chart",
  mail: "mail",
  workers: "cpu",
};

function Health({ overview }: { overview: AdminOverview }) {
  const { t } = useI18n();
  return (
    <section className="panel" aria-labelledby="health-title">
      <h2 id="health-title">{t("sysHealth")}</h2>
      <div className="health">
        {overview.services.map((service) => {
          const console = consoleFor(service.name, overview.consoles);
          const page = ({ grafana: "/system/monitoring", temporal: "/system/workflows", mail: "/system/mail" } as Record<string, string>)[service.name];
          return (
            <div key={service.name} className={`svc ${service.status}`}>
              <div className="svh">
                <span className="kpi-ic info" aria-hidden="true">
                  <Icon name={SERVICE_ICON[service.name] ?? "server"} />
                </span>
                <strong className="grow">{serviceName(service.name, t)}</strong>
                <HealthBadge status={service.status} />
              </div>
              {service.detail && <small className="muted ltr">{service.detail}</small>}
              <div className="row">
                {page && (
                  <Link className="lk" to={page}>
                    {t("sysOpenPage")}
                  </Link>
                )}
                {console && (
                  <a className="lk" href={console.url} target="_blank" rel="noreferrer">
                    {t("sysOpenConsole", { tool: console.tool })} ↗
                  </a>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function Use() {
  const { t, lang } = useI18n();
  const [days, setDays] = useState(14);
  const zone = localZone();
  const stats = useQuery({
    queryKey: ["admin-stats", days, zone],
    queryFn: () => api<SystemStats>(`/v1/admin/stats?days=${days}&tz=${encodeURIComponent(zone)}`),
    refetchInterval: 60_000,
  });
  const s = stats.data;
  const n = (value: number | null | undefined) => (value === null || value === undefined ? "–" : formatNumber(value, lang));
  const finished = s ? s.window.succeeded + s.window.failed : 0;
  const failRate = s && finished ? `${Math.round((s.window.failed / finished) * 100)}%` : "–";
  return (
    <section aria-labelledby="use-title" className="use">
      <div className="row sechead">
        <h2 id="use-title" className="grow">
          {t("sysUse")}
        </h2>
        <div className="seg" role="group" aria-label={t("sysRange")}>
          {RANGES.map((range) => (
            <button key={range} aria-pressed={days === range} onClick={() => setDays(range)}>
              {t("sysDays", { n: range })}
            </button>
          ))}
        </div>
      </div>
      <ErrorNote error={stats.error} onRetry={() => stats.refetch()} />
      {s?.identity_note && (
        <div className="note" role="status">
          <span className="grow">{t("identityMissing", { why: s.identity_note })}</span>
        </div>
      )}
      <div className="kpis">
        <Kpi icon="building" tone="info" value={n(s?.totals.organizations)} label={t("stOrgs")} to="/system/orgs" />
        <Kpi icon="users" value={n(s?.totals.users)} label={t("stUsers")} />
        <Kpi icon="play" tone={s?.totals.runs_active ? "ok" : "plain"} value={n(s?.totals.runs_active)} label={t("stActive")} to="/system/workflows?tab=workflows" />
        <Kpi icon="run" value={n(s?.window.runs)} label={`${t("stRuns")} · ${t("sysDays", { n: days })}`} spark={s?.daily.map((d) => d.runs)} />
        <Kpi icon="alert" tone={s && s.window.failed ? "warn" : "plain"} value={failRate} label={t("stFailRate")} spark={s?.daily.map((d) => d.failed)} />
        <Kpi icon="cpu" value={n(s ? s.window.input_tokens + s.window.output_tokens : undefined)} label={t("stTokens")} spark={s?.daily.map((d) => d.tokens)} />
        <Kpi icon="chart" value={s ? formatMoney(s.window.cost_usd, lang) : "–"} label={t("stCost")} hint={t("stCostHint")} spark={s?.daily.map((d) => d.cost_usd)} />
        <Kpi icon="swarm" value={n(s?.totals.swarms)} label={t("stSwarms")} />
      </div>
      {stats.isLoading ? (
        <Loading />
      ) : s && s.window.runs === 0 && s.window.model_calls === 0 ? (
        <div className="panel">
          <p className="empty">{t("noUseYet")}</p>
        </div>
      ) : s ? (
        <>
          <div className="cols even">
            <div className="panel">
              <DayBars days={s.daily} measure="runs" title={t("chRuns")} />
            </div>
            <div className="panel">
              <DayBars days={s.daily} measure="tokens" title={t("chTokens")} />
            </div>
          </div>
          <div className="cols even">
            <section className="panel">
              <h2>{t("topSpaces")}</h2>
              <div className="scroll">
                <table>
                  <thead>
                    <tr>
                      <th>{t("colSpace")}</th>
                      <th>{t("stRuns")}</th>
                      <th>{t("chFailed")}</th>
                      <th>{t("stTokens")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {s.top_spaces.map((space) => (
                      <tr key={space.org_id}>
                        <td>
                          {space.personal ? (
                            <span className="muted">{t("personalOf")}</span>
                          ) : (
                            space.name || <span className="ltr">{space.org_id}</span>
                          )}
                        </td>
                        <td className="num">{space.runs}</td>
                        <td className="num">{space.failed}</td>
                        <td className="num">{formatNumber(space.tokens, lang)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
            <section className="panel">
              <h2>{t("topModels")}</h2>
              <div className="scroll">
                <table>
                  <thead>
                    <tr>
                      <th>{t("colModel")}</th>
                      <th>{t("colCalls")}</th>
                      <th>{t("stTokens")}</th>
                      <th>{t("stCost")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {s.top_models.map((model) => (
                      <tr key={model.model}>
                        <td className="ltr">{model.model}</td>
                        <td className="num">{model.calls}</td>
                        <td className="num">{formatNumber(model.tokens, lang)}</td>
                        <td className="num">{formatMoney(model.cost_usd, lang)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        </>
      ) : null}
    </section>
  );
}

const PLACES: { to: string; icon: IconName; title: Key; about: Key }[] = [
  { to: "/system/orgs", icon: "building", title: "sysNavOrgs", about: "jmpOrgs" },
  { to: "/system/identity", icon: "lock", title: "sysNavIdentity", about: "jmpIdentity" },
  { to: "/system/admins", icon: "shield", title: "sysNavAdmins", about: "jmpAdmins" },
  { to: "/system/mail", icon: "mail", title: "sysNavMail", about: "jmpMail" },
  { to: "/system/monitoring", icon: "chart", title: "sysNavMonitoring", about: "jmpMonitoring" },
  { to: "/system/workflows", icon: "flow", title: "sysNavWorkflows", about: "jmpTemporal" },
  { to: "/system/integrations", icon: "puzzle", title: "sysNavIntegrations", about: "jmpIntegrations" },
  { to: "/system/deployment", icon: "server", title: "sysNavDeployment", about: "jmpDeployment" },
];

function Places() {
  const { t } = useI18n();
  return (
    <section className="panel" aria-labelledby="places-title">
      <div className="ph">
        <h2 id="places-title">{t("jmpTitle")}</h2>
      </div>
      <nav className="jump" aria-labelledby="places-title">
        {PLACES.map((place) => (
          <Link key={place.to} to={place.to}>
            <span className="kpi-ic info" aria-hidden="true">
              <Icon name={place.icon} />
            </span>
            <span className="grow">
              <strong>{t(place.title)}</strong>
              <small>{t(place.about)}</small>
            </span>
          </Link>
        ))}
      </nav>
    </section>
  );
}

function ConsoleLinks({ consoles }: { consoles: Consoles }) {
  const { t } = useI18n();
  const links = (
    [
      ["Zitadel", consoles.zitadel],
      ["Grafana", consoles.grafana],
      ["Temporal", consoles.temporal_ui],
    ] as const
  ).filter(([, url]) => Boolean(url));
  if (!links.length) return null;
  return (
    <section className="panel">
      <h2>{t("sysConsoles")}</h2>
      <p className="muted">{t("sysConsolesHint")}</p>
      <div className="row consoles">
        {links.map(([tool, url]) => (
          <a key={tool} className="btn" href={url ?? undefined} target="_blank" rel="noreferrer">
            {tool} ↗
          </a>
        ))}
      </div>
    </section>
  );
}

export function SystemOverview() {
  const { t, relative } = useI18n();
  const overview = useQuery({
    queryKey: ["admin-overview"],
    queryFn: () => api<AdminOverview>("/v1/admin/overview"),
    refetchInterval: 30_000,
  });
  const checkedAt = overview.dataUpdatedAt ? new Date(overview.dataUpdatedAt).toISOString() : null;
  return (
    <div className="wrap system">
      <SysHead
        icon="pulse"
        title={t("sysTitle")}
        sub={t("sysSub")}
        meta={checkedAt && <Chip label={t("sysCheckedLabel")} value={relative(checkedAt)} />}
      >
        <button className="btn" onClick={() => overview.refetch()} disabled={overview.isFetching}>
          <Icon name="pulse" />
          {t("sysRecheck")}
        </button>
      </SysHead>
      <ErrorNote error={overview.error} onRetry={() => overview.refetch()} />
      {overview.isLoading && <Loading />}
      {overview.data && (
        <>
          <Attention overview={overview.data} />
          <Health overview={overview.data} />
        </>
      )}
      <Use />
      <Places />
      {overview.data && <ConsoleLinks consoles={overview.data.consoles} />}
    </div>
  );
}
