"""An organization's own sign-in, in Zitadel: its directory (LDAP, such
as Active Directory), its own OpenID Connect provider (Keycloak, Entra
ID, Okta, ADFS, ...) or SAML provider (ADFS, Shibboleth, PingFederate,
Keycloak, ...), and its sign-in settings. What an org admin sets
up from SwarmForge's UI (app/api/routers/org_identity.py) instead of
opening Zitadel's console.

**Scope.** Every call names the org (Zitadel's `x-zitadel-orgid`), and
the org is always the caller's own: the router passes `user.org_id`,
never something from the request. Providers listed, changed or removed
here are the org's own (owner type ORG); the deployment's shared ones
(Google, Microsoft, set by a system admin) are only listed.

**Credential.** The token of the `swarmforge-admin-api` service account
(`SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH`, app/admin/zitadel.py), the same
one the system admin API uses; without it these answer 501. The org
admin never sees it, and every call is scoped to their org.

**Sign-in settings.** An org starts with the deployment's default
settings. The first change here gives it settings of its own: a copy of
the default (the shared providers too, so nothing changes for its
people), with the change applied. `reset_login` goes back to the
default.

**Not locking anyone out.** Password sign-in can be turned off only
while at least one provider is on the org's login page and external
sign-in is on, and only by an admin whose own account has already
signed in through one of those providers; removing the last provider
while passwords are off is refused the same way.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from app.admin.common import AdminConflict, AdminNotFound, UpstreamError
from app.admin.zitadel import _LOGIN_POLICY_FIELDS, ZitadelAdmin
from app.api.config import Settings

ORG_OWNER = "IDP_OWNER_TYPE_ORG"
SYSTEM_OWNER = "IDP_OWNER_TYPE_SYSTEM"
_KINDS = {
    "PROVIDER_TYPE_LDAP": "ldap",
    "PROVIDER_TYPE_OIDC": "oidc",
    "PROVIDER_TYPE_AZURE_AD": "microsoft",
    "PROVIDER_TYPE_GOOGLE": "google",
    "PROVIDER_TYPE_SAML": "saml",
}
# The sign-in switches an org admin may change, by our name -> Zitadel's.
ORG_LOGIN_SWITCHES = {
    "password_login": "allowUsernamePassword",
    "external_login": "allowExternalIdp",
    "mfa_required": "forceMfa",
}
# Sent back when the org gets settings of its own; the lists aren't in
# _LOGIN_POLICY_FIELDS because the instance update doesn't take them.
_COPIED_LISTS = ("secondFactors", "multiFactors")
_LDAP_URL = re.compile(r"^ldaps?://[A-Za-z0-9.\-\[\]:]+(:\d{1,5})?/?$")
# SAML: Zitadel's names. No artifact binding: it has Zitadel call the
# provider back, which the browser bindings don't need.
SAML_BINDINGS = {"redirect": "SAML_BINDING_REDIRECT", "post": "SAML_BINDING_POST"}
SAML_NAME_ID_FORMATS = {
    "persistent": "SAML_NAME_ID_FORMAT_PERSISTENT",
    "email": "SAML_NAME_ID_FORMAT_EMAIL_ADDRESS",
    "transient": "SAML_NAME_ID_FORMAT_TRANSIENT",
}
# Zitadel's own limits on the metadata.
SAML_METADATA_URL_MAX = 200
SAML_METADATA_XML_MAX = 500_000
_ENTITY_ID = re.compile(r"""\bentityID\s*=\s*["']([^"'<>]{1,1000})["']""")


# Directory attributes whose values are bytes, not text. Zitadel (checked in
# v4.22.0) copies every attribute it reads for a person into a JSON event in
# Postgres; a byte 0 in the value becomes \u0000, which Postgres refuses, so
# that person can never sign in. objectGUID has a byte 0 for about one person
# in sixteen; objectSid always has one.
BINARY_LDAP_ATTRIBUTES = frozenset(
    {
        "objectguid",
        "objectsid",
        "sidhistory",
        "tokengroups",
        "ms-ds-consistencyguid",
        "msexchmailboxguid",
        "thumbnailphoto",
        "jpegphoto",
        "photo",
        "usercertificate",
        "usersmimecertificate",
    }
)


def is_binary_ldap_attribute(name: str) -> bool:
    base, _, option = name.strip().lower().partition(";")
    return base in BINARY_LDAP_ATTRIBUTES or option == "binary"


def binary_attribute_message(name: str) -> str:
    return (
        f"{name} holds bytes, not text, and the sign-in service can't store it for "
        "everyone; use a text attribute such as sAMAccountName, userPrincipalName "
        "or (OpenLDAP) entryUUID"
    )


@dataclass
class LdapSettings:
    """What an LDAP sign-in needs. `servers`: ldap:// or ldaps:// URLs,
    tried in order. People are found under `base_dn` by `user_filters`
    (attributes matched against what they type, such as
    sAMAccountName or mail) among entries of `user_object_classes`,
    after binding as `bind_dn`, then their own password is checked by
    binding as them."""

    name: str
    servers: list[str]
    base_dn: str
    bind_dn: str
    bind_password: str
    start_tls: bool = False
    user_object_classes: list[str] = field(default_factory=lambda: ["user"])
    user_filters: list[str] = field(default_factory=lambda: ["sAMAccountName", "mail"])
    timeout_seconds: int = 10
    # The directory's attributes for a person's details (Active
    # Directory's names by default). The id is a text attribute: Zitadel
    # keeps the attributes it reads in a JSON event, and a binary one such
    # as objectGUID breaks that for some people (see BINARY_LDAP_ATTRIBUTES).
    id_attribute: str = "sAMAccountName"
    first_name_attribute: str = "givenName"
    last_name_attribute: str = "sn"
    display_name_attribute: str = "displayName"
    email_attribute: str = "mail"
    username_attribute: str = "sAMAccountName"
    # PEM of the CA that signed the directory's certificate (ldaps:// or
    # StartTLS with a private CA).
    root_ca_pem: str | None = None
    auto_create_users: bool = True

    def validate(self) -> None:
        if not 1 <= len(self.servers) <= 5:
            raise ValueError("give one to five LDAP servers")
        for server in self.servers:
            if not _LDAP_URL.match(server):
                raise ValueError(
                    f"{server!r} isn't an LDAP server address; use ldap://host:389 "
                    "or ldaps://host:636"
                )
        if self.start_tls and any(s.startswith("ldaps://") for s in self.servers):
            raise ValueError("StartTLS is for ldap:// servers; ldaps:// is already encrypted")
        if not self.user_filters or not self.user_object_classes:
            raise ValueError("give at least one user filter and one object class")
        if not 1 <= self.timeout_seconds <= 60:
            raise ValueError("the timeout must be 1 to 60 seconds")
        for attribute in self.attributes():
            if is_binary_ldap_attribute(attribute):
                raise ValueError(binary_attribute_message(attribute))
        if self.root_ca_pem is not None and "-----BEGIN CERTIFICATE-----" not in self.root_ca_pem:
            raise ValueError("root_ca_pem must be a PEM certificate")

    def attributes(self) -> list[str]:
        return [
            self.id_attribute,
            self.first_name_attribute,
            self.last_name_attribute,
            self.display_name_attribute,
            self.email_attribute,
            self.username_attribute,
        ]

    def body(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "name": self.name,
            "servers": list(self.servers),
            "startTls": self.start_tls,
            "baseDn": self.base_dn,
            "bindDn": self.bind_dn,
            "bindPassword": self.bind_password,
            # Zitadel requires it but binds as the entry it found.
            "userBase": "dn",
            "userObjectClasses": list(self.user_object_classes),
            "userFilters": list(self.user_filters),
            "timeout": f"{self.timeout_seconds}s",
            "attributes": {
                "idAttribute": self.id_attribute,
                "firstNameAttribute": self.first_name_attribute,
                "lastNameAttribute": self.last_name_attribute,
                "displayNameAttribute": self.display_name_attribute,
                "emailAttribute": self.email_attribute,
                "preferredUsernameAttribute": self.username_attribute,
            },
            "providerOptions": _options(self.auto_create_users),
        }
        if self.root_ca_pem:
            body["rootCa"] = base64.b64encode(self.root_ca_pem.encode()).decode()
        return body


_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
# Microsoft's sign-in hosts: an issuer on any of them is Entra ID.
_MICROSOFT_HOSTS = {
    "login.microsoftonline.com",
    "login.microsoft.com",
    "login.windows.net",
    "sts.windows.net",
}
# Entra's multi-tenant endpoints: any Microsoft account could sign in, and
# the tokens name the person's own tenant, so the issuer never matches.
_MULTI_TENANT = {"common", "organizations", "consumers"}
_OKTA_DOMAINS = (".okta.com", ".oktapreview.com", ".okta-emea.com", ".okta-gov.com")
_DISCOVERY_SUFFIXES = (
    "/.well-known/openid-configuration",
    "/.well-known/oauth-authorization-server",
)
_KEYCLOAK_REALM = re.compile(r"^(/auth)?/realms/[^/]+")


def oidc_preset(issuer: str) -> str:
    """Which well-known provider an issuer belongs to ("entra", "google",
    "okta", "keycloak", "adfs"), or "" for any other. Only for showing
    and for the checks in `normalize_oidc`; nothing is stored."""
    parts = urlsplit(issuer)
    host = (parts.hostname or "").lower()
    path = parts.path
    if host in _MICROSOFT_HOSTS:
        return "entra"
    if host == "accounts.google.com":
        return "google"
    if host.endswith(_OKTA_DOMAINS):
        return "okta"
    if _KEYCLOAK_REALM.match(path):
        return "keycloak"
    if path.rstrip("/").lower() == "/adfs" or path.lower().startswith("/adfs/"):
        return "adfs"
    return ""


def normalize_oidc(issuer: str, client_id: str, client_secret: str) -> str:
    """The issuer as the provider's discovery document states it, from
    what an admin is likely to paste, or ValueError saying what's wrong.

    - The discovery document's own address (…/.well-known/openid-
      configuration) becomes the issuer: the sign-in service adds that
      part itself, so keeping it gives a 404.
    - Entra ID: always https://login.microsoftonline.com/<tenant>/v2.0
      with the directory (tenant) id. Without /v2.0 the document is the
      old one, whose issuer (sts.windows.net) never matches the tokens;
      common/organizations would let any Microsoft account in. The
      client id is a GUID other than the tenant's, and a client secret
      shaped like a GUID is the secret's id, not its value.
    - Google: https://accounts.google.com, with a client id that ends in
      .apps.googleusercontent.com.
    - Okta: the address of the org (not its -admin console).
    - Keycloak: up to the realm (…/realms/<realm>), without what follows.
    - ADFS: https://<host>/adfs.
    """
    text = issuer.strip()
    for suffix in _DISCOVERY_SUFFIXES:
        if text.lower().endswith(suffix):
            text = text[: -len(suffix)]
    text = text.rstrip("/")
    parts = urlsplit(text)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("the issuer must be an https:// address")
    if parts.query or parts.fragment:
        raise ValueError("the issuer can't have a query or fragment")
    host = parts.hostname.lower()
    port = f":{parts.port}" if parts.port else ""
    preset = oidc_preset(text)
    client_id = client_id.strip()
    if preset == "entra":
        tenant = next((p for p in parts.path.split("/") if p), "")
        if tenant.lower() in _MULTI_TENANT or not tenant:
            raise ValueError(
                "use your directory (tenant) id in the issuer, such as "
                "https://login.microsoftonline.com/<tenant id>/v2.0; "
                f"{tenant or 'no tenant'!r} would let any Microsoft account sign in"
            )
        if not _GUID.match(tenant):
            raise ValueError(
                "the issuer needs the directory (tenant) id, a GUID shown on the app's "
                "Overview page in Entra ID, not a domain name"
            )
        if not _GUID.match(client_id):
            raise ValueError(
                "the client id is the Application (client) ID from the app's Overview page "
                "in Entra ID, a GUID"
            )
        if client_id.lower() == tenant.lower():
            raise ValueError(
                "the client id is the same as the directory (tenant) id; use the "
                "Application (client) ID from the same Overview page"
            )
        if _GUID.match(client_secret.strip()):
            raise ValueError(
                "that looks like the client secret's Secret ID; copy its Value instead "
                "(shown once, when the secret is made)"
            )
        return f"https://login.microsoftonline.com/{tenant.lower()}/v2.0"
    if preset == "google":
        if not client_id.endswith(".apps.googleusercontent.com"):
            raise ValueError(
                "a Google client id ends with .apps.googleusercontent.com; copy it from "
                "the OAuth client in Google Cloud"
            )
        return "https://accounts.google.com"
    if preset == "okta":
        labels = host.split(".")
        labels[0] = labels[0].removesuffix("-admin")
        path = parts.path if parts.path.startswith("/oauth2/") else ""
        return f"https://{'.'.join(labels)}{port}{path}".rstrip("/")
    if preset == "keycloak":
        realm = _KEYCLOAK_REALM.match(parts.path)
        assert realm is not None
        return f"https://{host}{port}{realm.group(0)}"
    if preset == "adfs":
        return f"https://{host}{port}/adfs"
    return text


@dataclass
class OidcSettings:
    """An OpenID Connect provider: its issuer (discovery at
    <issuer>/.well-known/openid-configuration) and the client registered
    there for this deployment's sign-in service."""

    name: str
    issuer: str
    client_id: str
    client_secret: str
    scopes: list[str] = field(default_factory=lambda: ["openid", "profile", "email"])
    # Read the person's details from the ID token instead of asking the
    # userinfo endpoint (Entra ID and ADFS put them there).
    id_token_mapping: bool = False
    auto_create_users: bool = True

    def validate(self) -> None:
        """Checks the settings and puts the issuer in the form its
        discovery document states (`normalize_oidc`)."""
        self.issuer = normalize_oidc(self.issuer, self.client_id, self.client_secret)
        self.client_id = self.client_id.strip()
        if "openid" not in self.scopes:
            raise ValueError("the scopes must include openid")
        if oidc_preset(self.issuer) == "entra":
            # Entra ID puts the person's details in the ID token; its
            # userinfo endpoint is Microsoft Graph's.
            self.id_token_mapping = True

    def body(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "issuer": self.issuer.rstrip("/"),
            "clientId": self.client_id,
            "clientSecret": self.client_secret,
            "scopes": list(self.scopes),
            "isIdTokenMapping": self.id_token_mapping,
            "usePkce": True,
            "providerOptions": _options(self.auto_create_users),
        }


