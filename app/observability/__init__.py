"""Observability (Phase 6): structured logs, OpenTelemetry traces and
metrics, for the API and the worker.

- `configure_logging(service)` makes every log line one JSON object on
  stdout (or plain text with SWARMFORGE_LOG_FORMAT=text), carrying the
  request id and the current trace and span ids.
- `setup_telemetry(service)` turns on tracing, metrics and log export over
  OTLP when an OTLP endpoint is configured (the standard
  OTEL_EXPORTER_OTLP_*ENDPOINT variables); without one it does nothing,
  so a local run or a test needs no collector.
- `app.observability.metrics` holds the platform's own metrics.

What never leaves the process: prompts, model output, tool arguments and
results, credentials, and the secret part of a webhook URL. See
docs/observability/README.md for what is recorded and where it goes.
"""

from app.observability.logs import configure_logging, request_id_var
from app.observability.telemetry import (
    instrument_fastapi,
    instrument_sqlalchemy,
    setup_telemetry,
    shutdown_telemetry,
    telemetry_enabled,
    temporal_interceptors,
    temporal_runtime,
)

__all__ = [
    "configure_logging",
    "instrument_fastapi",
    "instrument_sqlalchemy",
    "request_id_var",
    "setup_telemetry",
    "shutdown_telemetry",
    "telemetry_enabled",
    "temporal_interceptors",
    "temporal_runtime",
]
