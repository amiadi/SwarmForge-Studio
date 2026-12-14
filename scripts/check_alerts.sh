#!/bin/sh
# Checks that Grafana's alerts reach a recipient, end to end: points the
# default notification policy at a webhook, then waits until the given
# alert rule fires and Grafana reports the notification as delivered.
#
#   GRAFANA_PASSWORD=... scripts/check_alerts.sh BASE_URL WEBHOOK_URL RULE_TITLE [curl options...]
#
# WEBHOOK_URL is where Grafana (not this machine) sends the notification,
# for example http://alert-sink:8080/ for scripts/alert_sink.py on the
# stack's network. The caller makes the rule fire (for "Worker: no metrics
# arriving", stop the worker). This changes the install's alert routing:
# meant for CI and test installs. Used by .github/workflows/deploy.yml.
set -eu
# The curl options are split into words on purpose; never glob them ("*").
set -f

base="$1"
webhook="$2"
rule="$3"
shift 3
: "${GRAFANA_PASSWORD:?set GRAFANA_PASSWORD to the Grafana admin password}"

api() {
    method="$1"
    path="$2"
    shift 2
    curl -fsS -u "admin:$GRAFANA_PASSWORD" -X "$method" -H 'Content-Type: application/json' \
        "$@" "$base$path"
}

opts="$*"
echo "routing alerts to $webhook"
# shellcheck disable=SC2086 # curl options are meant to split
api POST /api/v1/provisioning/contact-points $opts \
    -d "{\"name\": \"check-alerts\", \"type\": \"webhook\", \"settings\": {\"url\": \"$webhook\"}}" >/dev/null
# shellcheck disable=SC2086
api PUT /api/v1/provisioning/policies $opts \
    -d '{"receiver": "check-alerts", "group_by": ["grafana_folder", "alertname"],
         "group_wait": "10s", "group_interval": "1m", "repeat_interval": "1h"}' >/dev/null

firing() {
    # shellcheck disable=SC2086
    api GET /api/alertmanager/grafana/api/v2/alerts $opts |
        jq -e --arg r "$rule" 'any(.[]; .labels.alertname == $r and .status.state == "active")'
}

delivered() {
    # shellcheck disable=SC2086
    api GET /api/alertmanager/grafana/config/api/v1/receivers $opts |
        jq -e '.[] | select(.name == "check-alerts") | .integrations[0] |
               (.lastNotifyAttempt // "" | startswith("0001") | not) and
               ((.lastNotifyAttemptError // "") == "")'
}

wait_for() {
    what="$1"
    limit="$2"
    shift 2
    tries=0
    until "$@" >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [ "$tries" -ge "$limit" ]; then
            echo "$what: not after $((limit * 15)) seconds" >&2
            "$@" || true
            return 1
        fi
        sleep 15
    done
    echo "ok: $what"
}

wait_for "\"$rule\" is firing" 60 firing
wait_for "the notification was delivered" 20 delivered
