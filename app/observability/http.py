"""Request ids and the API's access log, as plain ASGI middleware (so it
doesn't buffer streamed responses such as the run events stream).

Every request gets an id: the caller's `X-Request-ID` if it's a short,
plain token, otherwise a new one. It's returned in the `X-Request-ID`
response header, put on every log line written while the request is
handled, and on the request's trace span — so a user's "it failed, here's
the request id" leads straight to the logs and the trace.

The access log line has the method, the route *template*
(`/v1/runs/{run_id}`, never the raw path, which for inbound webhooks
holds a secret token), the status and the duration. Successful health
probes aren't logged.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from typing import Any

from app.observability.logs import request_id_var

access_logger = logging.getLogger("swarmforge.access")

HEADER = "x-request-id"
_VALID_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_PROBES = frozenset({"/healthz", "/readyz"})


def _incoming_id(scope: dict) -> str | None:
    for name, value in scope.get("headers") or []:
        if name == HEADER.encode():
            text = value.decode("latin-1").strip()
            return text if _VALID_ID.match(text) else None
    return None


def route_template(scope: dict) -> str:
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else "<unmatched>"


class RequestContextMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        request_id = _incoming_id(scope) or uuid.uuid4().hex
        token = request_id_var.set(request_id)
        _tag_span(request_id)
        started = time.perf_counter()
        status = 500

        async def send_with_id(message: dict) -> None:
            nonlocal status
            if message.get("type") == "http.response.start":
                status = int(message.get("status", 500))
                headers = list(message.get("headers") or [])
                headers.append((HEADER.encode(), request_id.encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            path = scope.get("path", "")
            if not (path in _PROBES and status < 400):
                duration_ms = round((time.perf_counter() - started) * 1000, 1)
                access_logger.log(
                    logging.WARNING if status >= 500 else logging.INFO,
                    "%s %s %s %sms",
                    scope.get("method", ""),
                    route_template(scope),
                    status,
                    duration_ms,
                    extra={
                        "http_method": scope.get("method", ""),
                        "http_route": route_template(scope),
                        "http_status": status,
                        "duration_ms": duration_ms,
                    },
                )
            request_id_var.reset(token)


def _tag_span(request_id: str) -> None:
    try:
        from opentelemetry import trace
    except ImportError:  # pragma: no cover
        return
    span = trace.get_current_span()
    if span.is_recording():
        span.set_attribute("swarmforge.request_id", request_id)
