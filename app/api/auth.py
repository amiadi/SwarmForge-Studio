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
_RESOURCE_OWNER_NAME_CLAIM = "urn:zitadel:iam:user:resourceowner:name"

# Which space a request acts in, when the caller has more than one: an
# org id the token holds a role in, or `personal` for the caller's own
# personal space. Without it, a request acts in the org the user
# belongs to, as before. The web interface sends it from its org
# switcher.
ORG_HEADER = "X-SwarmForge-Org"
PERSONAL_SPACE = "personal"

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
    # Set when the request came with a personal API key (its id) rather
    # than a Zitadel token: app/api/api_keys.py. Such a caller holds only
    # the key's role, is never a system admin, and can't manage keys,
    # members or the account's sign-in (`reject_api_key`).
    api_key_id: str | None = None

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


class OrgNotAvailable(Exception):
    """The requested space isn't one the caller holds a role in."""


@dataclass(frozen=True)
class OrgChoice:
    """One space the caller can act in (`GET /v1/me/orgs`)."""

    id: str
    name: str
    roles: tuple[str, ...]
    personal: bool = False
    home: bool = False


def verify_token_claims(token: str) -> dict:
    """Checks `token`'s signature against Zitadel's JWKS and its
    standard claims, and returns its claims. Raises
    `jwt.InvalidTokenError` (or a subclass) on anything wrong."""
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

    if not claims.get("sub"):
        raise jwt.InvalidTokenError("token is missing the 'sub' claim")
    return claims


def _role_claim(claims: dict) -> dict:
    role_claim = claims.get(_PROJECT_ROLES_CLAIM) or {}
    return role_claim if isinstance(role_claim, dict) else {}


def _roles_in(role_claim: dict, org_id: str) -> frozenset[str]:
    """The org roles (admin, editor, viewer) granted in `org_id` itself."""
    return frozenset(
        role
        for role, orgs in role_claim.items()
        if role in ROLE_RANK and isinstance(orgs, dict) and org_id in orgs
    )


def _ranked(roles: list[str]) -> tuple[str, ...]:
    return tuple(sorted(set(roles), key=lambda r: -ROLE_RANK[r]))


def home_org(claims: dict) -> str | None:
    """The org the token's holder belongs to, or None for someone who
    belongs to none. People who signed up on their own live in the
    individuals' org (app/api/signup.py), which is only a place to keep
    their accounts: they count as belonging to none."""
    home = claims.get(_RESOURCE_OWNER_CLAIM)
    if not home:
        return None
    individuals = get_settings().signup_individuals_org_id
    if individuals and str(home) == individuals:
        return None
    return str(home)


def org_choices(claims: dict) -> list[OrgChoice]:
    """Every space the token's holder can act in: the org they belong
    to (when they belong to one), each other org they hold an org role
    in, and their personal space, last."""
    home = home_org(claims)
    by_org: dict[str, dict] = {}
    for role, orgs in _role_claim(claims).items():
        if role not in ROLE_RANK or not isinstance(orgs, dict):
            continue
        for org_id, domain in orgs.items():
            entry = by_org.setdefault(str(org_id), {"name": str(domain or org_id), "roles": []})
            entry["roles"].append(role)
    choices: list[OrgChoice] = []
    if home:
        entry = by_org.pop(str(home), {})
        name = claims.get(_RESOURCE_OWNER_NAME_CLAIM) or entry.get("name") or str(home)
        choices.append(
            OrgChoice(
                id=str(home), name=str(name), roles=_ranked(entry.get("roles", [])), home=True
            )
        )
    for org_id, entry in sorted(by_org.items(), key=lambda item: item[1]["name"].lower()):
        choices.append(OrgChoice(id=org_id, name=entry["name"], roles=_ranked(entry["roles"])))
    choices.append(OrgChoice(id=PERSONAL_SPACE, name="", roles=(), personal=True, home=not home))
    return choices


