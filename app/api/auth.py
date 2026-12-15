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
  Project. This app defines three org roles — admin > editor > viewer —
  set up as Zitadel Project roles and granted to users per organization.

A fourth role, `system_admin`, is not an org role and isn't ranked with
them: it is for whoever runs the deployment itself (its domains, and the
operations tools — Grafana, the Temporal UI — through the same login).
It counts only when granted in the platform org (the seed org,
`Settings.system_admin_org_id`), so no other org's admin can give it to
anyone. An org admin is not a system admin, and a system admin needs an
org role as well for org work. See docs/deployment/sso.md.
"""

import logging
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
SYSTEM_ADMIN_ROLE = "system_admin"
# Every role this app's Zitadel project defines. A sign-in asks for each
# by name (`urn:zitadel:iam:org:project:role:<role>`): the project
# doesn't assert roles by itself, so a token only carries the roles that
# were asked for.
ALL_ROLES = ("admin", "editor", "viewer", SYSTEM_ADMIN_ROLE)
ROLE_SCOPES = " ".join(f"urn:zitadel:iam:org:project:role:{role}" for role in ALL_ROLES)

logger = logging.getLogger(__name__)

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthContext:
    user_id: str
    org_id: str
    roles: frozenset[str]
    # Holds `system_admin`, granted in the platform org (see the module
    # docstring). Not part of `roles`' ranking.
    system_admin: bool = False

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

    role_claim = claims.get(_PROJECT_ROLES_CLAIM) or {}
    if not isinstance(role_claim, dict):
        role_claim = {}
    roles = frozenset(role_claim.keys())
    return AuthContext(
        user_id=user_id,
        org_id=org_id,
        roles=roles,
        system_admin=_is_system_admin(role_claim, settings.system_admin_org_id()),
    )


def _is_system_admin(role_claim: dict, platform_org_id: str | None) -> bool:
    """`system_admin` in the roles claim, granted in the platform org.
    The claim maps each role to {org id: org domain} of the orgs it was
    granted in."""
    granted_in = role_claim.get(SYSTEM_ADMIN_ROLE)
    if granted_in is None:
        return False
    if platform_org_id is None:
        return True
    return isinstance(granted_in, dict) and platform_org_id in granted_in


def warn_if_system_admin_unscoped() -> None:
    """Startup: says so when `system_admin` would count from any org."""
    if get_settings().system_admin_org_id() is None:
        logger.warning(
            "SWARMFORGE_PLATFORM_ORG_ID (or SWARMFORGE_UNLIMITED_ORG_ID) is not set: "
            "the system_admin role counts from any organization. Set it to the seed "
            "organization's id (./install.sh does)."
        )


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


def require_system_admin() -> Callable[..., Awaitable[AuthContext]]:
    """A FastAPI dependency: the caller must be a system admin (the
    `system_admin` role from the platform org — an org admin is not
    enough). A refusal is written to the audit log as `authz.denied`."""

    async def _check(
        request: Request, user: AuthContext = Depends(get_current_user)
    ) -> AuthContext:
        if not user.system_admin:
            from app.security.audit import OUTCOME_DENIED, audit_user_action

            await audit_user_action(
                request,
                user,
                "authz.denied",
                outcome=OUTCOME_DENIED,
                details={
                    "method": request.method,
                    "path": request.url.path,
                    "required": SYSTEM_ADMIN_ROLE,
                },
            )
            raise HTTPException(
                status_code=403,
                detail="requires the system_admin role (a system administrator of this "
                "deployment; an organization admin is not enough)",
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
