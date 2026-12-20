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
  (any address that takes Grafana's webhook), `emails` (up to 20, only
  once Grafana has a mail server and `SWARMFORGE_GRAFANA_EMAIL_ENABLED`
  is `true`), and `keep_slack` / `keep_webhook` to leave the current
  one as it is. `GET /v1/admin/monitoring` shows the recipients, the
  last delivery and its error, the rules and which are firing;
- or in Grafana: Alerting, Contact points.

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