def decode_access_token(token: str, requested_org: str | None = None) -> AuthContext:
    """Verifies `token` (see `verify_token_claims`) and pulls the
    org/role claims out of it. `requested_org` is the `X-SwarmForge-Org`
    header: the space to act in, when not the user's own org. Raises
    `jwt.InvalidTokenError` (or a subclass) on anything wrong with the
    token — expired, bad signature, wrong issuer, missing claims — and
    `OrgNotAvailable` for a space the caller holds no role in.
    """
    settings = get_settings()
    claims = verify_token_claims(token)
    user_id = str(claims["sub"])
    org_id = home_org(claims)
    role_claim = _role_claim(claims)
    system_admin = _is_system_admin(role_claim, settings.system_admin_org_id())

    if requested_org == PERSONAL_SPACE:
        return AuthContext(
            user_id=user_id,
            org_id=personal_org_id(user_id),
            roles=frozenset(),
            system_admin=system_admin,
        )
    if requested_org and requested_org != org_id:
        # Another org: only the roles granted in that very org count.
        roles = _roles_in(role_claim, requested_org)
        if not roles:
            raise OrgNotAvailable(f"no role in organization {requested_org!r}")
        return AuthContext(
            user_id=user_id, org_id=requested_org, roles=roles, system_admin=system_admin
        )

    if not org_id:
        # Phase 8: a user who isn't part of any org can still sign in and
        # use what needs no org role (their own service connections,
        # app/api/routers/integrations.py). They get a personal scope of
        # their own and no roles, so every org-scoped, role-checked
        # endpoint still refuses them.
        return AuthContext(user_id=user_id, org_id=personal_org_id(user_id), roles=frozenset())

    # The home org: likewise only the roles granted in that very org. The
    # claim lists every org's grants, so taking all its keys would let an
    # admin of another org act as admin here.
    roles = _roles_in(role_claim, str(org_id))
    return AuthContext(user_id=user_id, org_id=org_id, roles=roles, system_admin=system_admin)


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
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> AuthContext:
    if credentials is None:
        raise HTTPException(status_code=401, detail="missing bearer token")
    requested_org = request.headers.get(ORG_HEADER, "").strip() or None
    if credentials.credentials.startswith(API_KEY_PREFIX):
        return await _api_key_context(credentials.credentials, requested_org)
    try:
        return decode_access_token(credentials.credentials, requested_org)
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=401, detail=f"invalid token: {exc}") from exc
    except OrgNotAvailable as exc:
        raise HTTPException(status_code=403, detail=f"{exc}; pick one of GET /v1/me/orgs") from exc


API_KEY_PREFIX = "sfk_"
_BAD_API_KEY = "invalid API key"


async def _api_key_context(key: str, requested_org: str | None) -> AuthContext:
    """The caller a personal API key stands for (app/api/api_keys.py).
    Unknown, wrong, revoked and expired keys all get the same 401."""
    from app.api import api_key_owners, api_keys
    from app.api.db import get_session_factory

    async with get_session_factory()() as session:
        row = await api_keys.authenticate(session, key)
        if row is None:
            raise HTTPException(status_code=401, detail=_BAD_API_KEY)
        try:
            # Still allowed, per Zitadel? Revokes the key when not.
            allowed = await api_keys.owner_allows(session, row)
        except api_key_owners.OwnerCheckUnavailable as exc:
            raise HTTPException(
                status_code=503, detail="can't check this API key's owner right now; try again"
            ) from exc
    if not allowed:
        raise HTTPException(status_code=401, detail=_BAD_API_KEY)
    personal = row.org_id == personal_org_id(row.user_id)
    if requested_org is not None and not (
        requested_org == row.org_id or (personal and requested_org == PERSONAL_SPACE)
    ):
        raise HTTPException(
            status_code=403,
            detail="an API key acts only in the space it was made in; "
            f"leave out the {ORG_HEADER} header",
        )
    return AuthContext(
        user_id=row.user_id,
        org_id=row.org_id,
        roles=frozenset({row.role}),
        system_admin=False,
        api_key_id=row.id,
    )


async def reject_api_key(request: Request, user: AuthContext, what: str) -> None:
    """403 (and an `authz.denied` audit event) when `user` came with an
    API key: for what only a signed-in person may do."""
    if user.api_key_id is None:
        return
    from app.security.audit import OUTCOME_DENIED, audit_user_action

    await audit_user_action(
        request,
        user,
        "authz.denied",
        outcome=OUTCOME_DENIED,
        details={"method": request.method, "path": request.url.path, "required": "sign-in"},
    )
    raise HTTPException(
        status_code=403, detail=f"an API key can't {what}; sign in to SwarmForge to do it"
    )


def require_signed_in_user() -> Callable[..., Awaitable[AuthContext]]:
    """A FastAPI dependency: any caller with a Zitadel token, not an API
    key."""

    async def _check(
        request: Request, user: AuthContext = Depends(get_current_user)
    ) -> AuthContext:
        await reject_api_key(request, user, "do this")
        return user

    return _check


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
        if not user.system_admin or user.api_key_id is not None:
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
        # A key in a personal space still holds only its own role.
        if is_personal(user) and user.api_key_id is None:
            return user
        return await role_check(request, user)

    return _check
