"""The platform's own metrics, on top of what the instrumentation libraries
measure (HTTP requests, outgoing HTTP calls) and the Temporal SDK's own.

Names follow OpenTelemetry's conventions; Prometheus sees them with dots
turned into underscores and a unit suffix, e.g. `swarmforge.runs.started`
becomes `swarmforge_runs_started_total` and `swarmforge.tool.call.duration`
becomes `swarmforge_tool_call_duration_seconds`. The dashboards in
deploy/helm/swarmforge/files/observability/dashboards use those names.

Labels are kept to small, known sets. Values that come from users (a
model name in a swarm definition) go through `bounded`, so nobody can
create an unbounded number of time series by inventing names. No metric
carries an org, user, run or request id.

Instruments are created against the global meter provider's proxy, so
they cost next to nothing until `setup_telemetry` installs a real one.
"""

from __future__ import annotations

import threading

from opentelemetry import metrics

_meter = metrics.get_meter("swarmforge")

# Latency buckets in seconds: from a fast tool call to a long model turn.
_SECONDS = [0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300]

RUNS_STARTED = _meter.create_counter(
    "swarmforge.runs.started",
    unit="{run}",
    description="Swarm runs started, by what started them (api, github, slack, webhook).",
)
RUNS_FINISHED = _meter.create_counter(
    "swarmforge.runs.finished",
    unit="{run}",
    description="Swarm runs that reached a final status, by status.",
)
AGENT_TURN_DURATION = _meter.create_histogram(
    "swarmforge.agent.turn.duration",
    unit="s",
    description="One agent's whole turn: every model call and tool call in it.",
    explicit_bucket_boundaries_advisory=_SECONDS,
)
LLM_DURATION = _meter.create_histogram(
    "gen_ai.client.operation.duration",
    unit="s",
    description="One model call (OpenTelemetry GenAI semantic conventions).",
    explicit_bucket_boundaries_advisory=_SECONDS,
)
LLM_TOKENS = _meter.create_counter(
    "swarmforge.llm.tokens",
    unit="{token}",
    description="Tokens used by model calls, by model and type (input, output).",
)
TOOL_CALL_DURATION = _meter.create_histogram(
    "swarmforge.tool.call.duration",
    unit="s",
    description="One tool call, by tool and outcome (ok, error, timeout, unknown_tool).",
    explicit_bucket_boundaries_advisory=_SECONDS,
)
RATE_LIMITED = _meter.create_counter(
    "swarmforge.ratelimit.rejected",
    unit="{request}",
    description="Requests refused with 429, by limit (api, webhook).",
)
AUDIT_EVENTS = _meter.create_counter(
    "swarmforge.audit.events",
    unit="{event}",
    description="Audit events written, by action and outcome.",
)
SIGNUPS = _meter.create_counter(
    "swarmforge.signups",
    unit="{signup}",
    description="Sign-ups (app/api/signup_guard.py), by kind, outcome and refusal reason.",
)
AUDIT_WRITE_FAILURES = _meter.create_counter(
    "swarmforge.audit.write_failures",
    unit="{event}",
    description="Audit events that could not be written.",
)

# -- keeping label values bounded --------------------------------------
_MAX_VALUES = 100
_MAX_LENGTH = 80
_seen: dict[str, set[str]] = {}
_seen_lock = threading.Lock()


def bounded(kind: str, value: str | None) -> str:
    """`value` as a label, or "other" once `kind` already has
    _MAX_VALUES distinct values in this process."""
    if not value:
        return "none"
    value = value[:_MAX_LENGTH]
    with _seen_lock:
        values = _seen.setdefault(kind, set())
        if value in values:
            return value
        if len(values) >= _MAX_VALUES:
            return "other"
        values.add(value)
        return value


def model_label(model: str | None) -> str:
    return bounded("model", model)


def provider_label(model: str | None) -> str:
    """The vendor part of a litellm model string ("openai/gpt-5" -> "openai")."""
    if not model or "/" not in model:
        return "default"
    return bounded("provider", model.split("/", 1)[0])
