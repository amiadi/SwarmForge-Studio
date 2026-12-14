"""OpenTelemetry setup for the API and the worker.

Turned on by the standard OpenTelemetry environment variables, so the same
image works with or without a monitoring stack:

  OTEL_EXPORTER_OTLP_TRACES_ENDPOINT   traces, OTLP over HTTP (e.g. Tempo:
                                       http://tempo:4318/v1/traces)
  OTEL_EXPORTER_OTLP_METRICS_ENDPOINT  metrics, OTLP over HTTP (e.g.
                                       Prometheus' own OTLP receiver:
                                       http://prometheus:9090/api/v1/otlp/v1/metrics)
  OTEL_EXPORTER_OTLP_ENDPOINT          both, with the standard /v1/... paths
  OTEL_SDK_DISABLED=true               everything off
  OTEL_SERVICE_NAME, OTEL_RESOURCE_ATTRIBUTES, OTEL_TRACES_SAMPLER(_ARG),
  OTEL_METRIC_EXPORT_INTERVAL          as the OpenTelemetry spec defines them

and two of our own:

  SWARMFORGE_LOKI_URL                  logs to Loki (app/observability/loki.py)
  SWARMFORGE_TEMPORAL_METRICS_BIND     host:port where the worker's Temporal
                                       SDK serves its metrics for Prometheus

What a span may hold is deliberately narrow: no prompt, model output,
tool argument or result, credential, query string, or the token in a
webhook URL (`scrub_path`). Database spans carry SQL with placeholders,
never the bound values.
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import socket
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

SERVICE_NAMESPACE = "swarmforge"

# Paths whose segments are secrets: replaced before a span records them.
_SECRET_PATHS = [
    (re.compile(r"^(/v1/webhooks/trigger/)[^/]+"), r"\1{token}"),
]
# Probes would otherwise be most of the traces.
EXCLUDED_URLS = "healthz,readyz"

_state: dict[str, Any] = {
    "service": None,
    "tracer_provider": None,
    "meter_provider": None,
    "loki_handler": None,
    "temporal_runtime": None,
    "httpx": False,
}


def _env_true(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def signal_enabled(signal: str) -> bool:
    """Whether `signal` ("traces" or "metrics") has somewhere to go."""
    if _env_true("OTEL_SDK_DISABLED"):
        return False
    if os.environ.get(f"OTEL_{signal.upper()}_EXPORTER", "").strip().lower() == "none":
        return False
    return bool(
        os.environ.get(f"OTEL_EXPORTER_OTLP_{signal.upper()}_ENDPOINT")
        or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    )


def telemetry_enabled() -> bool:
    return signal_enabled("traces") or signal_enabled("metrics")


def scrub_path(path: str) -> str:
    for pattern, replacement in _SECRET_PATHS:
        path = pattern.sub(replacement, path)
    return path


def _scrub_server_span(span: Any, scope: dict) -> None:
    """FastAPI instrumentation's request hook: runs right after the span
    has taken the request's attributes, so it can overwrite them."""
    if span is None or not span.is_recording():
        return
    path = scope.get("path") or ""
    clean = scrub_path(path)
    for key in ("url.path", "http.target"):
        span.set_attribute(key, clean)
    # Query strings can carry an OAuth code or state; keep none of them.
    span.set_attribute("url.query", "")
    if clean != path:
        span.update_name(f"{scope.get('method', 'HTTP')} {clean}")


def _scrub_client_span(span: Any, request: Any) -> None:
    """httpx instrumentation's request hook: the outgoing URL without its
    query string (provider and connector APIs can take tokens there)."""
    if span is None or not span.is_recording():
        return
    try:
        url = request.url if hasattr(request, "url") else request[1]
        parts = urlsplit(str(url))
        span.set_attribute("url.full", f"{parts.scheme}://{parts.netloc}{parts.path}")
    except Exception:  # noqa: BLE001 - never break a request over telemetry
        pass


def _resource(service: str) -> Any:
    from opentelemetry.sdk.resources import Resource

    attributes = {
        "service.name": os.environ.get("OTEL_SERVICE_NAME") or service,
        "service.namespace": SERVICE_NAMESPACE,
        "service.instance.id": socket.gethostname(),
    }
    try:
        from importlib.metadata import version

        attributes["service.version"] = version("swarmforge-studio")
    except Exception:  # noqa: BLE001 - not installed as a package (tests)
        pass
    return Resource.create(attributes)


