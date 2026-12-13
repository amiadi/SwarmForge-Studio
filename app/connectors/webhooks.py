"""Generic (non-vendor-specific) inbound and outbound webhooks.

Inbound: an external system that isn't a human with a Zitadel login
(a CI pipeline, another SaaS) triggers a run by presenting a bearer
token tied to one `Connection` (kind="webhook_inbound"), instead of an
OIDC access token. Only the token's sha256 is stored
(`Connection.token_hash`) — the raw token is shown once, at creation,
and can't be retrieved again, the same handling as any other
look-up-by-presented-secret API key.

Outbound: when a run finishes, POST its result to a configured
`Connection` (kind="webhook_outbound") callback URL — best-effort,
fire-and-forget; a failed delivery doesn't fail the run itself (see
`app.api.service._notify_webhook`).
"""

import hashlib
import secrets

import httpx


def generate_webhook_token() -> str:
    return secrets.token_urlsafe(32)


def hash_webhook_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def deliver_webhook(url: str, payload: dict, timeout: float = 10.0) -> None:
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(url, json=payload)
        response.raise_for_status()