@dataclass
class SamlSettings:
    """A SAML 2.0 provider: its metadata, either at an https:// address
    that the sign-in service reads once when the provider is added, or
    the metadata document itself. The provider then needs this
    deployment registered as a service provider (see `sp_endpoints`)."""

    name: str
    metadata_url: str | None = None
    metadata_xml: str | None = None
    # How the browser carries the request to the provider.
    binding: str = "redirect"
    # Sign the requests sent to the provider (some require it).
    signed_requests: bool = False
    # Which name id to ask for: what identifies the person from then on.
    name_id_format: str = "persistent"
    # With transient name ids, the attribute that identifies the person.
    transient_mapping_attribute: str | None = None
    auto_create_users: bool = True

    def validate(self) -> None:
        if (self.metadata_url is None) == (self.metadata_xml is None):
            raise ValueError("give either the metadata address or the metadata document")
        if self.metadata_url is not None:
            parts = urlsplit(self.metadata_url)
            if parts.scheme != "https" or not parts.hostname:
                raise ValueError("the metadata address must be an https:// address")
            if parts.fragment:
                raise ValueError("the metadata address can't have a fragment")
            if len(self.metadata_url) > SAML_METADATA_URL_MAX:
                raise ValueError(
                    f"the metadata address can be at most {SAML_METADATA_URL_MAX} characters; "
                    "download the document and give it instead"
                )
        if self.metadata_xml is not None:
            size = len(self.metadata_xml.encode())
            if size > SAML_METADATA_XML_MAX:
                raise ValueError(
                    f"the metadata document can be at most {SAML_METADATA_XML_MAX} bytes"
                )
            if not self.metadata_xml.lstrip().startswith("<") or "IDPSSODescriptor" not in (
                self.metadata_xml
            ):
                raise ValueError(
                    "that isn't a SAML provider's metadata (no IDPSSODescriptor in it)"
                )
        if self.binding not in SAML_BINDINGS:
            raise ValueError(f"the binding must be one of: {', '.join(SAML_BINDINGS)}")
        if self.name_id_format not in SAML_NAME_ID_FORMATS:
            raise ValueError(
                f"the name id format must be one of: {', '.join(SAML_NAME_ID_FORMATS)}"
            )
        if self.name_id_format == "transient" and not self.transient_mapping_attribute:
            raise ValueError(
                "with transient name ids, name the attribute that identifies the person"
            )

    def body(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "name": self.name,
            "binding": SAML_BINDINGS[self.binding],
            "withSignedRequest": self.signed_requests,
            "nameIdFormat": SAML_NAME_ID_FORMATS[self.name_id_format],
            "providerOptions": _options(self.auto_create_users),
        }
        if self.signed_requests:
            body["signatureAlgorithm"] = "SAML_SIGNATURE_RSA_SHA256"
        if self.metadata_url is not None:
            body["metadataUrl"] = self.metadata_url
        else:
            body["metadataXml"] = base64.b64encode((self.metadata_xml or "").encode()).decode()
        if self.transient_mapping_attribute:
            body["transientMappingAttributeName"] = self.transient_mapping_attribute
        return body


