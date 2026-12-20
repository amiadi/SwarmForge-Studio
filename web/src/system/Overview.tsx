// /app/system: the system overview. What needs attention first, then the
// health of every part, then the whole installation's use, day by day.
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { S, useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { ErrorNote, Loading, PageHead } from "../pages/common";
import { Icon } from "../shell/icons";
import { DayBars, formatMoney, formatNumber } from "./Chart";
import { HealthBadge, consoleFor, serviceName } from "./common";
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
function fixFor(item: AttentionItem, consoles: Consoles | undefined): { to?: string; href?: string } | null {
  if (item.code === "alert_firing" || item.code === "alerts_no_recipient") return { to: "/system/monitoring" };
  if (item.code === "no_mail" && consoles?.zitadel) return { href: consoles.zitadel };
  if (item.code === "no_workers") return { to: "/system/workflows" };
  return null;
}

function Attention({ overview }: { overview: AdminOverview }) {
  const { t } = useI18n();
  const items = overview.attention;
  if (!items.length) {
    return (
      <div className="note good" role="status">
        <span className="grow">{t("sysAllGood")}</span>
      </div>
    );
  }
  return (
    <section className="panel attention" aria-labelledby="att-title">
      <h2 id="att-title">{t("sysNeedsCount", { n: items.length })}</h2>
      <ul className="list">
        {items.map((item, i) => {
          const message = `att_${item.code}` in S ? t(`att_${item.code}` as Key, { title: item.message }) : item.message;
          const hint = `att_${item.code}Fix` in S ? t(`att_${item.code}Fix` as Key) : null;
          const fix = fixFor(item, overview.consoles);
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

function Health({ overview }: { overview: AdminOverview }) {
  const { t } = useI18n();
  return (
    <section className="panel" aria-labelledby="health-title">
      <h2 id="health-title">{t("sysHealth")}</h2>
      <div className="health">
        {overview.services.map((service) => {
          const console = consoleFor(service.name, overview.consoles);
          const page = ({ grafana: "/system/monitoring", temporal: "/system/workflows" } as Record<string, string>)[service.name];
          return (
            <div key={service.name} className={`svc ${service.status}`}>
              <div className="row">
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

function Tile({ value, label, to, hint }: { value: string; label: string; to?: string; hint?: string }) {
  const body = (
    <>
      <b className="num">{value}</b>
      <span>{label}</span>
      {hint && <small className="muted">{hint}</small>}
    </>
  );
  return to ? (
    <Link className="panel stat card" to={to}>
      {body}
    </Link>
  ) : (
    <div className="panel stat">{body}</div>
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
      <div className="stats">
        <Tile value={n(s?.totals.organizations)} label={t("stOrgs")} to="/system/orgs" />
        <Tile value={n(s?.totals.users)} label={t("stUsers")} />
        <Tile value={n(s?.totals.runs_active)} label={t("stActive")} />
        <Tile value={n(s?.window.runs)} label={`${t("stRuns")} · ${t("sysDays", { n: days })}`} />
        <Tile value={failRate} label={t("stFailRate")} />
        <Tile value={n(s ? s.window.input_tokens + s.window.output_tokens : undefined)} label={t("stTokens")} />
        <Tile value={s ? formatMoney(s.window.cost_usd, lang) : "–"} label={t("stCost")} hint={t("stCostHint")} />
        <Tile value={n(s?.totals.swarms)} label={t("stSwarms")} />
      </div>
      {stats.isLoading ? (
        <Loading />
      ) : s && s.window.runs === 0 && s.window.model_calls === 0 ? (
        <p className="empty panel">{t("noUseYet")}</p>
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
      <PageHead title={t("sysTitle")} sub={t("sysSub")}>
        {checkedAt && <span className="muted">{t("sysChecked", { when: relative(checkedAt) })}</span>}
        <button className="btn" onClick={() => overview.refetch()} disabled={overview.isFetching}>
          <Icon name="pulse" />
          {t("sysRecheck")}
        </button>
      </PageHead>
      <ErrorNote error={overview.error} onRetry={() => overview.refetch()} />
      {overview.isLoading && <Loading />}
      {overview.data && (
        <>
          <Attention overview={overview.data} />
          <Health overview={overview.data} />
        </>
      )}
      <Use />
      {overview.data && <ConsoleLinks consoles={overview.data.consoles} />}
    </div>
  );
}
