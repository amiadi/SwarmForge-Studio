"""Authentication and RBAC for the API, backed by self-hosted Zitadel.

Zitadel is the OIDC issuer; this module never handles a password or
issues a token itself — it only verifies a bearer access token Zitadel
already issued, the same way any OIDC resource server does: fetch
Zitadel's JWKS, check the token's signature and standard claims, and read
the org/role claims Zitadel puts on the token.

Two Zitadel-specific claims carry what `app/api` needs:
- `urn:zitadel:iam:user:resourceowner:id` — the id of the org (Zitadel
  "Organization") the user belongs to. This is `AuthContext.org_id`, and
  is what every swarm/run is scoped by for tenant isolation.
- `urn:zitadel:iam:org:project:roles` — `{role_name: {org_id: org_name}}`
  for every org-scoped role grant the user has, from this app's Zitadel
  Project. This app defines three roles — admin > editor > viewer — set
  up as Zitadel Project roles and granted to users per organization.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.config import get_settings

_RESOURCE_OWNER_CLAIM = "urn:zitadel:iam:user:resourceowner:id"
_PROJECT_ROLES_CLAIM = "urn:zitadel:iam:org:project:roles"

ROLE_RANK = {"viewer": 0, "editor": 1, "admin": 2}

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthContext:
    user_id: str
    org_id: str
    roles: frozenset[str]

    def has_role_at_least(self, minimum: str) -> bool:
        required = ROLE_RANK[minimum]
        return any(ROLE_RANK.get(role, -1) >= required for role in self.roles)


PERSONAL_ORG_PREFIX = "personal:"


def personal_org_id(user_id: str) -> str:
    """The scope used as `org_id` for a user who belongs to no org."""
    return f"{PERSONAL_ORG_PREFIX}{user_id}"


@lru_cache(maxsize=1)
def _jwks_client_for(jwks_url: str, host_header: str | None) -> jwt.PyJWKClient:
    headers = {"Host": host_header} if host_header else None
    return jwt.PyJWKClient(jwks_url, headers=headers)


def decode_access_token(token: str) -> AuthContext:
    """Verifies `token`'s signature against Zitadel's JWKS and pulls the
    org/role claims out of it. Raises `jwt.InvalidTokenError` (or a
    subclass) on anything wrong — expired, bad signature, wrong issuer,
    missing claims.
    """
    settings = get_settings()
    jwks_client = _jwks_client_for(settings.jwks_url(), settings.jwks_host_header())
    signing_key = jwks_client.get_signing_key_from_jwt(token)

    claims = jwt.decode(
        token,
        signing_key.key,
        algorithms=["RS256"],
        issuer=settings.trusted_issuers(),
        audience=settings.zitadel_audience,
        options={"verify_aud": settings.zitadel_audience is not None},
    )

    user_id = claims.get("sub")
    if not user_id:
        raise jwt.InvalidTokenError("token is missing the 'sub' claim")

    org_id = claims.get(_RESOURCE_OWNER_CLAIM)
    if not org_id:
        # Phase 8: a user who isn't part of any org can still sign in and
        # use what needs no org role (their own service connections,
        # app/api/routers/integrations.py). They get a personal scope of
        # their own and no roles, so every org-scoped, role-checked
        # endpoint still refuses them.
        return AuthContext(user_id=user_id, org_id=personal_org_id(user_id), roles=frozenset())

    roles = frozenset((claims.get(_PROJECT_ROLES_CLAIM) or {}).keys())
    return AuthContext(user_id=user_id, org_id=org_id, roles=roles)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> AuthContext:
    if credentials is None:
        raise HTTPException(status_code=401, detail="missing bearer token")
    try:
        return decode_access_token(credentials.credentials)
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=401, detail=f"invalid token: {exc}") from exc


def require_role(minimum: str) -> Callable[..., Awaitable[AuthContext]]:
    """A FastAPI dependency factory: `Depends(require_role("editor"))`
    resolves to the caller's `AuthContext` if they hold `minimum` role or
    higher (admin > editor > viewer) for their org, else 403s. A refusal
    is written to the audit log (Phase 5) as `authz.denied`.
    """

    async def _check(
        request: Request, user: AuthContext = Depends(get_current_user)
    ) -> AuthContext:
        if not user.has_role_at_least(minimum):
            from app.security.audit import OUTCOME_DENIED, audit_user_action

            await audit_user_action(
                request,
                user,
                "authz.denied",
                outcome=OUTCOME_DENIED,
                details={"method": request.method, "path": request.url.path, "required": minimum},
            )
            raise HTTPException(
                status_code=403, detail=f"requires at least {minimum!r} role, has {user.roles!r}"
            )
        return user

    return _check


def is_personal(user: AuthContext) -> bool:
    return user.org_id.startswith(PERSONAL_ORG_PREFIX)


def require_role_or_personal(minimum: str) -> Callable[..., Awaitable[AuthContext]]:
    """Like `require_role(minimum)`, but a user who belongs to no org is
    let through too: in their own `personal:<user id>` scope they're the
    only member, so they manage what's in it themselves.
    """
    role_check = require_role(minimum)

    async def _check(
        request: Request, user: AuthContext = Depends(get_current_user)
    ) -> AuthContext:
        if is_personal(user):
            return user
        return await role_check(request, user)

    return _check