def sp_endpoints(sign_in_url: str, idp_id: str) -> dict[str, str]:
    """What the org registers at its SAML provider for this deployment:
    the entity id (also where Zitadel serves its service-provider
    metadata) and the assertion consumer service."""
    base = f"{sign_in_url.rstrip('/')}/idps/{idp_id}/saml"
    return {"sp_entity_id": f"{base}/metadata", "sp_acs_url": f"{base}/acs"}


def _options(auto_create: bool) -> dict[str, Any]:
    # No automatic linking to an existing account by email or user name:
    # an org's provider must not be able to claim someone else's account.
    return {
        "isLinkingAllowed": True,
        "isCreationAllowed": True,
        "isAutoCreation": auto_create,
        "isAutoUpdate": True,
    }


def _summary(provider: dict, sign_in_url: str = "") -> dict[str, Any]:
    """What may be shown about a provider: never a secret."""
    config = provider.get("config") or {}
    kind = _KINDS.get(str(provider.get("type", "")), "other")
    details: dict[str, Any] = {}
    if kind == "ldap":
        ldap = config.get("ldap") or {}
        id_attribute = str((ldap.get("attributes") or {}).get("idAttribute") or "")
        details = {
            "servers": list(ldap.get("servers") or []),
            "start_tls": bool(ldap.get("startTls")),
            "base_dn": ldap.get("baseDn") or "",
            "bind_dn": ldap.get("bindDn") or "",
            "user_object_classes": list(ldap.get("userObjectClasses") or []),
            "user_filters": list(ldap.get("userFilters") or []),
            "has_root_ca": bool(ldap.get("rootCa")),
            "id_attribute": id_attribute,
            "id_attribute_binary": is_binary_ldap_attribute(id_attribute),
        }
    elif kind == "oidc":
        oidc = config.get("oidc") or {}
        details = {
            "issuer": oidc.get("issuer") or "",
            "preset": oidc_preset(str(oidc.get("issuer") or "")),
            "client_id": oidc.get("clientId") or "",
            "scopes": list(oidc.get("scopes") or []),
            "id_token_mapping": bool(oidc.get("isIdTokenMapping")),
        }
    elif kind == "saml":
        saml = config.get("saml") or {}
        binding = {v: k for k, v in SAML_BINDINGS.items()}.get(str(saml.get("binding")), "")
        name_id = {v: k for k, v in SAML_NAME_ID_FORMATS.items()}.get(
            str(saml.get("nameIdFormat")), ""
        )
        details = {
            "idp_entity_id": _entity_id(saml.get("metadataXml")),
            "binding": binding,
            "signed_requests": bool(saml.get("withSignedRequest")),
            "name_id_format": name_id,
            "transient_mapping_attribute": saml.get("transientMappingAttributeName") or "",
        }
        if sign_in_url:
            details.update(sp_endpoints(sign_in_url, str(provider.get("id", ""))))
    options = config.get("options") or {}
    return {
        "id": str(provider.get("id", "")),
        "name": provider.get("name") or "",
        "kind": kind,
        "state": str(provider.get("state", "")).removeprefix("IDP_STATE_").lower() or "active",
        "auto_create_users": bool(options.get("isAutoCreation")),
        "details": details,
    }