def setup_telemetry(
    service: str,
    *,
    span_exporter: Any = None,
    metric_reader: Any = None,
) -> bool:
    """Configures tracing and metrics export for this process, once.
    Returns whether anything was turned on. `span_exporter` and
    `metric_reader` replace the OTLP ones (tests)."""
    if _state["service"] is not None:
        return _state["tracer_provider"] is not None or _state["meter_provider"] is not None
    _state["service"] = service
    # The stable HTTP semantic conventions (http.server.request.duration in
    # seconds, http.route...), which the dashboards are built on.
    os.environ.setdefault("OTEL_SEMCONV_STABILITY_OPT_IN", "http")

    _setup_loki(service)

    traces = span_exporter is not None or signal_enabled("traces")
    metrics_on = metric_reader is not None or signal_enabled("metrics")
    if not (traces or metrics_on):
        return False

    from opentelemetry import metrics, trace

    resource = _resource(service)
    if traces:
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

        tracer_provider = TracerProvider(resource=resource)
        if span_exporter is not None:
            tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))
        else:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(tracer_provider)
        _state["tracer_provider"] = tracer_provider
    if metrics_on:
        from opentelemetry.sdk.metrics import MeterProvider

        if metric_reader is None:
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
                OTLPMetricExporter,
            )
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

            metric_reader = PeriodicExportingMetricReader(OTLPMetricExporter())
        meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
        metrics.set_meter_provider(meter_provider)
        _state["meter_provider"] = meter_provider

    _instrument_httpx()
    atexit.register(shutdown_telemetry)
    logger.info(
        "telemetry on",
        extra={"traces": traces, "metrics": metrics_on, "service_name": service},
    )
    return True


def _setup_loki(service: str) -> None:
    url = os.environ.get("SWARMFORGE_LOKI_URL", "").strip()
    if not url or _env_true("OTEL_SDK_DISABLED"):
        return
    from app.observability.loki import LokiHandler

    handler = LokiHandler(url, service)
    logging.getLogger().addHandler(handler)
    _state["loki_handler"] = handler
    atexit.register(shutdown_telemetry)


def _instrument_httpx() -> None:
    if _state["httpx"]:
        return
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    except ImportError:  # pragma: no cover - a dependency
        return
    HTTPXClientInstrumentor().instrument(
        request_hook=_scrub_client_span, async_request_hook=_async_scrub_client_span
    )
    _state["httpx"] = True


async def _async_scrub_client_span(span: Any, request: Any) -> None:
    _scrub_client_span(span, request)


def instrument_fastapi(app: Any) -> None:
    """Traces and measures every request (route templates only)."""
    if not telemetry_enabled() and _state["tracer_provider"] is None:
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(
        app,
        excluded_urls=EXCLUDED_URLS,
        server_request_hook=_scrub_server_span,
        exclude_spans=["receive", "send"],
    )


def instrument_sqlalchemy(engine: Any) -> None:
    """Database spans for an AsyncEngine (statements with placeholders)."""
    if _state["tracer_provider"] is None:
        return
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    instrumentor = SQLAlchemyInstrumentor()
    if instrumentor.is_instrumented_by_opentelemetry:
        return
    instrumentor.instrument(engine=getattr(engine, "sync_engine", engine), enable_commenter=False)


def temporal_interceptors() -> list[Any]:
    """Carries the trace from the API's "start workflow" through the
    workflow and its activities, when tracing is on."""
    if _state["tracer_provider"] is None:
        return []
    from temporalio.contrib.opentelemetry import TracingInterceptor

    return [TracingInterceptor()]


def temporal_runtime() -> Any:
    """A Temporal runtime that serves the SDK's own metrics (task queue
    latency, activity and workflow outcomes, poller health...) for
    Prometheus on SWARMFORGE_TEMPORAL_METRICS_BIND, or None."""
    bind = os.environ.get("SWARMFORGE_TEMPORAL_METRICS_BIND", "").strip()
    if not bind or _env_true("OTEL_SDK_DISABLED"):
        return None
    if _state["temporal_runtime"] is None:
        from temporalio.runtime import PrometheusConfig, Runtime, TelemetryConfig

        _state["temporal_runtime"] = Runtime(
            telemetry=TelemetryConfig(
                # The SDK labels its own metrics service_name="temporal-core-sdk";
                # Prometheus tells the worker apart by its scrape job.
                metrics=PrometheusConfig(bind_address=bind, durations_as_seconds=True),
            )
        )
    return _state["temporal_runtime"]


def shutdown_telemetry() -> None:
    """Flushes what's buffered (spans, metrics, log lines). Idempotent."""
    for key in ("tracer_provider", "meter_provider"):
        provider = _state.get(key)
        if provider is not None:
            try:
                provider.shutdown()
            except Exception:  # noqa: BLE001 - shutting down anyway
                pass
            _state[key] = None
    handler = _state.get("loki_handler")
    if handler is not None:
        logging.getLogger().removeHandler(handler)
        handler.close()
        _state["loki_handler"] = None


def reset_for_tests() -> None:
    shutdown_telemetry()
    if _state["httpx"]:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor().uninstrument()
    _state.update(service=None, temporal_runtime=None, httpx=False)
