// /app/system/monitoring: Grafana inside the system area. What the
// installation is doing right now (a few named charts), the alert rules
// and which fire, and who gets the alerts; each links into Grafana.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { ErrorNote, Loading } from "../pages/common";
import { TimeLine } from "./Chart";
import { HealthBadge, SysHead } from "./common";
import type { AdminOverview, AlertMailStatus, AlertRecipients, AlertRule, MonitoringRead, Series } from "./types";

const CHARTS = ["runs_started", "runs_failed", "llm_tokens", "model_latency_p95", "api_requests", "api_errors"] as const;
const RANGES: [number, Key][] = [
  [60, "monHour"],
  [360, "mon6h"],
  [1440, "monDay"],
  [10080, "monWeek"],
];

function grafanaBase(overview: AdminOverview | undefined): string | null {
  return overview?.consoles.grafana?.replace(/\/$/, "") ?? null;
}

function Chart({ name, minutes }: { name: (typeof CHARTS)[number]; minutes: number }) {
  const { t } = useI18n();
  const series = useQuery({
    queryKey: ["admin-series", name, minutes],
    queryFn: () => api<Series>(`/v1/admin/monitoring/series/${name}?minutes=${minutes}`),
    refetchInterval: 60_000,
  });
  return (
    <div className="panel">
      {series.error ? (
        <ErrorNote error={series.error} onRetry={() => series.refetch()} />
      ) : series.data ? (
        <TimeLine points={series.data.points} title={t(`ser_${name}` as Key)} unitTime={minutes > 1440 ? "long" : "short"} />
      ) : (
        <Loading />
      )}
    </div>
  );
}

