#!/bin/sh
# Checks a running install's monitoring: Grafana answers, its three data
# sources work, SwarmForge's dashboards and alert rules are loaded, and
# real metrics, logs and traces from the stack have arrived.
#
#   GRAFANA_PASSWORD=... [CHECK_RUNS=1] scripts/check_observability.sh https://grafana.example.internal [curl options...]
#
# Extra arguments go to every curl call, for example
#   --cacert ~/.swarmforge/certs/ca.crt --resolve grafana.example.internal:443:10.0.0.5
# The API must have served at least one real request first: health probes
# (/healthz, /readyz) are left out of metrics, logs and traces on purpose.
# Used by .github/workflows/deploy.yml after a full install.
set -eu

base="$1"
shift
: "${GRAFANA_PASSWORD:?set GRAFANA_PASSWORD to the Grafana admin password}"

get() {
    path="$1"
    shift
    curl -fsS -u "admin:$GRAFANA_PASSWORD" "$@" "$base$path"
}

echo "Grafana at $base"
get /api/health "$@" | jq -e '.database == "ok"'

for uid in prometheus loki tempo; do
    get "/api/datasources/uid/$uid/health" "$@" | jq -e '.status == "OK"'
done

test "$(get '/api/search?tag=swarmforge' "$@" | jq length)" -ge 3
test "$(get /api/v1/provisioning/alert-rules "$@" | jq length)" -ge 10

prom() {
    query="$1"
    shift
    get /api/datasources/proxy/uid/prometheus/api/v1/query "$@" -G --data-urlencode "query=$query" |
        jq -e '.data.result | length > 0'
}

loki() {
    get /api/datasources/proxy/uid/loki/loki/api/v1/query_range "$@" -G \
        --data-urlencode 'query={service_name="swarmforge-api"}' --data-urlencode limit=5 |
        jq -e '.data.result | length > 0'
}

tempo() {
    get /api/datasources/proxy/uid/tempo/api/search "$@" -G \
        --data-urlencode 'tags=service.name=swarmforge-api' --data-urlencode limit=5 |
        jq -e '.traces | length > 0'
}

# Data arrives on its own schedule (scrapes every 30s, pushes every 15s,
# Loki and Tempo batch), so wait up to 10 minutes for each kind.
wait_for() {
    what="$1"
    shift
    tries=0
    until "$@" >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [ "$tries" -ge 40 ]; then
            echo "no $what after 10 minutes" >&2
            "$@" || true
            return 1
        fi
        sleep 15
    done
    echo "ok: $what"
}

wait_for "Temporal server metrics" prom 'up{job="temporal-server"} == 1' "$@"
wait_for "worker metrics" prom 'up{job="temporal-worker"} == 1' "$@"
wait_for "API metrics" prom 'http_server_request_duration_seconds_count{service_name="swarmforge-api"}' "$@"
wait_for "API logs in Loki" loki "$@"
wait_for "API traces in Tempo" tempo "$@"

# With CHECK_RUNS=1, also wait for a swarm run's metrics: the Temporal
# SDK's workflow and activity metrics and SwarmForge's agent-turn and
# model-call metrics (start a run first; it may fail, that still counts).
if [ "${CHECK_RUNS:-0}" = 1 ]; then
    wait_for "workflow metrics" prom 'temporal_workflow_completed{workflow_type="SwarmWorkflow"}' "$@"
    wait_for "activity metrics" prom 'temporal_activity_execution_latency_count{activity_type="run_agent_step"}' "$@"
    wait_for "agent turn metrics" prom 'swarmforge_agent_turn_duration_seconds_count' "$@"
    wait_for "model call metrics" prom 'gen_ai_client_operation_duration_seconds_count' "$@"
fi
echo "monitoring works"
