"""Standard HTTP security headers on every API response.

The API serves JSON to programs, not pages to browsers, so most of these
are belt-and-braces: they stop a response from being sniffed as HTML,
framed, cached by a shared proxy, or leaking the URL in a Referer. The
interactive docs pages (`/docs`, `/redoc`) need scripts and styles from a
CDN, so they don't get the strict Content-Security-Policy.

HSTS is only sent when `SWARMFORGE_HSTS_MAX_AGE_SECONDS` is set above 0,
because it only belongs on a deployment that's actually served over
HTTPS (usually behind a TLS-terminating proxy).
"""

from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
ASGIApp = Callable[
    [Scope, Callable[[], Awaitable[Message]], Callable[[Message], Awaitable[None]]], Awaitable[None]
]  # noqa: E501

_DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")
# app/api/routers/deployment.py's static admin page: inline script/style,
# but same-origin only (no CDN, unlike the docs pages above) — a tighter
# exception than _DOCS_PATHS, not the same blanket one.
_ADMIN_PAGE_PATHS = ("/admin/deployment",)

BASE_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "permissions-policy": "geolocation=(), microphone=(), camera=()",
    "cross-origin-resource-policy": "same-origin",
}
API_CSP = "default-src 'none'; frame-ancestors 'none'"
ADMIN_PAGE_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "connect-src 'self'; frame-ancestors 'none'"
)


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp, hsts_max_age_seconds: int = 0) -> None:
        self.app = app
        self.hsts_max_age_seconds = hsts_max_age_seconds

    async def __call__(
        self,
        scope: Scope,
        receive: Callable[[], Awaitable[Message]],
        send: Callable[[Message], Awaitable[None]],
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")
        is_docs = path.startswith(_DOCS_PATHS)
        is_admin_page = path.startswith(_ADMIN_PAGE_PATHS)

        async def _send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                extra = dict(BASE_HEADERS)
                if not is_docs:
                    extra["content-security-policy"] = ADMIN_PAGE_CSP if is_admin_page else API_CSP
                    extra["cache-control"] = "no-store"
                if self.hsts_max_age_seconds > 0:
                    extra["strict-transport-security"] = (
                        f"max-age={self.hsts_max_age_seconds}; includeSubDomains"
                    )
                for name, value in extra.items():
                    if name.encode() not in present:
                        headers.append((name.encode(), value.encode()))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, _send)
