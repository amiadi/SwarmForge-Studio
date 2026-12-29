"""The web interface for users and organizations, served at `/app`.

The interface is a single-page app (web/, React + TypeScript, built by
Vite to web/dist) served by the API itself, from the same address: no
second host, certificate or DNS name, and no cross-origin calls (the
interface calls `/v1/*` on its own origin). It signs people in with
Zitadel directly (Authorization Code + PKCE, a public client; no client
secret exists to leak) and sends the access token on every call, like
any other API client; nothing here handles a password or a token.

- `GET /app/config.json`: what the interface needs to start a sign-in:
  Zitadel's address, the client id, the scopes (each org role asked for
  by name, see app/api/auth.py's ROLE_SCOPES).
- `GET /app/...`: the built files; any other path under /app gets
  index.html, so a reload on /app/runs/<id> opens that page.
- `GET /`: sends a browser to /app/.

Its Content-Security-Policy allows scripts and styles from this origin
only (Vite puts none inline), and network calls to this origin and to
Zitadel's. When the system admin turns on an outside check for sign-up
(Turnstile or reCAPTCHA), that service's script and frame are allowed
too.
"""

from __future__ import annotations

import mimetypes
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

from app.api import signup_guard
from app.api.auth import ROLE_SCOPES
from app.api.config import Settings, get_settings

router = APIRouter(include_in_schema=False)

PREFIX = "/app"
SCOPES = (
    f"openid profile email {ROLE_SCOPES} "
    "urn:zitadel:iam:user:resourceowner urn:zitadel:iam:org:project:id:zitadel:aud"
)
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def authority(settings: Settings, request: Request) -> str:
    """Zitadel's address as the browser reaches it: its public address
    (`SWARMFORGE_ZITADEL_PUBLIC_URL`, else the issuer). On the dev stack,
    whose issuer is http://localhost:8081, a browser on another machine
    reaches Zitadel at this host's own address instead, the same way
    /admin/deployment does."""
    base = (settings.zitadel_public_url or settings.zitadel_issuer).rstrip("/")
    parts = urlsplit(base)
    host = request.url.hostname or ""
    if parts.hostname in _LOOPBACK and host and host not in _LOOPBACK:
        netloc = f"{host}:{parts.port}" if parts.port else host
        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    return base


# The outside sign-up check's script and frame (app/api/signup_guard.py),
# allowed only when the system admin turned one on.
CAPTCHA_SOURCES = {
    "turnstile": ("https://challenges.cloudflare.com", "https://challenges.cloudflare.com"),
    "recaptcha": (
        "https://www.google.com/recaptcha/ https://www.gstatic.com/recaptcha/",
        "https://www.google.com/recaptcha/ https://recaptcha.google.com/recaptcha/",
    ),
}


def content_security_policy(zitadel: str, captcha: str | None = None) -> str:
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(zitadel))
    scripts, frames = CAPTCHA_SOURCES.get(captcha or "", ("", ""))
    frame_src = f"frame-src {frames}; " if frames else ""
    return (
        f"default-src 'none'; script-src 'self' {scripts}".rstrip()
        + "; style-src 'self'; img-src 'self' data:; "
        f"font-src 'self'; connect-src 'self' {origin}; manifest-src 'self'; {frame_src}"
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )


def _dist() -> Path | None:
    path = Path(get_settings().web_dir)
    return path if (path / "index.html").is_file() else None


def _headers(request: Request, cache: str) -> dict[str, str]:
    settings = get_settings()
    offered = signup_guard.captcha_offered(settings) if settings.signup_enabled else None
    return {
        "content-security-policy": content_security_policy(
            authority(settings, request), offered[0] if offered else None
        ),
        "cache-control": cache,
    }


@router.get("/")
async def root() -> Response:
    return RedirectResponse(f"{PREFIX}/", status_code=307)


@router.get(PREFIX)
async def app_without_slash() -> Response:
    return RedirectResponse(f"{PREFIX}/", status_code=307)


@router.get(f"{PREFIX}/config.json")
async def web_config(request: Request) -> JSONResponse:
    settings = get_settings()
    client_id = settings.web_client_id or settings.zitadel_login_client_id
    return JSONResponse(
        {
            "authority": authority(settings, request),
            "client_id": client_id,
            "scopes": SCOPES.split(),
            # The longest agent turn a swarm may allow, for its form.
            "max_turn_timeout_seconds": settings.max_turn_timeout_seconds,
            # Says why sign-in can't start, for the interface to show.
            "error": None
            if client_id
            else "This server has no sign-in app for the web interface yet "
            "(SWARMFORGE_WEB_CLIENT_ID). Run the installer again, or "
            "deploy/ensure_login_app.py on a dev stack.",
        },
        headers={"cache-control": "no-store"},
    )


@router.get(PREFIX + "/{path:path}")
async def web_files(path: str, request: Request) -> Response:
    dist = _dist()
    if dist is None:
        raise HTTPException(
            status_code=404,
            detail="the web interface isn't built on this server (web/dist is missing)",
        )
    root = os.path.realpath(dist)
    if path:
        # Only files inside the built interface, whatever the path says
        # ("../", symlinks): normalized, then checked against the root.
        candidate = os.path.normpath(os.path.realpath(os.path.join(root, path)))
        if candidate.startswith(root + os.sep) and os.path.isfile(candidate):
            # Vite names every built asset by its content's hash, so it
            # never changes; everything else is checked each time.
            immutable = os.path.dirname(candidate) == os.path.join(root, "assets")
            name = os.path.basename(candidate)
            media_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
            return FileResponse(
                candidate,
                media_type=media_type,
                headers=_headers(
                    request,
                    "public, max-age=31536000, immutable" if immutable else "no-cache",
                ),
            )
        if path.startswith("assets/"):
            raise HTTPException(status_code=404, detail="no such file")
    return FileResponse(
        os.path.join(root, "index.html"),
        media_type="text/html",
        headers=_headers(request, "no-cache"),
    )
