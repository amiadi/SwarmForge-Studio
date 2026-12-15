"""Structured logging: one JSON object per line on stdout.

Every line carries the time (UTC, ISO 8601), level, logger, message and
service name, plus — when there is one — the request id of the HTTP
request being served and the trace and span ids of the current
OpenTelemetry span, so a log line in Loki links straight to its trace in
Tempo. Fields passed with `logger.info(..., extra={...})` are added as
they are.

Credentials stay out: messages and tracebacks are already scrubbed when a
record is created (app/security/redaction.py, installed here too), and
string `extra` fields are scrubbed again when they're written.

Settings (environment):
  SWARMFORGE_LOG_FORMAT  json (default) | text
  SWARMFORGE_LOG_LEVEL   DEBUG | INFO (default) | WARNING | ERROR
"""

from __future__ import annotations

import json
import logging
import os
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

from opentelemetry import trace as _otel_trace

try:
    from temporalio import workflow as _temporal_workflow
except ImportError:  # pragma: no cover - temporalio is a dependency
    _temporal_workflow = None  # type: ignore[assignment]

from app.security.redaction import install_log_redaction, redact

# The id of the HTTP request being handled (app/observability/http.py).
request_id_var: ContextVar[str | None] = ContextVar("swarmforge_request_id", default=None)

# Attributes every LogRecord has; anything else on a record came from
# `extra=` and is written as its own field.
_STANDARD_ATTRS = frozenset(
    logging.LogRecord("x", logging.INFO, "x", 0, "x", None, None).__dict__
) | {"message", "asctime", "taskName"}

# Loggers that are noisy at INFO and say nothing an operator needs.
_QUIET_LOGGERS = {
    "httpx": logging.WARNING,
    "httpcore": logging.WARNING,
    "LiteLLM": logging.WARNING,
    "litellm": logging.WARNING,
    "temporalio.activity": logging.INFO,
    "temporalio.workflow": logging.INFO,
}

_HANDLER_MARK = "_swarmforge_handler"


def _in_workflow_sandbox() -> bool:
    if _temporal_workflow is None:
        return False
    try:
        return bool(_temporal_workflow.unsafe.in_sandbox())
    except Exception:
        return False


def _trace_ids() -> tuple[str | None, str | None]:
    """The current span's trace and span ids, if there is a span.

    Never raises: a log line is written even when the ids can't be read.
    Inside a Temporal workflow sandbox (a record logged by the SDK about a
    failed workflow activation, say) there's no span to read, and touching
    OpenTelemetry there can trip the sandbox's restrictions, which used to
    turn the record into a "--- Logging error ---" and hide the real
    exception it carried.
    """
    if _in_workflow_sandbox():
        return None, None
    try:
        context = _otel_trace.get_current_span().get_span_context()
    except Exception:
        return None, None
    if not context.is_valid:
        return None, None
    return format(context.trace_id, "032x"), format(context.span_id, "016x")


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [_json_safe(v) for v in value]
    return redact(str(value))


class JsonFormatter(logging.Formatter):
    """Formats a record as one line of JSON."""

    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "service": self.service,
        }
        request_id = request_id_var.get()
        if request_id:
            data["request_id"] = request_id
        trace_id, span_id = _trace_ids()
        if trace_id:
            data["trace_id"] = trace_id
            data["span_id"] = span_id
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_") and key not in data:
                data[key] = _json_safe(value)
        if record.exc_info and not record.exc_text:
            # The redaction factory normally fills exc_text already.
            record.exc_text = redact(self.formatException(record.exc_info))
        if record.exc_text:
            data["exception"] = record.exc_text
        if record.stack_info:
            data["stack"] = redact(self.formatStack(record.stack_info))
        return json.dumps(data, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    """Plain text for local development, with the same ids appended."""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        ids = []
        request_id = request_id_var.get()
        if request_id:
            ids.append(f"request_id={request_id}")
        trace_id, _ = _trace_ids()
        if trace_id:
            ids.append(f"trace_id={trace_id}")
        return f"{line} [{' '.join(ids)}]" if ids else line


def log_format() -> str:
    value = os.environ.get("SWARMFORGE_LOG_FORMAT", "json").strip().lower()
    return value if value in ("json", "text") else "json"


def log_level() -> int:
    name = os.environ.get("SWARMFORGE_LOG_LEVEL", "INFO").strip().upper()
    level = logging.getLevelName(name)
    return level if isinstance(level, int) else logging.INFO


class _StdoutHandler(logging.StreamHandler):
    """Writes to whatever sys.stdout is at the time of each record, so a
    swapped stdout (a test runner's capture) never leaves it writing to a
    closed stream."""

    def __init__(self, stream: Any = None) -> None:
        super().__init__(stream or sys.stdout)
        self._fixed = stream is not None

    def emit(self, record: logging.LogRecord) -> None:
        if not self._fixed:
            self.stream = sys.stdout
        super().emit(record)


def configure_logging(service: str, stream: Any = None) -> logging.Handler:
    """Sends every log record to one stdout handler with the chosen format.
    Safe to call more than once: it replaces only the handler it added
    before. Uvicorn's own loggers are routed through it too, so the
    server's lines come out in the same format.
    """
    install_log_redaction()
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARK, False):
            root.removeHandler(handler)
    handler = _StdoutHandler(stream)
    handler.setFormatter(JsonFormatter(service) if log_format() == "json" else TextFormatter())
    setattr(handler, _HANDLER_MARK, True)
    root.addHandler(handler)
    root.setLevel(log_level())

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv = logging.getLogger(name)
        uv.handlers.clear()
        uv.propagate = True
    # The access log in app/observability/http.py replaces uvicorn's: it
    # has the route template (never a raw path, which can hold a webhook
    # token), the duration and the request id.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    for name, level in _QUIET_LOGGERS.items():
        logging.getLogger(name).setLevel(max(level, log_level()))
    return handler
