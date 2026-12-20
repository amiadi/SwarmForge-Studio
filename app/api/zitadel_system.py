"""Calls Zitadel's System API to register a new domain live, with no
container restart — what powers `POST /v1/deployment/domains`
(app/api/routers/deployment.py).

**Why a dedicated system user, not a human admin's password or a hash
of it.** A hash of a password is still the password, as far as
authentication goes — anyone (or anything) holding it can authenticate
as that admin, with every permission they have, for as long as that
password stays valid, and the API would have to store it (or the hash)
somewhere it can read back, which is exactly the standing secret this
is meant to avoid. Instead:

- This uses Zitadel's own System API, a separate authentication
  surface from normal user/org logins. No password exists for it to
  begin with.
- The credential is a private *signing* key (RS256), generated once
  with `scripts/zitadel_system_key.sh` and never transmitted anywhere,
  including to Zitadel itself — Zitadel only ever receives the matching
  *public* key (via `ZITADEL_SYSTEMAPIUSERS`, see docker-compose.yml),
  which can verify a signature but can't be used to forge one.
- Each call signs a short-lived (1 hour) self-assertion JWT and sends
  that, not the key — there's no bearer secret in flight that a
  network observer or a compromised log could replay past its minute.
- The key file is mounted read-only, is never logged (see
  `_sign_system_assertion` below — it's never included in any log
  record, only the resulting JWT's claims, which hold no secret
  material), and is scoped to exactly this one Zitadel System API
  membership — it can't touch the Docker host, another service, or any
  human account.
- Compare to a (hashed) admin password: that would mean storing
  something that authenticates as a human, with that human's full
  console access (billing, other admins, deleting the instance), not
  scoped to "manage domains." This system user's role (`SYSTEM_OWNER`)
  is still broad on Zitadel's own self-hosted System API (there is no
  narrower built-in role for domain management specifically — see this
  module's tests for how that was verified), but it is at least a
  *different*, purpose-built identity: rotating or revoking it never
  touches any human's login, and nothing else in this deployment uses
  it.

Every field accepted from a caller (the domain) is validated before it
ever reaches Zitadel (`_validate_domain`), and every call this module
makes is written to the audit log by its caller
(`app/api/routers/deployment.py`), the same as any other admin action.
"""

from __future__ import annotations

import json
import logging
import re
import time

import httpx
import jwt

from app.api.config import Settings

logger = logging.getLogger(__name__)

# A bare hostname or IPv4/IPv6 literal, with an optional port — exactly
# what goes in a Host header, nothing else (no scheme, no path, no
# whitespace, no credentials). Zitadel itself re-validates this too, but
# this API should never even forward something that quotes Zitadel's own
# error output full of request internals, let alone send it onward.
_DOMAIN_RE = re.compile(
    r"^(?:\[[0-9a-fA-F:]+\]|[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)$"
)
_MAX_DOMAIN_LENGTH = 253


class SystemApiNotConfigured(RuntimeError):
    """Raised when no system-user key is configured — the caller should
    turn this into a 501/409, not a 500: it's a deployment choice, not a
    bug.
    """


class DomainRejected(ValueError):
    """Raised for a domain that fails validation — the caller should
    turn this into a 422, quoting `str(exc)` (never raw user input
    beyond what's already in the message).
    """


def _validate_domain(domain: str) -> str:
    domain = domain.strip()
    if not domain or len(domain) > _MAX_DOMAIN_LENGTH or not _DOMAIN_RE.match(domain):
        raise DomainRejected(
            "domain must be a bare hostname or IP address, no scheme, "
            "path, port or whitespace"
        )
    return domain


def _sign_system_assertion(user_id: str, private_key: str, audience: str) -> str:
    now = int(time.time())
    claims = {"iss": user_id, "sub": user_id, "aud": audience, "iat": now, "exp": now + 3600}
    return jwt.encode(claims, private_key, algorithm="RS256")


async def add_instance_domain(settings: Settings, domain: str) -> str:
    """Registers `domain` with the running Zitadel instance so it can
    resolve requests (console, login, OIDC discovery/tokens) by that
    Host immediately — no restart. Returns the validated domain on
    success. Raises `SystemApiNotConfigured` if this deployment hasn't
    set up a system user, or `DomainRejected` for bad input; any
    Zitadel-side failure (network, auth, already-registered-elsewhere)
    propagates as `httpx.HTTPStatusError` for the caller to translate.
    """
    domain = _validate_domain(domain)

    if not (
        settings.zitadel_system_user_id
        and settings.zitadel_system_key_path
        and settings.zitadel_system_api_url
    ):
        raise SystemApiNotConfigured(
            "no Zitadel system user is configured (SWARMFORGE_ZITADEL_SYSTEM_*)"
        )

    try:
        with open(settings.zitadel_system_key_path, encoding="utf-8") as f:
            private_key = f.read()
    except OSError as exc:
        raise SystemApiNotConfigured(f"system key file unreadable: {exc}") from exc

    assertion = _sign_system_assertion(
        settings.zitadel_system_user_id, private_key, settings.zitadel_issuer
    )
    headers = {"Authorization": f"Bearer {assertion}", "Content-Type": "application/json"}
    base = settings.zitadel_system_api_url

    async with httpx.AsyncClient(timeout=10.0) as client:
        search = await client.post(
            f"{base}/system/v1/instances/_search", headers=headers, json={}
        )
        search.raise_for_status()
        instances = search.json().get("result", [])
        if len(instances) != 1:
            raise RuntimeError(
                f"expected exactly one Zitadel instance, found {len(instances)} — "
                "this deployment's System API scope doesn't support picking one"
            )
        instance_id = instances[0]["id"]

        add = await client.post(
            f"{base}/system/v1/instances/{instance_id}/domains",
            headers=headers,
            json={"domain": domain},
        )
        add.raise_for_status()

    # `domain` already passed `_validate_domain` above (no control
    # characters, no whitespace — see `_DOMAIN_RE`), but `json.dumps`
    # instead of a bare %s still makes this line immune to log
    # injection even if that validation ever loosens, by construction
    # rather than by relying on this function having checked it.
    logger.info("registered new Zitadel domain %s (instance %s)", json.dumps(domain), instance_id)
    return domain
