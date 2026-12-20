"""An organization's own sign-in: `/v1/org/identity`. Where an org admin
connects the org's directory (LDAP, such as Active Directory), its own
OpenID Connect provider (Keycloak, Entra ID, Okta, ADFS, ...) or SAML
provider (ADFS, Shibboleth, PingFederate, ...), tries it,
and decides whether people may still sign in with a password. Done in
Zitadel (app/admin/org_identity.py), always for the caller's own org.

- `GET /v1/org/identity`: the org, its providers (no secrets), the
  deployment's shared ones, its sign-in settings, and the OIDC scope that
  opens the org's own login page.
- `POST /v1/org/identity/providers/ldap`, `.../oidc` and `.../saml`: add
  one; it goes on the org's login page. A SAML provider's listing gives
  what to register at the provider (entity id, assertion consumer
  service).
- `POST /v1/org/identity/providers/{id}/test`: LDAP, sign in as a
  person from the directory (nothing is created); OIDC and SAML, check
  that the sign-in service can start a sign-in there.
- `POST /v1/org/identity/providers/{id}/sign-in-test`: OIDC and SAML,
  start a real sign-in for the admin to finish in their browser; it comes
  back to `/app/sign-in?idp_test={id}` with the sign-in's id and token,
  which `POST .../sign-in-test/result` turns into what the provider said
  about the person (email, name) and what's missing. Nothing is created.
- `DELETE /v1/org/identity/providers/{id}`.
- `PATCH /v1/org/identity/login`: password sign-in, external sign-in,
  required second factor. `DELETE /v1/org/identity/login`: back to the
  deployment's default settings.

Only an org's admins, signed in (not with an API key), may change
anything; an admin key may read. A user with no org gets 409. Every
change and test is written to the audit log (`org.identity.*`), refusals
included; a password or client secret is never returned or logged.
Answers 501 until the Zitadel admin account is set up
(SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH), 502 when Zitadel fails. See
docs/deployment/org-sign-in.md.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Request

from app.admin.org_identity import LdapSettings, OidcSettings, OrgIdentity, SamlSettings
from app.admin.schemas import (
    LdapProviderCreate,
    LdapTest,
    LdapTestResult,
    OidcCheckResult,
    OidcProviderCreate,
    OrgIdentityProvider,
    OrgIdentityRead,
    OrgInfo,
    OrgLoginSettings,
    OrgLoginSettingsUpdate,
    SamlProviderCreate,
    SharedIdentityProvider,
    SignInTestFinish,
    SignInTestResult,
    SignInTestStart,
)
from app.admin.zitadel import admin_configured
from app.api.auth import (
    AuthContext,
    get_current_user,
    is_personal,
    reject_api_key,
    require_role,
)
from app.api.config import get_settings
from app.api.ratelimit import limit_api_requests
from app.api.routers.admin import _change, _read

router = APIRouter(
    prefix="/v1/org/identity",
    tags=["org identity"],
    dependencies=[Depends(limit_api_requests)],
)

_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def org_identity(org_id: str) -> OrgIdentity:
    """Overridden in tests."""
    return OrgIdentity(get_settings(), org_id)


async def _org_admin(
    request: Request, user: AuthContext = Depends(get_current_user)
) -> AuthContext:
    if is_personal(user):
        raise HTTPException(
            status_code=409,
            detail="you belong to no organization, so there's no organization sign-in to set up",
        )
    return await require_role("admin")(request, user)


async def _org_admin_signed_in(
    request: Request, user: AuthContext = Depends(_org_admin)
) -> AuthContext:
    await reject_api_key(request, user, "change your organization's sign-in")
    return user


def _provider_id(idp_id: str) -> str:
    if not _ID.match(idp_id):
        raise HTTPException(status_code=404, detail="no such identity provider")
    return idp_id


def _scope(org_id: str) -> str:
    return f"urn:zitadel:iam:org:id:{org_id}"


@router.get("", response_model=OrgIdentityRead)
async def get_org_identity(user: AuthContext = Depends(_org_admin)) -> OrgIdentityRead:
    if not admin_configured(get_settings()):
        return OrgIdentityRead(configured=False)
    identity = org_identity(user.org_id)
    org = await _read(identity.org)
    login = await _read(identity.login)
    providers = await _read(identity.providers)
    shared = await _read(identity.shared_providers)
    return OrgIdentityRead(
        configured=True,
        org=OrgInfo(**org),
        login=OrgLoginSettings(**login),
        providers=[OrgIdentityProvider(**p) for p in providers],
        shared_providers=[SharedIdentityProvider(**p) for p in shared],
        sign_in_scope=_scope(user.org_id),
    )


async def _added(identity: OrgIdentity, idp_id: str) -> OrgIdentityProvider:
    for provider in await _read(identity.providers):
        if provider["id"] == idp_id:
            return OrgIdentityProvider(**provider)
    raise HTTPException(status_code=502, detail="Zitadel: the new provider isn't listed")


@router.post("/providers/ldap", response_model=OrgIdentityProvider, status_code=201)
async def add_ldap_provider(
    body: LdapProviderCreate,
    request: Request,
    user: AuthContext = Depends(_org_admin_signed_in),
) -> OrgIdentityProvider:
    identity = org_identity(user.org_id)
    ldap = LdapSettings(**body.model_dump())
    idp_id = await _change(
        request,
        user,
        "org.identity.provider_add",
        lambda: identity.add_ldap(ldap),
        resource_type="identity_provider",
        details={
            "kind": "ldap",
            "name": body.name,
            "servers": body.servers,
            "base_dn": body.base_dn,
            "bind_dn": body.bind_dn,
        },
    )
    return await _added(identity, idp_id)


@router.post("/providers/oidc", response_model=OrgIdentityProvider, status_code=201)
async def add_oidc_provider(
    body: OidcProviderCreate,
    request: Request,
    user: AuthContext = Depends(_org_admin_signed_in),
) -> OrgIdentityProvider:
    identity = org_identity(user.org_id)
    oidc = OidcSettings(**body.model_dump())
    idp_id = await _change(
        request,
        user,
        "org.identity.provider_add",
        lambda: identity.add_oidc(oidc),
        resource_type="identity_provider",
        details={
            "kind": "oidc",
            "name": body.name,
            "issuer": body.issuer,
            "client_id": body.client_id,
        },
    )
    return await _added(identity, idp_id)


@router.post("/providers/saml", response_model=OrgIdentityProvider, status_code=201)
async def add_saml_provider(
    body: SamlProviderCreate,
    request: Request,
    user: AuthContext = Depends(_org_admin_signed_in),
) -> OrgIdentityProvider:
    identity = org_identity(user.org_id)
    saml = SamlSettings(**body.model_dump())
    idp_id = await _change(
        request,
        user,
        "org.identity.provider_add",
        lambda: identity.add_saml(saml),
        resource_type="identity_provider",
        details={
            "kind": "saml",
            "name": body.name,
            # The address, or only that a document was given (it can be
            # large, and the provider's listing shows its entity id).
            "metadata_url": body.metadata_url,
            "metadata_document": body.metadata_xml is not None,
            "binding": body.binding,
            "signed_requests": body.signed_requests,
            "name_id_format": body.name_id_format,
        },
    )
    return await _added(identity, idp_id)


@router.post("/providers/{idp_id}/test")
async def test_provider(
    request: Request,
    idp_id: str = Depends(_provider_id),
    body: LdapTest | None = None,
    user: AuthContext = Depends(_org_admin_signed_in),
) -> LdapTestResult | OidcCheckResult:
    identity = org_identity(user.org_id)
    if body is not None:
        result = await _change(
            request,
            user,
            "org.identity.provider_test",
            lambda: identity.test_ldap(idp_id, body.username, body.password),
            resource_type="identity_provider",
            resource_id=idp_id,
            details={"kind": "ldap", "username": body.username},
        )
        return LdapTestResult(**result)
    return_url = str(request.base_url).rstrip("/") + "/app/"
    checked = await _change(
        request,
        user,
        "org.identity.provider_test",
        lambda: identity.check_redirect(idp_id, return_url),
        resource_type="identity_provider",
        resource_id=idp_id,
        details={"kind": "redirect"},
    )
    return OidcCheckResult(**checked)


def _test_return_url(request: Request, idp_id: str) -> str:
    return str(request.base_url).rstrip("/") + f"/app/sign-in?idp_test={idp_id}"


@router.post("/providers/{idp_id}/sign-in-test", response_model=SignInTestStart)
async def start_sign_in_test(
    request: Request,
    idp_id: str = Depends(_provider_id),
    user: AuthContext = Depends(_org_admin_signed_in),
) -> SignInTestStart:
    identity = org_identity(user.org_id)
    started = await _change(
        request,
        user,
        "org.identity.provider_test",
        lambda: identity.start_sign_in_test(idp_id, _test_return_url(request, idp_id)),
        resource_type="identity_provider",
        resource_id=idp_id,
        details={"kind": "sign_in", "step": "start"},
    )
    return SignInTestStart(**started)


@router.post("/providers/{idp_id}/sign-in-test/result", response_model=SignInTestResult)
async def finish_sign_in_test(
    body: SignInTestFinish,
    request: Request,
    idp_id: str = Depends(_provider_id),
    user: AuthContext = Depends(_org_admin_signed_in),
) -> SignInTestResult:
    identity = org_identity(user.org_id)
    result = await _change(
        request,
        user,
        "org.identity.provider_test",
        lambda: identity.sign_in_test_result(idp_id, body.intent_id, body.token),
        resource_type="identity_provider",
        resource_id=idp_id,
        details={"kind": "sign_in", "step": "result"},
    )
    return SignInTestResult(**result)


@router.delete("/providers/{idp_id}", status_code=204)
async def remove_provider(
    request: Request,
    idp_id: str = Depends(_provider_id),
    user: AuthContext = Depends(_org_admin_signed_in),
) -> None:
    identity = org_identity(user.org_id)
    await _change(
        request,
        user,
        "org.identity.provider_remove",
        lambda: identity.remove(idp_id),
        resource_type="identity_provider",
        resource_id=idp_id,
    )


@router.patch("/login", response_model=OrgLoginSettings)
async def update_login(
    body: OrgLoginSettingsUpdate,
    request: Request,
    user: AuthContext = Depends(_org_admin_signed_in),
) -> OrgLoginSettings:
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(status_code=422, detail="nothing to change")
    identity = org_identity(user.org_id)
    result = await _change(
        request,
        user,
        "org.identity.login_update",
        lambda: identity.update_login(changes, caller_id=user.user_id),
        resource_type="login_settings",
        details={"changes": changes},
    )
    return OrgLoginSettings(**result)


@router.delete("/login", response_model=OrgLoginSettings)
async def reset_login(
    request: Request, user: AuthContext = Depends(_org_admin_signed_in)
) -> OrgLoginSettings:
    identity = org_identity(user.org_id)
    result = await _change(
        request,
        user,
        "org.identity.login_reset",
        identity.reset_login,
        resource_type="login_settings",
    )
    return OrgLoginSettings(**result)
