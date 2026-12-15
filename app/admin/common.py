"""What the admin back ends share."""

from __future__ import annotations

import httpx


class AdminNotConfigured(RuntimeError):
    """The credential this part of the admin API needs isn't set up.
    The message says which setting is missing."""


class UpstreamError(RuntimeError):
    """A tool (Zitadel, Grafana, Temporal) refused or failed. `status`
    is its HTTP status (0 when it couldn't be reached); the message is
    the tool's own short message, never the request."""

    def __init__(self, service: str, status: int, message: str):
        self.service = service
        self.status = status
        super().__init__(f"{service}: {message}")


class AdminConflict(RuntimeError):
    """The change can't be made as asked (removing the last system
    admin, a provider that already exists, ...)."""


class AdminNotFound(LookupError):
    pass


def read_token(path: str | None, setting: str, what: str) -> str:
    """The token in the file at `path`, read on every call so replacing
    the file rotates it."""
    if not path:
        raise AdminNotConfigured(f"{what} isn't set up on this server ({setting} is not set)")
    try:
        with open(path, encoding="utf-8") as f:
            token = f.read().strip()
    except OSError as exc:
        raise AdminNotConfigured(
            f"{what}: the token file ({setting}) can't be read: {exc.strerror}"
        ) from exc
    if not token:
        raise AdminNotConfigured(f"{what}: the token file ({setting}) is empty")
    return token


def error_message(response: httpx.Response, service: str) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"{service} returned {response.status_code}"
    message = None
    if isinstance(body, dict):
        message = body.get("message") or body.get("error")
    return str(message or f"{service} returned {response.status_code}")[:300]