function Alerts({ alerts, grafana }: { alerts: AlertRule[]; grafana: string | null }) {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const pause = useMutation({
    mutationFn: ({ uid, paused }: { uid: string; paused: boolean }) =>
      api(`/v1/admin/monitoring/alerts/${encodeURIComponent(uid)}/pause`, { body: { paused } }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["admin-monitoring"] }),
  });
  return (
    <section className="panel alerts" aria-labelledby="alerts-title">
      <h2 id="alerts-title">{t("alertsTitle")}</h2>
      <ErrorNote error={pause.error} />
      {alerts.length === 0 ? (
        <p className="empty">{t("alertNone")}</p>
      ) : (
        <ul className="list">
          {alerts.map((alert) => (
            <li key={alert.uid} className={`item${alert.firing ? " firing" : ""}`}>
              <span className="t">
                {alert.title}
                {alert.summary && <small>{alert.summary}</small>}
              </span>
              {alert.severity && <span className="badge mut">{alert.severity}</span>}
              {alert.paused ? (
                <span className="badge part">{t("alertPaused")}</span>
              ) : alert.firing ? (
                <span className="badge need live">
                  {alert.firing_since ? t("alertFiringSince", { when: relative(alert.firing_since) }) : t("alertFiring")}
                </span>
              ) : (
                <span className="badge ok">{t("alertQuiet")}</span>
              )}
              <button
                className="btn sm"
                disabled={pause.isPending}
                onClick={() => {
                  if (!alert.paused && !window.confirm(t("alertPauseConfirm", { title: alert.title }))) return;
                  pause.mutate({ uid: alert.uid, paused: !alert.paused });
                }}
              >
                {alert.paused ? t("alertResume") : t("alertPause")}
              </button>
              {grafana && (
                <a className="btn sm" href={`${grafana}/alerting/grafana/${encodeURIComponent(alert.uid)}/view`} target="_blank" rel="noreferrer">
                  {t("monOpenGrafana")} ↗
                </a>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function recipientsBody(
  emailsText: string,
  slack: string,
  webhook: string,
  current: AlertRecipients,
  remove: { slack: boolean; webhook: boolean },
) {
  const emails = emailsText
    .split(/[\s,;]+/)
    .map((e) => e.trim())
    .filter(Boolean);
  return {
    emails,
    slack_webhook_url: slack.trim() || null,
    webhook_url: webhook.trim() || null,
    keep_slack: !slack.trim() && current.slack_webhook_set && !remove.slack,
    keep_webhook: !webhook.trim() && current.webhook_set && !remove.webhook,
  };
}

/** How alerts are emailed: by SwarmForge through the system mail (set
 * here, live), and by Grafana's own mail as the backup for the alert that
 * says the API is down (set by the installer). */
function AlertEmail({ current }: { current: AlertRecipients }) {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const status = current.alert_mail;
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [testTo, setTestTo] = useState("");
  const save = useMutation({
    mutationFn: () =>
      api<AlertMailStatus>("/v1/admin/monitoring/mail", {
        method: "PUT",
        body: { password: password || null, send_to: testTo.trim() || null },
      }),
    onSuccess: () => {
      setPassword("");
      setOpen(false);
      void client.invalidateQueries({ queryKey: ["admin-monitoring"] });
    },
  });
  const ready = Boolean(status?.ready);
  return (
    <div className="mailpaths">
      <div className={`step${ready ? "" : " paused"}`}>
        <div className="row">
          <strong className="grow">{t("amSwarm")}</strong>
          <span className={`badge ${ready ? "ok" : "part"}`}>{ready ? t("amReady") : t("amNotReady")}</span>
        </div>
        <p className="muted small">{t("amSwarmAbout")}</p>
        {ready && status && (
          <p className="small">
            {t("amFrom", { sender: status.sender ?? "", host: status.host ?? "" })}
            {status.last_sent_at && <> · {t("amLastSent", { when: relative(status.last_sent_at) })}</>}
          </p>
        )}
        {status?.last_error && (
          <div className="fail">{t("amLastError", { error: status.last_error })}</div>
        )}
        {!open ? (
          <div className="row">
            <button type="button" className={`btn sm${ready ? "" : " pri"}`} onClick={() => setOpen(true)}>
              {ready ? t("amChange") : t("amSetUp")}
            </button>
          </div>
        ) : (
          <form
            className="mailform"
            onSubmit={(e) => {
              e.preventDefault();
              save.mutate();
            }}
          >
            <p className="hint">{t("amPasswordHint")}</p>
            <div className="f2">
              <div className="field">
                <label htmlFor="am-pass">{t("amPassword")}</label>
                <input id="am-pass" className="in ltr" dir="ltr" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
              </div>
              <div className="field">
                <label htmlFor="am-test">{t("amTestTo")}</label>
                <input id="am-test" className="in ltr" dir="ltr" type="email" value={testTo} onChange={(e) => setTestTo(e.target.value)} />
              </div>
            </div>
            <ErrorNote error={save.error} />
            <div className="row">
              <button className="btn pri" disabled={save.isPending}>
                {t("amCheckSave")}
              </button>
              <button type="button" className="btn" onClick={() => setOpen(false)}>
                {t("cancel")}
              </button>
              <Link className="lk" to="/system/mail">
                {t("amMailPage")}
              </Link>
            </div>
          </form>
        )}
      </div>
      <div className={`step${current.email_enabled ? "" : " paused"}`}>
        <div className="row">
          <strong className="grow">{t("amGrafana")}</strong>
          <span className={`badge ${current.email_enabled ? "ok" : "mut"}`}>{current.email_enabled ? t("amReady") : t("amNotReady")}</span>
        </div>
        <p className="muted small">{current.email_enabled ? t("amGrafanaOn") : t("amGrafanaOff")}</p>
        {current.backup && <p className="small">{t("amBackupOn")}</p>}
      </div>
    </div>
  );
}

function Recipients({ current }: { current: AlertRecipients }) {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const [emails, setEmails] = useState(current.emails.join("\n"));
  const [slack, setSlack] = useState("");
  const [webhook, setWebhook] = useState("");
  const [remove, setRemove] = useState({ slack: false, webhook: false });
  useEffect(() => setEmails(current.emails.join("\n")), [current.emails]);
  const save = useMutation({
    mutationFn: () =>
      api<AlertRecipients>("/v1/admin/monitoring/recipients", {
        method: "PUT",
        body: recipientsBody(emails, slack, webhook, current, remove),
      }),
    onSuccess: () => {
      setSlack("");
      setWebhook("");
      setRemove({ slack: false, webhook: false });
      void client.invalidateQueries({ queryKey: ["admin-monitoring"] });
      void client.invalidateQueries({ queryKey: ["admin-overview"] });
    },
  });
  return (
    <section className="panel recip" aria-labelledby="rec-title">
      <h2 id="rec-title">{t("recTitle")}</h2>
      <AlertEmail current={current} />
      {!current.in_use && (
        <div className="note bad" role="status">
          <span className="grow">{t("recNone")}</span>
        </div>
      )}
      {current.last_delivery?.error ? (
        <div className="note bad" role="status">
          <span className="grow">{t("recLastError", { error: current.last_delivery.error })}</span>
        </div>
      ) : current.last_delivery?.at ? (
        <p className="muted">{t("recLast", { when: relative(current.last_delivery.at) })}</p>
      ) : null}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <div className="field">
          <label htmlFor="rec-emails">{t("recEmails")}</label>
          <textarea id="rec-emails" className="in" dir="ltr" value={emails} onChange={(e) => setEmails(e.target.value)} />
          <p className="hint">{t("recEmailsHint")}</p>
          {!current.email_enabled && !current.alert_mail?.ready && <p className="hint">{t("recEmailOff")}</p>}
          {current.via_swarmforge && <p className="hint">{t("amVia")}</p>}
        </div>
        <div className="f2">
          <div className="field">
            <label htmlFor="rec-slack">{t("recSlack")}</label>
            <input id="rec-slack" className="in ltr" dir="ltr" value={slack} placeholder="https://hooks.slack.com/services/…" onChange={(e) => setSlack(e.target.value)} />
            <p className="hint">{current.slack_webhook_set && !remove.slack ? t("recSet") : t("recSlackHint")}</p>
            {current.slack_webhook_set && (
              <label className="row">
                <input type="checkbox" checked={remove.slack} onChange={(e) => setRemove({ ...remove, slack: e.target.checked })} />
                {t("recRemove")}
              </label>
            )}
          </div>
          <div className="field">
            <label htmlFor="rec-hook">{t("recWebhook")}</label>
            <input id="rec-hook" className="in ltr" dir="ltr" value={webhook} placeholder="https://…" onChange={(e) => setWebhook(e.target.value)} />
            {current.webhook_set && !remove.webhook && <p className="hint">{t("recSet")}</p>}
            {current.webhook_set && (
              <label className="row">
                <input type="checkbox" checked={remove.webhook} onChange={(e) => setRemove({ ...remove, webhook: e.target.checked })} />
                {t("recRemove")}
              </label>
            )}
          </div>
        </div>
        <ErrorNote error={save.error} />
        {save.isSuccess && (
          <div className="note good" role="status">
            <span className="grow">{t("recSaved")}</span>
          </div>
        )}
        <button className="btn pri" disabled={save.isPending}>
          {t("recSave")}
        </button>
      </form>
    </section>
  );
}

export function SystemMonitoring() {
  const { t } = useI18n();
  const [minutes, setMinutes] = useState(60);
  const monitoring = useQuery({
    queryKey: ["admin-monitoring"],
    queryFn: () => api<MonitoringRead>("/v1/admin/monitoring"),
    refetchInterval: 60_000,
  });
  const overview = useQuery({
    queryKey: ["admin-overview"],
    queryFn: () => api<AdminOverview>("/v1/admin/overview"),
    staleTime: 60_000,
  });
  const grafana = grafanaBase(overview.data);
  const m = monitoring.data;
  return (
    <div className="wrap system">
      <SysHead icon="chart" title={t("monTitle")} sub={t("monSub")}>
        {grafana && (
          <a className="btn" href={grafana} target="_blank" rel="noreferrer">
            {t("monOpenGrafana")} ↗
          </a>
        )}
      </SysHead>
      <ErrorNote error={monitoring.error} onRetry={() => monitoring.refetch()} />
      {monitoring.isLoading && <Loading />}
      {m && !m.configured && (
        <div className="note" role="status">
          <span className="grow">{t("monNotSet")}</span>
        </div>
      )}
      {m?.configured && m.health && (
        <section className="panel">
          <div className="row">
            <h2 className="grow">Grafana {m.health.version && <span className="muted ltr">{m.health.version}</span>}</h2>
            <HealthBadge status={m.health.grafana === "ok" ? "ok" : "unavailable"} />
          </div>
          <h3>{t("monSources")}</h3>
          <div className="chips">
            {Object.entries(m.health.datasources).map(([name, source]) => (
              <span key={name} className="chip" title={source.message ?? undefined}>
                <HealthBadge status={source.status === "ok" ? "ok" : "unavailable"} />
                {name}
              </span>
            ))}
          </div>
        </section>
      )}
      {m?.configured && (
        <>
          <div className="row sechead">
            <h2 className="grow">{t("monCharts")}</h2>
            <div className="seg" role="group" aria-label={t("monRange")}>
              {RANGES.map(([value, label]) => (
                <button key={value} aria-pressed={minutes === value} onClick={() => setMinutes(value)}>
                  {t(label)}
                </button>
              ))}
            </div>
          </div>
          <div className="cols even">
            {CHARTS.map((name) => (
              <Chart key={name} name={name} minutes={minutes} />
            ))}
          </div>
          {m.alerts && <Alerts alerts={m.alerts} grafana={grafana} />}
          {m.recipients && <Recipients current={m.recipients} />}
        </>
      )}
    </div>
  );
}