def _entity_id(metadata_b64: Any) -> str:
    """The provider's entity id, read from its metadata without parsing
    the XML (it comes from the provider, so it isn't parsed here)."""
    if not isinstance(metadata_b64, str) or not metadata_b64:
        return ""
    try:
        text = base64.b64decode(metadata_b64, validate=False)[:SAML_METADATA_XML_MAX]
    except ValueError:
        return ""
    found = _ENTITY_ID.search(text.decode("utf-8", errors="replace"))
    return found.group(1) if found else ""


class OrgIdentity:
    """One org's sign-in. `admin` is for tests."""

    def __init__(self, settings: Settings, org_id: str, admin: ZitadelAdmin | None = None):
        if not org_id:
            raise ValueError("an org id is needed")
        self.org_id = org_id
        self._zitadel = admin or ZitadelAdmin(settings)
        # Where people's browsers reach the sign-in service: what a SAML
        # provider sends them back to.
        self.sign_in_url = (settings.zitadel_public_url or settings.zitadel_issuer).rstrip("/")

    async def _call(
        self, method: str, path: str, body: dict | None = None, *, ok: tuple[int, ...] = ()
    ) -> tuple[int, dict]:
        return await self._zitadel._call(method, path, body, org_id=self.org_id, ok=ok)

    # --- the org ------------------------------------------------------------------

    async def org(self) -> dict[str, str]:
        _, body = await self._call("GET", "/management/v1/orgs/me")
        org = body.get("org") or {}
        return {
            "id": str(org.get("id") or self.org_id),
            "name": org.get("name") or "",
            "primary_domain": org.get("primaryDomain") or "",
        }

    # --- providers ----------------------------------------------------------------

    async def _providers(self, owner: str) -> list[dict]:
        _, body = await self._call(
            "POST",
            "/management/v1/idps/templates/_search",
            {"queries": [{"ownerTypeQuery": {"ownerType": owner}}]},
        )
        return list(body.get("result") or [])

    async def _login_policy(self) -> tuple[dict, bool]:
        """The org's sign-in settings, and whether they're its own (False:
        the deployment's default applies)."""
        _, body = await self._call("GET", "/management/v1/policies/login")
        policy = dict(body.get("policy") or {})
        # Zitadel's JSON leaves out booleans that are false, so a missing
        # isDefault means the org has its own settings.
        is_default = bool(body.get("isDefault") or policy.get("isDefault"))
        return policy, not is_default

    async def _on_login_page(self) -> set[str]:
        _, body = await self._call("POST", "/management/v1/policies/login/idps/_search", {})
        return {str(i.get("idpId")) for i in body.get("result") or [] if i.get("idpId")}

    async def providers(self) -> list[dict[str, Any]]:
        """The org's own providers, each with `on_login_page`."""
        own = await self._providers(ORG_OWNER)
        on_page = await self._on_login_page()
        return [
            {**_summary(p, self.sign_in_url), "on_login_page": str(p.get("id")) in on_page}
            for p in own
        ]

    async def shared_providers(self) -> list[dict[str, Any]]:
        """The deployment's providers (set by a system admin): listed
        only, with whether they're on this org's login page."""
        shared = await self._providers(SYSTEM_OWNER)
        on_page = await self._on_login_page()
        return [
            {
                "id": str(p.get("id", "")),
                "name": p.get("name") or "",
                "kind": _KINDS.get(str(p.get("type", "")), "other"),
                "on_login_page": str(p.get("id")) in on_page,
            }
            for p in shared
        ]

    async def _own_provider(self, idp_id: str) -> dict:
        for provider in await self._providers(ORG_OWNER):
            if str(provider.get("id")) == idp_id:
                return provider
        raise AdminNotFound(f"this organization has no identity provider with id {idp_id!r}")

    async def add_ldap(self, ldap: LdapSettings) -> str:
        ldap.validate()
        return await self._add("/management/v1/idps/ldap", ldap.name, ldap.body())

    async def add_oidc(self, oidc: OidcSettings) -> str:
        oidc.validate()
        return await self._add("/management/v1/idps/generic_oidc", oidc.name, oidc.body())

    async def add_saml(self, saml: SamlSettings) -> str:
        saml.validate()
        return await self._add("/management/v1/idps/saml", saml.name, saml.body())

    async def _add(self, path: str, name: str, body: dict) -> str:
        """Adds the provider, puts it on the org's login page and turns on
        external sign-in. Returns its id."""
        if any(p.get("name") == name for p in await self._providers(ORG_OWNER)):
            raise AdminConflict(f"this organization already has a provider named {name!r}")
        _, created = await self._call("POST", path, body)
        idp_id = str(created.get("id", ""))
        if not idp_id:
            raise UpstreamError("Zitadel", 200, "it didn't say which provider it made")
        await self._ensure_own_policy()
        await self._call(
            "POST",
            "/management/v1/policies/login/idps",
            {"idpId": idp_id, "ownerType": ORG_OWNER},
            ok=(409,),
        )
        policy, _ = await self._login_policy()
        if not policy.get("allowExternalIdp"):
            await self._update_policy(policy, {"allowExternalIdp": True})
        return idp_id

    async def remove(self, idp_id: str) -> dict[str, Any]:
        provider = await self._own_provider(idp_id)
        policy, _ = await self._login_policy()
        if not policy.get("allowUsernamePassword"):
            others = await self._on_login_page() - {idp_id}
            if not others:
                raise AdminConflict(
                    "password sign-in is off for this organization and this is the last "
                    "provider on its login page; turn password sign-in back on first"
                )
        await self._call("DELETE", f"/management/v1/policies/login/idps/{idp_id}", ok=(404,))
        await self._call("DELETE", f"/management/v1/idps/templates/{idp_id}", ok=(404,))
        return _summary(provider)

    async def test_ldap(self, idp_id: str, username: str, password: str) -> dict[str, Any]:
        """Signs in through the org's LDAP provider as a person from the
        directory, the way the login page would, without creating or
        changing a user. Returns what the directory says about them."""
        provider = await self._own_provider(idp_id)
        if _KINDS.get(str(provider.get("type", ""))) != "ldap":
            raise ValueError("only an LDAP provider can be tried with a user name and password")
        status, started = await self._call(
            "POST",
            "/v2/idp_intents",
            {"idpId": idp_id, "ldap": {"username": username, "password": password}},
            ok=(400, 401, 403, 404, 412, 500),
        )
        intent = started.get("idpIntent") or {}
        if status >= 400 or not intent.get("idpIntentId"):
            reason = _short(started)
            if _BYTES_REFUSED in reason:
                reason = (
                    "the directory answered, but the sign-in service couldn't store one of "
                    "this person's attributes (it holds bytes, such as objectGUID); add the "
                    "directory again with a text id attribute such as sAMAccountName"
                )
            return {"ok": False, "reason": reason or "the directory refused the sign-in"}
        _, found = await self._call(
            "POST",
            f"/v2/idp_intents/{intent['idpIntentId']}",
            {"idpIntentToken": intent.get("idpIntentToken", "")},
        )
        info = found.get("idpInformation") or {}
        raw = info.get("rawInformation") or {}
        return {
            "ok": True,
            "username": info.get("userName") or "",
            "email": _first(raw, "mail", "email"),
            "display_name": _first(raw, "displayName", "cn"),
            "existing_user": bool(found.get("userId") or intent.get("userId")),
        }

    async def check_redirect(self, idp_id: str, return_url: str) -> dict[str, Any]:
        """Starts a sign-in through the org's OIDC or SAML provider, which
        makes Zitadel use what it knows of the provider (OIDC: it reads
        the discovery document). Returns where the sign-in would go (the
        provider's own page), or why it can't."""
        provider = await self._own_provider(idp_id)
        kind = _KINDS.get(str(provider.get("type", "")))
        if kind not in ("oidc", "saml"):
            raise ValueError("only an OpenID Connect or SAML provider can be checked this way")
        status, started = await self._call(
            "POST",
            "/v2/idp_intents",
            {"idpId": idp_id, "urls": {"successUrl": return_url, "failureUrl": return_url}},
            ok=(400, 412, 500, 502, 503),
        )
        # OIDC and SAML's redirect binding answer with an address; SAML's
        # POST binding with a form for the browser to send.
        next_url = started.get("authUrl") or (started.get("formData") or {}).get("url") or ""
        if status >= 400 or not next_url:
            return {"ok": False, "reason": _short(started) or "Zitadel couldn't reach it"}
        return {"ok": True, "sign_in_host": urlsplit(next_url).hostname or ""}

    async def start_sign_in_test(self, idp_id: str, return_url: str) -> dict[str, Any]:
        """Starts a real sign-in through the org's OIDC or SAML provider,
        for the admin to finish in their browser. The provider sends them
        back to `return_url` with the sign-in's id and token
        (`sign_in_test_result`), or with an error. Nothing is created:
        the sign-in isn't used to open a session."""
        provider = await self._own_provider(idp_id)
        kind = _KINDS.get(str(provider.get("type", "")))
        if kind not in ("oidc", "saml"):
            raise ValueError("only an OpenID Connect or SAML provider can be tried this way")
        status, started = await self._call(
            "POST",
            "/v2/idp_intents",
            {"idpId": idp_id, "urls": {"successUrl": return_url, "failureUrl": return_url}},
            ok=(400, 412, 500, 502, 503),
        )
        auth_url = started.get("authUrl") if status < 400 else None
        if isinstance(auth_url, str) and _web_address(auth_url):
            return {"ok": True, "auth_url": auth_url}
        form = (started.get("formData") or {}) if status < 400 else {}
        if isinstance(form.get("url"), str) and _web_address(form["url"]):
            fields = form.get("fields") or {}
            return {
                "ok": True,
                "form_url": form["url"],
                "form_fields": {str(k): str(v) for k, v in fields.items()},
            }
        return {"ok": False, "reason": _short(started) or "Zitadel couldn't reach it"}

    async def sign_in_test_result(self, idp_id: str, intent_id: str, token: str) -> dict[str, Any]:
        """What the provider said about the person who finished the sign-in
        started by `start_sign_in_test`, and what's missing (an email
        address, a name). Never a token."""
        await self._own_provider(idp_id)
        status, found = await self._call(
            "POST",
            f"/v2/idp_intents/{intent_id}",
            {"idpIntentToken": token},
            ok=(400, 403, 404, 412),
        )
        if status >= 400:
            return {"ok": False, "reason": _short(found) or "the sign-in couldn't be read"}
        info = found.get("idpInformation") or {}
        if str(info.get("idpId", "")) != idp_id:
            return {"ok": False, "reason": "that sign-in went through another provider"}
        raw = _flat(info.get("rawInformation") or {})
        email = _first(raw, *_EMAIL_CLAIMS, *(c.lower() for c in _EMAIL_CLAIMS))
        display_name = _first(raw, *_NAME_CLAIMS, *(c.lower() for c in _NAME_CLAIMS))
        missing = [name for name, value in (("email", email), ("name", display_name)) if not value]
        return {
            "ok": True,
            "username": info.get("userName") or _first(raw, "preferred_username", "upn") or "",
            "email": email,
            "display_name": display_name,
            # The SwarmForge user already linked to this person, if any
            # (idpInformation.userId is their id at the provider).
            "existing_user": bool(found.get("userId")),
            "missing": missing,
        }

    # --- sign-in settings ------------------------------------------------------------

    async def login(self) -> dict[str, Any]:
        policy, own = await self._login_policy()
        settings: dict[str, Any] = {
            name: bool(policy.get(key)) for name, key in ORG_LOGIN_SWITCHES.items()
        }
        settings["own_settings"] = own
        return settings

    async def _ensure_own_policy(self) -> None:
        policy, own = await self._login_policy()
        if own:
            return
        body: dict[str, Any] = {key: policy[key] for key in _LOGIN_POLICY_FIELDS if key in policy}
        for key in _COPIED_LISTS:
            if policy.get(key):
                body[key] = list(policy[key])
        # The deployment's providers on its login page stay on the org's.
        body["idps"] = [
            {"idpId": link["idpId"], "ownerType": SYSTEM_OWNER}
            for link in policy.get("idps") or []
            if link.get("idpId")
        ]
        await self._call("POST", "/management/v1/policies/login", body, ok=(409,))

    async def _update_policy(self, policy: dict, changes: dict[str, Any]) -> None:
        body = {key: policy[key] for key in _LOGIN_POLICY_FIELDS if key in policy}
        body.update(changes)
        await self._call("PUT", "/management/v1/policies/login", body)

    async def _linked(self, user_id: str) -> set[str]:
        _, body = await self._call("POST", f"/management/v1/users/{user_id}/idps/_search", {})
        return {str(i.get("idpId")) for i in body.get("result") or [] if i.get("idpId")}

    async def update_login(self, changes: dict[str, bool], *, caller_id: str) -> dict[str, Any]:
        """Changes only the given switches (ORG_LOGIN_SWITCHES). Turning
        password sign-in off needs a provider on the org's login page and
        the caller's own account linked to one of them."""
        unknown = set(changes) - set(ORG_LOGIN_SWITCHES)
        if unknown:
            raise ValueError(f"unknown sign-in settings: {', '.join(sorted(unknown))}")
        current = await self.login()
        if all(current[name] == value for name, value in changes.items()):
            return current
        after = {**current, **changes}
        if not after["password_login"]:
            if not after["external_login"]:
                raise AdminConflict(
                    "with password sign-in off, external sign-in must stay on, or nobody "
                    "could sign in"
                )
            on_page = await self._on_login_page()
            if not on_page:
                raise AdminConflict(
                    "add your organization's directory or sign-in provider first; "
                    "without one, turning off passwords would leave no way to sign in"
                )
            if not await self._linked(caller_id) & on_page:
                raise AdminConflict(
                    "sign in once through your organization's provider with an admin "
                    "account first; turning off passwords now would lock you out"
                )
        await self._ensure_own_policy()
        policy, _ = await self._login_policy()
        await self._update_policy(
            policy, {ORG_LOGIN_SWITCHES[name]: bool(value) for name, value in changes.items()}
        )
        return await self.login()

    async def reset_login(self) -> dict[str, Any]:
        """Back to the deployment's default settings. The org's providers
        stay, but leave its login page (the default page shows only the
        deployment's)."""
        _, own = await self._login_policy()
        if own:
            await self._call("DELETE", "/management/v1/policies/login", ok=(404,))
        return await self.login()


