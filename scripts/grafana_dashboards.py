# ruff: noqa: E501  (PromQL and TraceQL queries read best on one line)
"""Builds SwarmForge's Grafana dashboards (JSON) from the short panel lists
below, so every panel has the same layout and data source wiring.

    python scripts/grafana_dashboards.py          # rewrite the JSON files
    python scripts/grafana_dashboards.py --check  # fail if they're stale

The output lives in deploy/helm/swarmforge/files/observability/dashboards,
which both the installer (Compose, Swarm) and the Helm chart load.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

OUT = (
    Path(__file__).resolve().parent.parent
    / "deploy"
    / "helm"
    / "swarmforge"
    / "files"
    / "observability"
    / "dashboards"
)

PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}
TEMPO = {"type": "tempo", "uid": "tempo"}

API = 'service_name="swarmforge-api"'


class Board:
    def __init__(self) -> None:
        self.panels: list[dict] = []
        self.x = 0
        self.y = 0
        self.row_h = 0

    def _place(self, w: int, h: int) -> dict:
        if self.x + w > 24:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        pos = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def row(self, title: str) -> None:
        if self.x:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        self.panels.append(
            {
                "type": "row",
                "title": title,
                "collapsed": False,
                "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1},
                "panels": [],
            }
        )
        self.y += 1

    def _add(self, panel: dict, w: int, h: int) -> None:
        panel["id"] = len(self.panels) + 1
        panel["gridPos"] = self._place(w, h)
        self.panels.append(panel)

    def timeseries(
        self,
        title: str,
        targets: list[tuple[str, str]],
        *,
        unit: str = "short",
        w: int = 8,
        h: int = 8,
        description: str = "",
        stack: bool = False,
    ) -> None:
        self._add(
            {
                "type": "timeseries",
                "title": title,
                "description": description,
                "datasource": PROM,
                "targets": [
                    {"refId": chr(65 + i), "datasource": PROM, "expr": expr, "legendFormat": legend}
                    for i, (expr, legend) in enumerate(targets)
                ],
                "fieldConfig": {
                    "defaults": {
                        "unit": unit,
                        "custom": {
                            "lineWidth": 1,
                            "fillOpacity": 10,
                            "showPoints": "never",
                            "stacking": {"mode": "normal" if stack else "none"},
                        },
                    },
                    "overrides": [],
                },
                "options": {
                    "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "desc"},
                },
            },
            w,
            h,
        )

    def stat(
        self,
        title: str,
        expr: str,
        *,
        unit: str = "short",
        w: int = 4,
        h: int = 4,
        thresholds: list[tuple[float | None, str]] | None = None,
        description: str = "",
    ) -> None:
        steps = [{"value": v, "color": c} for v, c in (thresholds or [(None, "green")])]
        self._add(
            {
                "type": "stat",
                "title": title,
                "description": description,
                "datasource": PROM,
                "targets": [{"refId": "A", "datasource": PROM, "expr": expr, "instant": True}],
                "fieldConfig": {
                    "defaults": {
                        "unit": unit,
                        "thresholds": {"mode": "absolute", "steps": steps},
                    },
                    "overrides": [],
                },
                "options": {
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "value",
                    "graphMode": "none",
                    "textMode": "auto",
                },
            },
            w,
            h,
        )

    def logs(self, title: str, expr: str, *, w: int = 24, h: int = 10) -> None:
        self._add(
            {
                "type": "logs",
                "title": title,
                "datasource": LOKI,
                "targets": [{"refId": "A", "datasource": LOKI, "expr": expr}],
                "options": {
                    "showTime": True,
                    "wrapLogMessage": True,
                    "sortOrder": "Descending",
                    "enableLogDetails": True,
                    "dedupStrategy": "none",
                },
            },
            w,
            h,
        )

    def log_volume(self, title: str, expr: str, *, w: int = 12, h: int = 8) -> None:
        self._add(
            {
                "type": "timeseries",
                "title": title,
                "datasource": LOKI,
                "targets": [
                    {"refId": "A", "datasource": LOKI, "expr": expr, "legendFormat": "{{level}}"}
                ],
                "fieldConfig": {
                    "defaults": {
                        "unit": "short",
                        "custom": {
                            "drawStyle": "bars",
                            "fillOpacity": 60,
                            "stacking": {"mode": "normal"},
                        },
                    },
                    "overrides": [],
                },
                "options": {
                    "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True}
                },
            },
            w,
            h,
        )

    def traces(self, title: str, query: str, *, w: int = 24, h: int = 10) -> None:
        self._add(
            {
                "type": "table",
                "title": title,
                "datasource": TEMPO,
                "targets": [
                    {
                        "refId": "A",
                        "datasource": TEMPO,
                        "queryType": "traceql",
                        "query": query,
                        "limit": 20,
                        "tableType": "traces",
                    }
                ],
            },
            w,
            h,
        )

    def build(self, uid: str, title: str, description: str, tags: list[str]) -> dict:
        return {
            "uid": uid,
            "title": title,
            "description": description,
            "tags": ["swarmforge", *tags],
            "editable": False,
            "graphTooltip": 1,
            "refresh": "30s",
            "schemaVersion": 39,
            "version": 1,
            "time": {"from": "now-6h", "to": "now"},
            "timepicker": {},
            "timezone": "browser",
            "templating": {"list": []},
            "annotations": {"list": []},
            "links": [
                {
                    "type": "dashboards",
                    "tags": ["swarmforge"],
                    "asDropdown": True,
                    "title": "SwarmForge",
                    "includeVars": False,
                    "keepTime": True,
                }
            ],
            "panels": self.panels,
        }


def rate(metric: str, selector: str, by: str, window: str = "$__rate_interval") -> str:
    return f"sum by ({by}) (rate({metric}{{{selector}}}[{window}]))"


def quantile(q: float, metric: str, selector: str, by: str) -> str:
    return (
        f"histogram_quantile({q}, sum by (le, {by}) "
        f"(rate({metric}_bucket{{{selector}}}[$__rate_interval])))"
    )


# -- dashboards ---------------------------------------------------------------
def service_health() -> dict:
    b = Board()
    b.row("At a glance")
    b.stat(
        "Requests per second",
        f"sum(rate(http_server_request_duration_seconds_count{{{API}}}[5m]))",
        unit="reqps",
    )
    b.stat(
        "Server errors (5xx)",
        f'(sum(rate(http_server_request_duration_seconds_count{{{API},http_response_status_code=~"5.."}}[5m])) or vector(0))'
        f" / (sum(rate(http_server_request_duration_seconds_count{{{API}}}[5m])) > 0)",
        unit="percentunit",
        thresholds=[(None, "green"), (0.01, "orange"), (0.05, "red")],
    )
    b.stat(
        "p95 response time",
        f"histogram_quantile(0.95, sum by (le) (rate(http_server_request_duration_seconds_bucket{{{API}}}[5m])))",
        unit="s",
        thresholds=[(None, "green"), (1, "orange"), (2, "red")],
    )
    b.stat(
        "API instances sending data",
        f"count(count by (instance) (target_info{{{API}}}))",
        thresholds=[(None, "red"), (1, "green")],
    )
    b.stat(
        "Worker replicas up",
        'count(up{job="temporal-worker"} == 1) or vector(0)',
        thresholds=[(None, "red"), (1, "green")],
    )
    b.stat(
        "Scrape targets down",
        "count(up == 0) or vector(0)",
        thresholds=[(None, "green"), (1, "red")],
        description="Temporal, the worker's Temporal metrics, Loki, Tempo or Grafana not answering Prometheus.",
    )
    b.row("API requests")
    b.timeseries(
        "Requests per second by route",
        [
            (
                rate(
                    "http_server_request_duration_seconds_count",
                    API,
                    "http_route, http_request_method",
                ),
                "{{http_request_method}} {{http_route}}",
            )
        ],
        unit="reqps",
        w=12,
    )
    b.timeseries(
        "Responses by status code",
        [
            (
                rate(
                    "http_server_request_duration_seconds_count", API, "http_response_status_code"
                ),
                "{{http_response_status_code}}",
            )
        ],
        unit="reqps",
        w=12,
        stack=True,
    )
    b.timeseries(
        "p95 response time by route",
        [
            (
                quantile(0.95, "http_server_request_duration_seconds", API, "http_route"),
                "{{http_route}}",
            )
        ],
        unit="s",
        w=12,
    )
    b.timeseries(
        "Requests in flight",
        [(f"sum by (instance) (http_server_active_requests{{{API}}})", "{{instance}}")],
        w=6,
    )
    b.timeseries(
        "Requests refused by rate limits",
        [(rate("swarmforge_ratelimit_rejected_total", "", "limit"), "{{limit}}")],
        unit="reqps",
        w=6,
    )
    b.row("Database and audit log")
    b.timeseries(
        "Database connections",
        [
            (
                "sum by (service_name, db_client_connection_state) (db_client_connection_count)",
                "{{service_name}} {{db_client_connection_state}}",
            )
        ],
        w=8,
    )
    b.timeseries(
        "Audit events written",
        [
            (
                rate("swarmforge_audit_events_total", "", "action, outcome"),
                "{{action}} ({{outcome}})",
            )
        ],
        unit="ops",
        w=8,
    )
    b.timeseries(
        "Audit writes that failed",
        [(rate("swarmforge_audit_write_failures_total", "", "action"), "{{action}}")],
        unit="ops",
        w=8,
        description="Any value here means an action happened without its audit record.",
    )
    b.row("Logs")
    b.log_volume(
        "Log lines by level",
        'sum by (level) (count_over_time({service_name=~"swarmforge-.+"}[$__auto]))',
    )
    b.log_volume(
        "Warnings and errors",
        'sum by (level) (count_over_time({service_name=~"swarmforge-.+", level=~"warning|error|critical"}[$__auto]))',
    )
    b.logs(
        "Warnings and errors (newest first)",
        '{service_name=~"swarmforge-.+", level=~"warning|error|critical"} | json',
    )
    b.row("Slowest requests")
    b.traces(
        "Slow API requests (over 1s)",
        '{resource.service.name="swarmforge-api" && span.http.route != "" && duration > 1s}',
    )
    return b.build(
        "swarmforge-service",
        "SwarmForge / Service health",
        "API traffic, errors and response times, database connections, the audit log and recent errors.",
        ["api"],
    )


def runs_and_agents() -> dict:
    b = Board()
    b.row("Runs")
    b.stat(
        "Runs started (24h)",
        "sum(increase(swarmforge_runs_started_total[24h]))",
    )
    b.stat(
        "Runs failed (24h)",
        'sum(increase(swarmforge_runs_finished_total{status="failed"}[24h])) or vector(0)',
        thresholds=[(None, "green"), (1, "orange")],
    )
    b.stat(
        "Failed share (1h)",
        '(sum(increase(swarmforge_runs_finished_total{status="failed"}[1h])) or vector(0))'
        " / (sum(increase(swarmforge_runs_finished_total[1h])) > 0)",
        unit="percentunit",
        thresholds=[(None, "green"), (0.1, "orange"), (0.25, "red")],
    )
    b.stat(
        "Model tokens (24h)",
        "sum(increase(swarmforge_llm_tokens_total[24h]))",
    )
    b.stat(
        "Model call errors (1h)",
        'sum(increase(gen_ai_client_operation_duration_seconds_count{error_type!=""}[1h])) or vector(0)',
        thresholds=[(None, "green"), (1, "orange")],
    )
    b.stat(
        "Tool calls timed out (1h)",
        'sum(increase(swarmforge_tool_call_duration_seconds_count{outcome="timeout"}[1h])) or vector(0)',
        thresholds=[(None, "green"), (1, "orange")],
    )
    b.timeseries(
        "Runs started, by trigger",
        [(rate("swarmforge_runs_started_total", "", "trigger"), "{{trigger}}")],
        unit="ops",
        w=12,
        stack=True,
    )
    b.timeseries(
        "Runs finished, by result",
        [(rate("swarmforge_runs_finished_total", "", "status"), "{{status}}")],
        unit="ops",
        w=12,
        stack=True,
    )
    b.row("Agents")
    b.timeseries(
        "Agent turns, by result",
        [(rate("swarmforge_agent_turn_duration_seconds_count", "", "outcome"), "{{outcome}}")],
        unit="ops",
        w=8,
        stack=True,
    )
    b.timeseries(
        "Agent turn time (p50 / p95)",
        [
            (quantile(0.5, "swarmforge_agent_turn_duration_seconds", "", "model"), "p50 {{model}}"),
            (
                quantile(0.95, "swarmforge_agent_turn_duration_seconds", "", "model"),
                "p95 {{model}}",
            ),
        ],
        unit="s",
        w=16,
    )
    b.row("Models")
    b.timeseries(
        "Model calls per second",
        [
            (
                rate("gen_ai_client_operation_duration_seconds_count", "", "gen_ai_request_model"),
                "{{gen_ai_request_model}}",
            )
        ],
        unit="ops",
        w=8,
    )
    b.timeseries(
        "Model response time (p95)",
        [
            (
                quantile(
                    0.95, "gen_ai_client_operation_duration_seconds", "", "gen_ai_request_model"
                ),
                "{{gen_ai_request_model}}",
            )
        ],
        unit="s",
        w=8,
    )
    b.timeseries(
        "Model call errors, by kind",
        [
            (
                'sum by (gen_ai_request_model, error_type) (rate(gen_ai_client_operation_duration_seconds_count{error_type!=""}[$__rate_interval]))',
                "{{gen_ai_request_model}} {{error_type}}",
            )
        ],
        unit="ops",
        w=8,
    )
    b.timeseries(
        "Tokens per minute, by model",
        [
            (
                "sum by (model, type) (rate(swarmforge_llm_tokens_total[$__rate_interval])) * 60",
                "{{model}} {{type}}",
            )
        ],
        w=24,
        stack=True,
    )
    b.row("Tools")
    b.timeseries(
        "Tool calls, by tool and result",
        [
            (
                rate("swarmforge_tool_call_duration_seconds_count", "", "tool, outcome"),
                "{{tool}} ({{outcome}})",
            )
        ],
        unit="ops",
        w=12,
    )
    b.timeseries(
        "Tool call time (p95)",
        [(quantile(0.95, "swarmforge_tool_call_duration_seconds", "", "tool"), "{{tool}}")],
        unit="s",
        w=12,
    )
    b.row("Recent agent turns")
    b.traces(
        "Agent turns (open one to see its model and tool calls)",
        '{resource.service.name="swarmforge-worker" && name =~ "agent.turn.*"}',
    )
    return b.build(
        "swarmforge-runs",
        "SwarmForge / Runs, agents and models",
        "Runs, agent turns, model calls and tokens, and tool calls. No prompts or outputs are recorded.",
        ["agents"],
    )


def temporal() -> dict:
    b = Board()
    worker = 'job="temporal-worker"'
    server = 'job="temporal-server"'
    b.row("SwarmForge worker (Temporal SDK)")
    b.stat(
        "Worker replicas scraped",
        f"count(up{{{worker}}} == 1) or vector(0)",
        thresholds=[(None, "red"), (1, "green")],
    )
    b.stat(
        "Temporal server up",
        f"max(up{{{server}}}) or vector(0)",
        thresholds=[(None, "red"), (1, "green")],
    )
    b.stat(
        "Workflows failed (24h)",
        f"sum(increase(temporal_workflow_failed{{{worker}}}[24h])) or vector(0)",
        thresholds=[(None, "green"), (1, "orange")],
    )
    b.stat(
        "Activities failed (24h)",
        f"sum(increase(temporal_activity_execution_failed{{{worker}}}[24h])) or vector(0)",
        thresholds=[(None, "green"), (1, "orange")],
    )
    b.timeseries(
        "Workflows completed and failed",
        [
            (f"sum(rate(temporal_workflow_completed{{{worker}}}[$__rate_interval]))", "completed"),
            (f"sum(rate(temporal_workflow_failed{{{worker}}}[$__rate_interval]))", "failed"),
        ],
        unit="ops",
        w=12,
    )
    b.timeseries(
        "Free task slots (low = worker is busy)",
        [
            (
                f"sum by (worker_type) (temporal_worker_task_slots_available{{{worker}}})",
                "{{worker_type}}",
            )
        ],
        w=12,
    )
    b.timeseries(
        "Wait before a task starts (p95)",
        [
            (
                quantile(
                    0.95, "temporal_workflow_task_schedule_to_start_latency", worker, "task_queue"
                ),
                "workflow {{task_queue}}",
            ),
            (
                quantile(
                    0.95, "temporal_activity_schedule_to_start_latency", worker, "activity_type"
                ),
                "activity {{activity_type}}",
            ),
        ],
        unit="s",
        w=12,
        description="Time tasks wait in the queue. Growing values mean the workers can't keep up.",
    )
    b.timeseries(
        "Activity run time (p95)",
        [
            (
                quantile(0.95, "temporal_activity_execution_latency", worker, "activity_type"),
                "{{activity_type}}",
            )
        ],
        unit="s",
        w=12,
    )
    b.row("Temporal server")
    b.timeseries(
        "Server requests, by operation",
        [(rate("service_requests", server, "operation"), "{{operation}}")],
        unit="reqps",
        w=12,
    )
    b.timeseries(
        "Server errors, by type",
        [(rate("service_error_with_type", server, "error_type"), "{{error_type}}")],
        unit="reqps",
        w=12,
    )
    b.timeseries(
        "Server response time (p95)",
        [(quantile(0.95, "service_latency", server, "operation"), "{{operation}}")],
        unit="s",
        w=12,
    )
    b.timeseries(
        "Database time for Temporal (p95)",
        [(quantile(0.95, "persistence_latency", server, "operation"), "{{operation}}")],
        unit="s",
        w=12,
    )
    return b.build(
        "swarmforge-temporal",
        "SwarmForge / Temporal",
        "The worker's task queues and the Temporal server that runs SwarmForge's workflows.",
        ["temporal"],
    )


DASHBOARDS = {
    "service-health.json": service_health,
    "runs-and-agents.json": runs_and_agents,
    "temporal.json": temporal,
}


def render() -> dict[str, str]:
    return {
        name: json.dumps(build(), indent=2, sort_keys=True) + "\n"
        for name, build in DASHBOARDS.items()
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the files are out of date")
    args = parser.parse_args(argv)
    stale = []
    for name, text in render().items():
        path = OUT / name
        if args.check:
            if not path.exists() or path.read_text() != text:
                stale.append(name)
        else:
            OUT.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    if stale:
        print("out of date: " + ", ".join(stale) + " (run scripts/grafana_dashboards.py)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
