# 9. Monitoring and alerts

**Status: Partial.** Metrics, logs, traces, dashboards, alert rules
and delivery to a test webhook are checked in CI after every install.
Delivery to real recipients (email, Slack) hasn't been tested, and
email recipients need Grafana's own mail server, which isn't set up
yet.

The full guide is [the monitoring guide](../observability/README.md).

## What you get

Every install comes with Prometheus (metrics), Loki (logs), Tempo
(traces) and Grafana, at `https://grafana.<domain>`, signing in with
your SwarmForge account (system administrators only). In Grafana's
**SwarmForge** folder:

- three dashboards: **Service health**, **Runs, agents and models**,
  and **Temporal**;
- eleven alert rules, from "API: more than 5% of requests fail" to
  "Sign-up: a burst of sign-ups".

No prompt, model output, tool argument, credential or user id is ever
recorded in metrics, logs or traces.

## Who gets the alerts

**Nobody, until you set it.** Firing alerts show only in Grafana until
a recipient is set. Either:

- in the web interface: admin mode, **Monitoring and alerts** (chapter
  12), which also shows the charts and the rules, and pauses a rule;

- through the system admin API:

  ```bash
  curl -X PUT -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    -d '{"slack_webhook_url": "https://hooks.slack.com/services/..."}' \
    $API/v1/admin/monitoring/recipients
  ```

  Fields: `slack_webhook_url` (a Slack incoming webhook), `webhook_url`
  (any address that takes Grafana's webhook), `emails` (up to 20; see
  *Alert email* below), and `keep_slack` / `keep_webhook` to leave the
  current one as it is. `GET /v1/admin/monitoring` shows the recipients, the
  last delivery and its error, the rules and which are firing;
- or in Grafana: Alerting, Contact points.

### Alert email

Grafana takes a new mail server only with a restart, so alert email can
go two ways, and with both set up they work together:

- **SwarmForge sends them** (set from the admin area, live): Grafana
  hands each alert to the API (`POST /v1/alerts/grafana`, with a token
  only this installation's Grafana has), and the API emails it through
  the system mail server to the saved addresses. The API keeps a copy of
  the system mail server with its password, encrypted: it is taken when
  system mail is saved with a password, or given once with
  `PUT /v1/admin/monitoring/mail` (`{"password", "send_to"}`; the rest
  comes from the system mail, and it signs in before keeping it).
  `DELETE` forgets it. Grafana reaches the API at
  `SWARMFORGE_ALERT_RELAY_URL` (default `http://api:8000/v1/alerts/grafana`).
- **Grafana sends them itself**: the installer gives Grafana the system
  mail server (`GF_SMTP_*`; on Kubernetes the chart's
  `observability.grafana.mail` with `smtp-password` from the Secret) and
  sets `SWARMFORGE_GRAFANA_EMAIL_ENABLED=true`. This needs a run of the
  installer after system mail is set up.

With both, the emails go through SwarmForge, and Grafana's own mail is
the backup for the one alert SwarmForge can't send, **API: no metrics
arriving** (a contact point "SwarmForge alert backup (Grafana mail)" and
a route for that alert). If the API is up and only its metrics stop,
that one alert may arrive twice. With Grafana's mail alone, Grafana
emails every alert itself, as before.

To prove that alerts reach a recipient before you rely on them, use
`scripts/alert_sink.py` and `scripts/check_alerts.sh` on a test install
(chapter 15). `check_alerts.sh` replaces the notification policy, so
set your recipient again afterwards.

Pause a noisy rule with `POST /v1/admin/monitoring/alerts/{uid}/pause`.

## How long data is kept

14 days by default for metrics, logs and traces. Change it with
`observability.retention_days` in the answers file (1 to 3650) and
re-run the installer, or the Helm value `observability.retention`.
Plan about 1 GB more memory and 10 GB more disk than without
monitoring.

## Using your own monitoring instead

Turn the bundled stack off (`observability.enabled: false`) and point
the standard OpenTelemetry variables (`OTEL_EXPORTER_OTLP_ENDPOINT` and
the rest) and `SWARMFORGE_LOKI_URL` at your own backends; see
[the monitoring guide](../observability/README.md#turning-it-off-or-using-your-own).

## Limits

- One replica of each part with local storage: suits one node or a
  small cluster, not high availability.
- Changes made in Grafana's UI to the SwarmForge dashboards are
  replaced at the next install; save your own copies in another folder.
- The development stack has no monitoring.