def _first(raw: dict, *keys: str) -> str:
    for key in keys:
        value = raw.get(key)
        if isinstance(value, list) and value:
            value = value[0]
        if isinstance(value, str) and value:
            return value
    return ""


# Where providers put a person's email address and name: OIDC claims,
# LDAP attributes, and SAML attributes by their usual names.
_EMAIL_CLAIMS = (
    "email",
    "mail",
    "emailaddress",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
    "urn:oid:0.9.2342.19200300.100.1.3",
)
_NAME_CLAIMS = (
    "name",
    "displayName",
    "displayname",
    "http://schemas.microsoft.com/identity/claims/displayname",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name",
    "urn:oid:2.16.840.1.113730.3.1.241",
    "given_name",
    "givenName",
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname",
    "cn",
)


def _flat(raw: dict) -> dict:
    """The claims, with nested ones (a SAML response's attributes) brought
    to the top, and each also under its name in lower case; the first
    one found under a name wins."""
    out: dict[str, Any] = {}

    def walk(node: dict, depth: int) -> None:
        for name, value in node.items():
            if isinstance(value, dict):
                if depth < 3:
                    walk(value, depth + 1)
                continue
            out.setdefault(str(name), value)
            out.setdefault(str(name).lower(), value)

    walk(raw, 0)
    return out


def _web_address(url: str) -> bool:
    return urlsplit(url).scheme in ("https", "http") and bool(urlsplit(url).hostname)


# Postgres's words when a JSON value holds \u0000 (SQLSTATE 22P05).
_BYTES_REFUSED = "unsupported Unicode escape sequence"


def _short(body: dict) -> str:
    message = body.get("message") if isinstance(body, dict) else None
    return str(message or "")[:300]
