"""Tests for an organization's own sign-in: app/admin/org_identity.py
against an in-memory fake of the Zitadel calls it makes, and
app/api/routers/org_identity.py (`/v1/org/identity`) with a fake of it."""

from __future__ import annotations

import base64
import json

import httpx
import pytest
from sqlalchemy import select

from app.admin.common import AdminConflict, AdminNotFound, UpstreamError
from app.admin.org_identity import (
    LdapSettings,
    OidcSettings,
    OrgIdentity,
    SamlSettings,
    normalize_oidc,
    oidc_preset,
)
from app.admin.zitadel import ZitadelAdmin
from app.api.config import Settings
from app.api.routers import org_identity as org_identity_router
from app.security.models import AuditEvent
from tests.conftest import DEFAULT_TEST_ORG

ORG = "org-acme"
OTHER_ORG = "org-other"
DEFAULT_POLICY = {
    "allowUsernamePassword": True,
    "allowRegister": False,
    "allowExternalIdp": False,
    "forceMfa": False,
    "passwordlessType": "PASSWORDLESS_TYPE_NOT_ALLOWED",
    "passwordCheckLifetime": "864000s",
    "secondFactors": ["SECOND_FACTOR_TYPE_OTP"],
    "isDefault": True,
    "idps": [{"idpId": "sys-google", "idpName": "Google", "idpType": "IDP_TYPE_GOOGLE"}],
}


def _ldap(name: str = "Corp AD") -> LdapSettings:
    return LdapSettings(
        name=name,
        servers=["ldap://samba:389"],
        base_dn="DC=ad,DC=example,DC=com",
        bind_dn="ldapbind@ad.example.com",
        bind_password="bind-secret",
    )


def _oidc(name: str = "Acme Keycloak") -> OidcSettings:
    return OidcSettings(
        name=name,
        issuer="https://keycloak.example.com/realms/acme",
        client_id="zitadel",
        client_secret="client-secret",
    )


SAML_METADATA = """<?xml version="1.0"?>
<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata"
    entityID="https://keycloak.example.com/realms/acme">
  <md:IDPSSODescriptor protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">
    <md:SingleSignOnService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect"
        Location="https://keycloak.example.com/realms/acme/protocol/saml"/>
  </md:IDPSSODescriptor>
</md:EntityDescriptor>
"""


def _saml(name: str = "Acme SAML", **kw) -> SamlSettings:
    if "metadata_xml" not in kw:
        kw.setdefault(
            "metadata_url", "https://keycloak.example.com/realms/acme/protocol/saml/descriptor"
        )
    return SamlSettings(name=name, **kw)


class FakeZitadel:
    """The management API as one org sees it, plus the v2 intents."""

    def __init__(self) -> None:
        # owner org (None: the instance) -> idp id -> provider
        self.idps: dict[str, dict] = {
            "sys-google": {
                "id": "sys-google",
                "name": "Google",
                "type": "PROVIDER_TYPE_GOOGLE",
                "owner": "IDP_OWNER_TYPE_SYSTEM",
                "org": None,
                "config": {},
            },
            "other-ldap": {
                "id": "other-ldap",
                "name": "Other AD",
                "type": "PROVIDER_TYPE_LDAP",
                "owner": "IDP_OWNER_TYPE_ORG",
                "org": OTHER_ORG,
                "config": {"ldap": {"servers": ["ldap://other"]}},
            },
        }
        self.custom: dict[str, dict] = {}  # org -> its own policy
        self.links: dict[str, set[str]] = {}  # org -> idps on its own login page
        self.user_links: dict[str, set[str]] = {"u-admin": set()}
        self.directory = {"alice": ("alice-pw", "alice@ad.example.com", "Alice Admin")}
        self.intents: dict[str, dict] = {}
        self.oidc_reachable = True
        self.saml_metadata_reachable = True
        self.calls: list[tuple[str, str, dict]] = []
        self._next = 0

    def _id(self, prefix: str) -> str:
        self._next += 1
        return f"{prefix}{self._next}"

    def _policy(self, org: str) -> dict:
        if org in self.custom:
            policy = dict(self.custom[org])
            policy["idps"] = [{"idpId": i} for i in sorted(self.links.get(org, set()))]
            policy["isDefault"] = False
            return policy
        return dict(DEFAULT_POLICY)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        body = json.loads(request.content) if request.content else {}
        self.calls.append((method, path, body))
        if request.headers.get("Authorization") != "Bearer admin-pat":
            return httpx.Response(401, json={"message": "unauthorized"})
        org = request.headers.get("x-zitadel-orgid")
        if not org:
            return httpx.Response(400, json={"message": "no org"})

        if path == "/management/v1/orgs/me":
            return httpx.Response(
                200, json={"org": {"id": org, "name": "Acme", "primaryDomain": "acme.example"}}
            )
        if path == "/management/v1/idps/templates/_search":
            owner = body["queries"][0]["ownerTypeQuery"]["ownerType"]
            result = [
                {k: v for k, v in idp.items() if k != "org"}
                for idp in self.idps.values()
                if idp["owner"] == owner and (idp["org"] in (None, org))
            ]
            return httpx.Response(200, json={"result": result})
        if path == "/management/v1/idps/saml" and "metadataUrl" in body:
            if not self.saml_metadata_reachable:
                missing = "Errors.Project.App.SAMLMetadataMissing"
                return httpx.Response(400, json={"message": missing})
            # Zitadel reads the document at the address and keeps it.
            url = body.pop("metadataUrl")
            assert url.startswith("https://")
            body["metadataXml"] = base64.b64encode(SAML_METADATA.encode()).decode()
        if path in (
            "/management/v1/idps/ldap",
            "/management/v1/idps/generic_oidc",
            "/management/v1/idps/saml",
        ):
            idp_id = self._id("idp")
            kind = path.rsplit("/", 1)[1].replace("generic_", "")
            config = {k: v for k, v in body.items() if k not in ("name", "providerOptions")}
            self.idps[idp_id] = {
                "id": idp_id,
                "name": body["name"],
                "type": f"PROVIDER_TYPE_{kind.upper()}",
                "owner": "IDP_OWNER_TYPE_ORG",
                "org": org,
                "config": {kind: config, "options": body["providerOptions"]},
                "state": "IDP_STATE_ACTIVE",
            }
            return httpx.Response(200, json={"id": idp_id})
        if path.startswith("/management/v1/idps/templates/") and method == "DELETE":
            idp_id = path.rsplit("/", 1)[1]
            idp = self.idps.get(idp_id)
            if not idp or idp["org"] != org:
                return httpx.Response(404, json={"message": "not found"})
            del self.idps[idp_id]
            return httpx.Response(200, json={})
        if path == "/management/v1/policies/login" and method == "GET":
            # Like Zitadel: booleans that are false are left out.
            policy = {k: v for k, v in self._policy(org).items() if v is not False}
            out: dict = {"policy": policy}
            if policy.get("isDefault"):
                out["isDefault"] = True
            return httpx.Response(200, json=out)
        if path == "/management/v1/policies/login" and method == "POST":
            if org in self.custom:
                return httpx.Response(409, json={"message": "exists"})
            idps = body.pop("idps", [])
            self.custom[org] = body
            self.links[org] = {i["idpId"] for i in idps}
            return httpx.Response(200, json={})
        if path == "/management/v1/policies/login" and method == "PUT":
            if org not in self.custom:
                return httpx.Response(404, json={"message": "no custom policy"})
            assert "idps" not in body and "isDefault" not in body
            self.custom[org].update(body)
            return httpx.Response(200, json={})
        if path == "/management/v1/policies/login" and method == "DELETE":
            self.custom.pop(org, None)
            self.links.pop(org, None)
            return httpx.Response(200, json={})
        if path == "/management/v1/policies/login/idps/_search":
            on_page = self.links[org] if org in self.custom else {"sys-google"}
            return httpx.Response(200, json={"result": [{"idpId": i} for i in sorted(on_page)]})
        if path == "/management/v1/policies/login/idps" and method == "POST":
            if org not in self.custom:
                return httpx.Response(400, json={"message": "default policy"})
            self.links[org].add(body["idpId"])
            return httpx.Response(200, json={})
        if path.startswith("/management/v1/policies/login/idps/") and method == "DELETE":
            self.links.get(org, set()).discard(path.rsplit("/", 1)[1])
            return httpx.Response(200, json={})
        if path.startswith("/management/v1/users/") and path.endswith("/idps/_search"):
            user_id = path.split("/")[4]
            links = self.user_links.get(user_id, set())
            return httpx.Response(200, json={"result": [{"idpId": i} for i in sorted(links)]})
        if path == "/v2/idp_intents":
            idp = self.idps.get(body["idpId"])
            if idp is None:
                return httpx.Response(404, json={"message": "no idp"})
            if "ldap" in body:
                user = self.directory.get(body["ldap"]["username"])
                if body["ldap"]["username"] == "zero-guid":
                    # What Zitadel answers when a person's objectGUID has a
                    # byte 0 and Postgres refuses the JSON event.
                    refused = "ERROR: unsupported Unicode escape sequence (SQLSTATE 22P05)"
                    return httpx.Response(500, json={"message": refused})
                if not user or user[0] != body["ldap"]["password"]:
                    failed = "Errors.User.ExternalIDP.LoginFailed"
                    return httpx.Response(412, json={"message": failed})
                intent_id = self._id("intent")
                self.intents[intent_id] = {
                    "idpId": body["idpId"],
                    "userName": body["ldap"]["username"],
                    "rawInformation": {"mail": [user[1]], "displayName": [user[2]]},
                }
                return httpx.Response(
                    200, json={"idpIntent": {"idpIntentId": intent_id, "idpIntentToken": "tok"}}
                )
            if not self.oidc_reachable:
                return httpx.Response(500, json={"message": "Errors.IDP.Discovery"})
            if idp["type"] == "PROVIDER_TYPE_SAML":
                if idp["config"]["saml"]["binding"] == "SAML_BINDING_POST":
                    return httpx.Response(
                        200,
                        json={
                            "formData": {
                                "url": "https://keycloak.example.com/realms/acme/protocol/saml",
                                "fields": {"SAMLRequest": "x"},
                            }
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "authUrl": "https://keycloak.example.com/realms/acme/protocol/saml?SAMLRequest=x"
                    },
                )
            return httpx.Response(
                200, json={"authUrl": "https://keycloak.example.com/realms/acme/auth?x=1"}
            )
        if path.startswith("/v2/idp_intents/"):
            intent = self.intents.get(path.rsplit("/", 1)[1])
            if intent is None or body["idpIntentToken"] != "tok":
                return httpx.Response(404, json={"message": "Errors.Intent.NotFound"})
            out: dict = {"idpInformation": intent}
            if intent.get("linkedUser"):
                out["userId"] = intent["linkedUser"]
            return httpx.Response(200, json=out)
        return httpx.Response(404, json={"message": f"unexpected {method} {path}"})


@pytest.fixture
def fake(tmp_path):
    return FakeZitadel()


@pytest.fixture
def identity(fake, tmp_path):
    token = tmp_path / "admin.pat"
    token.write_text("admin-pat\n")
    settings = Settings(
        zitadel_issuer="http://zitadel.test",
        zitadel_public_url="https://auth.example.com",
        zitadel_admin_token_path=str(token),
    )
    admin = ZitadelAdmin(settings, transport=httpx.MockTransport(fake.handler))
    return OrgIdentity(settings, ORG, admin=admin)


# --- the back end --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_call_names_the_org(identity, fake):
    await identity.providers()
    await identity.login()
    assert fake.calls
    # The handler refuses a call without the header; also, nothing of
    # the other org is ever listed.
    assert [p["id"] for p in await identity.providers()] == []


@pytest.mark.asyncio
async def test_adding_ldap_gives_the_org_its_own_settings_and_keeps_shared_providers(
    identity, fake
):
    idp_id = await identity.add_ldap(_ldap())
    assert fake.custom[ORG]["allowExternalIdp"] is True
    # The copy of the default keeps its other settings and the shared provider.
    assert fake.custom[ORG]["passwordCheckLifetime"] == "864000s"
    assert fake.custom[ORG]["secondFactors"] == ["SECOND_FACTOR_TYPE_OTP"]
    assert fake.links[ORG] == {"sys-google", idp_id}
    body = next(b for m, p, b in fake.calls if p == "/management/v1/idps/ldap")
    assert body["bindPassword"] == "bind-secret"
    assert body["userBase"] == "dn" and body["timeout"] == "10s"
    assert body["providerOptions"]["isAutoCreation"] is True
    assert "autoLinking" not in body["providerOptions"]
    [provider] = await identity.providers()
    assert provider["kind"] == "ldap" and provider["on_login_page"]
    assert provider["details"]["servers"] == ["ldap://samba:389"]
    assert "bind-secret" not in json.dumps(provider)
    login = await identity.login()
    assert login == {
        "password_login": True,
        "external_login": True,
        "mfa_required": False,
        "own_settings": True,
    }
    shared = await identity.shared_providers()
    assert shared == [
        {"id": "sys-google", "name": "Google", "kind": "google", "on_login_page": True}
    ]


@pytest.mark.asyncio
async def test_oidc_provider_body_and_secret(identity, fake):
    idp_id = await identity.add_oidc(_oidc())
    body = next(b for m, p, b in fake.calls if p == "/management/v1/idps/generic_oidc")
    assert body["issuer"] == "https://keycloak.example.com/realms/acme"
    assert body["usePkce"] is True and body["scopes"] == ["openid", "profile", "email"]
    [provider] = await identity.providers()
    assert provider["id"] == idp_id and provider["kind"] == "oidc"
    assert "client-secret" not in json.dumps(provider)


@pytest.mark.parametrize(
    "change,message",
    [
        ({"servers": ["http://dc1"]}, "isn't an LDAP server"),
        ({"servers": []}, "one to five"),
        ({"servers": ["ldaps://dc1:636"], "start_tls": True}, "StartTLS"),
        ({"timeout_seconds": 0}, "timeout"),
        ({"root_ca_pem": "not a cert"}, "PEM"),
    ],
)
def test_ldap_settings_are_checked(change, message):
    ldap = _ldap()
    for key, value in change.items():
        setattr(ldap, key, value)
    with pytest.raises(ValueError, match=message):
        ldap.validate()


@pytest.mark.asyncio
async def test_ldap_uses_a_text_id_by_default(identity, fake):
    await identity.add_ldap(_ldap())
    body = next(b for m, p, b in fake.calls if p == "/management/v1/idps/ldap")
    assert body["attributes"]["idAttribute"] == "sAMAccountName"
    [provider] = await identity.providers()
    assert provider["details"]["id_attribute"] == "sAMAccountName"
    assert provider["details"]["id_attribute_binary"] is False


@pytest.mark.parametrize(
    "change",
    [
        {"id_attribute": "objectGUID"},
        {"id_attribute": "objectSid"},
        {"id_attribute": "userCertificate;binary"},
        {"display_name_attribute": "thumbnailPhoto"},
    ],
)
def test_binary_ldap_attributes_are_refused(change):
    ldap = _ldap()
    for key, value in change.items():
        setattr(ldap, key, value)
    with pytest.raises(ValueError, match="holds bytes, not text"):
        ldap.validate()


@pytest.mark.asyncio
async def test_an_older_provider_with_a_binary_id_is_flagged(identity, fake):
    idp_id = await identity.add_ldap(_ldap())
    fake.idps[idp_id]["config"]["ldap"]["attributes"]["idAttribute"] = "objectGUID"
    [provider] = await identity.providers()
    assert provider["details"]["id_attribute"] == "objectGUID"
    assert provider["details"]["id_attribute_binary"] is True


@pytest.mark.asyncio
async def test_ldap_test_names_a_refused_binary_attribute(identity, fake):
    idp_id = await identity.add_ldap(_ldap())
    result = await identity.test_ldap(idp_id, "zero-guid", "any")
    assert result["ok"] is False
    assert "text id attribute such as sAMAccountName" in result["reason"]


@pytest.mark.parametrize(
    "issuer", ["http://keycloak.example.com", "https://", "https://k.example.com/?a=b"]
)
def test_oidc_issuer_must_be_https(issuer):
    oidc = _oidc()
    oidc.issuer = issuer
    with pytest.raises(ValueError):
        oidc.validate()


def test_root_ca_is_sent_base64():
    ldap = _ldap()
    ldap.root_ca_pem = "-----BEGIN CERTIFICATE-----\nAAA\n-----END CERTIFICATE-----\n"
    assert ldap.body()["rootCa"].startswith("LS0tLS1CRUdJTi")


@pytest.mark.asyncio
async def test_a_duplicate_name_is_refused(identity):
    await identity.add_ldap(_ldap())
    with pytest.raises(AdminConflict):
        await identity.add_ldap(_ldap())


@pytest.mark.asyncio
async def test_another_orgs_or_a_shared_provider_cant_be_removed(identity, fake):
    for idp_id in ("other-ldap", "sys-google"):
        with pytest.raises(AdminNotFound):
            await identity.remove(idp_id)
    assert "other-ldap" in fake.idps and "sys-google" in fake.idps
    assert not any(m == "DELETE" for m, _, _ in fake.calls)


@pytest.mark.asyncio
async def test_passwords_stay_on_until_the_admin_has_signed_in_through_the_provider(identity, fake):
    # Own settings with external sign-in on, but no provider on the page.
    fake.custom[ORG] = {k: v for k, v in DEFAULT_POLICY.items() if k != "idps"}
    fake.custom[ORG]["allowExternalIdp"] = True
    fake.links[ORG] = set()
    with pytest.raises(AdminConflict, match="add your organization's directory"):
        await identity.update_login({"password_login": False}, caller_id="u-admin")
    idp_id = await identity.add_ldap(_ldap())
    with pytest.raises(AdminConflict, match="lock you out"):
        await identity.update_login({"password_login": False}, caller_id="u-admin")
    with pytest.raises(AdminConflict, match="external sign-in must stay on"):
        await identity.update_login(
            {"password_login": False, "external_login": False}, caller_id="u-admin"
        )
    fake.user_links["u-admin"] = {idp_id}
    login = await identity.update_login({"password_login": False}, caller_id="u-admin")
    assert login["password_login"] is False
    assert fake.custom[ORG]["allowUsernamePassword"] is False
    # Now the last provider can't go.
    assert fake.links[ORG] == {idp_id}
    with pytest.raises(AdminConflict, match="last provider"):
        await identity.remove(idp_id)
    # Back to the default: passwords on again, the custom settings gone.
    login = await identity.reset_login()
    assert login["password_login"] is True and login["own_settings"] is False


@pytest.mark.asyncio
async def test_unknown_switch_is_refused(identity):
    with pytest.raises(ValueError):
        await identity.update_login({"self_registration": True}, caller_id="u-admin")


@pytest.mark.asyncio
async def test_mfa_can_be_required_for_the_org(identity, fake):
    login = await identity.update_login({"mfa_required": True}, caller_id="u-admin")
    assert login["mfa_required"] is True and login["own_settings"] is True
    assert fake.links[ORG] == {"sys-google"}


@pytest.mark.asyncio
async def test_ldap_test_sign_in(identity, fake):
    idp_id = await identity.add_ldap(_ldap())
    good = await identity.test_ldap(idp_id, "alice", "alice-pw")
    assert good == {
        "ok": True,
        "username": "alice",
        "email": "alice@ad.example.com",
        "display_name": "Alice Admin",
        "existing_user": False,
    }
    bad = await identity.test_ldap(idp_id, "alice", "wrong")
    assert bad["ok"] is False and "LoginFailed" in bad["reason"]
    with pytest.raises(ValueError):
        await identity.check_redirect(idp_id, "https://api.example.com/app/")


@pytest.mark.asyncio
async def test_oidc_check(identity, fake):
    idp_id = await identity.add_oidc(_oidc())
    ok = await identity.check_redirect(idp_id, "https://api.example.com/app/")
    assert ok == {"ok": True, "sign_in_host": "keycloak.example.com"}
    fake.oidc_reachable = False
    bad = await identity.check_redirect(idp_id, "https://api.example.com/app/")
    assert bad["ok"] is False and "Discovery" in bad["reason"]


@pytest.mark.asyncio
async def test_saml_from_a_metadata_address(identity, fake):
    idp_id = await identity.add_saml(_saml())
    sent = next(b for m, p, b in fake.calls if p == "/management/v1/idps/saml")
    assert sent["binding"] == "SAML_BINDING_REDIRECT"
    assert sent["nameIdFormat"] == "SAML_NAME_ID_FORMAT_PERSISTENT"
    assert sent["withSignedRequest"] is False and "signatureAlgorithm" not in sent
    assert sent["providerOptions"]["isAutoCreation"] is True
    [provider] = await identity.providers()
    assert provider["kind"] == "saml" and provider["on_login_page"] is True
    assert provider["details"] == {
        "idp_entity_id": "https://keycloak.example.com/realms/acme",
        "binding": "redirect",
        "signed_requests": False,
        "name_id_format": "persistent",
        "transient_mapping_attribute": "",
        "sp_entity_id": f"https://auth.example.com/idps/{idp_id}/saml/metadata",
        "sp_acs_url": f"https://auth.example.com/idps/{idp_id}/saml/acs",
    }
    assert (await identity.login())["external_login"] is True


@pytest.mark.asyncio
async def test_saml_from_a_document_with_post_binding(identity, fake):
    idp_id = await identity.add_saml(
        _saml(metadata_xml=SAML_METADATA, binding="post", signed_requests=True)
    )
    sent = next(b for m, p, b in fake.calls if p == "/management/v1/idps/saml")
    assert base64.b64decode(sent["metadataXml"]).decode() == SAML_METADATA
    assert "metadataUrl" not in sent
    assert sent["signatureAlgorithm"] == "SAML_SIGNATURE_RSA_SHA256"
    checked = await identity.check_redirect(idp_id, "https://api.example.com/app/")
    assert checked == {"ok": True, "sign_in_host": "keycloak.example.com"}


@pytest.mark.asyncio
async def test_saml_metadata_that_cant_be_read(identity, fake):
    fake.saml_metadata_reachable = False
    with pytest.raises(UpstreamError):
        await identity.add_saml(_saml())
    assert await identity.providers() == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"metadata_url": None}, "either the metadata address or the metadata document"),
        ({"metadata_xml": SAML_METADATA}, "either the metadata address or the metadata document"),
        ({"metadata_url": "http://idp.example.com/md"}, "https://"),
        ({"metadata_url": "https://idp.example.com/" + "m" * 200}, "at most 200"),
        ({"metadata_url": None, "metadata_xml": "<html/>"}, "IDPSSODescriptor"),
        ({"binding": "artifact"}, "binding"),
        ({"name_id_format": "kerberos"}, "name id format"),
        ({"name_id_format": "transient"}, "transient"),
    ],
)
def test_saml_settings_are_checked(change, message):
    saml = _saml()
    for key, value in change.items():
        setattr(saml, key, value)
    with pytest.raises(ValueError, match=message):
        saml.validate()


@pytest.mark.asyncio
async def test_an_ldap_provider_cant_be_checked_as_a_redirect(identity):
    idp_id = await identity.add_ldap(_ldap())
    with pytest.raises(ValueError, match="OpenID Connect or SAML"):
        await identity.check_redirect(idp_id, "https://api.example.com/app/")


# --- the API ------------------------------------------------------------------------


class FakeOrgIdentity:
    def __init__(self, org_id: str) -> None:
        self.org_id = org_id
        self.added: list = []
        self.removed: list[str] = []
        self.login_changes: list = []

    async def org(self):
        return {"id": self.org_id, "name": "Test Org", "primary_domain": "test.example"}

    async def login(self):
        return {
            "password_login": True,
            "external_login": False,
            "mfa_required": False,
            "own_settings": False,
        }

    async def providers(self):
        return [
            {
                "id": "idp1",
                "name": "Corp AD",
                "kind": "ldap",
                "state": "active",
                "on_login_page": True,
                "auto_create_users": True,
                "details": {"servers": ["ldap://dc1:389"]},
            }
        ]

    async def shared_providers(self):
        return []

    async def add_ldap(self, ldap):
        self.added.append(ldap)
        return "idp1"

    async def add_oidc(self, oidc):
        oidc.validate()
        self.added.append(oidc)
        return "idp1"

    async def remove(self, idp_id):
        if idp_id != "idp1":
            raise AdminNotFound("no such provider")
        self.removed.append(idp_id)
        return {}

    async def test_ldap(self, idp_id, username, password):
        return {"ok": True, "username": username, "email": None, "display_name": None}

    async def add_saml(self, saml):
        self.added.append(saml)
        return "idp1"

    async def check_redirect(self, idp_id, return_url):
        self.return_url = return_url
        return {"ok": True, "sign_in_host": "idp.example.com"}

    async def start_sign_in_test(self, idp_id, return_url):
        self.test_return = return_url
        return {"ok": True, "auth_url": "https://idp.example.com/auth"}

    async def sign_in_test_result(self, idp_id, intent_id, token):
        return {
            "ok": True,
            "username": "dana",
            "email": "dana@acme.example",
            "display_name": "Dana",
            "existing_user": False,
            "missing": [],
        }

    async def update_login(self, changes, *, caller_id):
        self.login_changes.append((changes, caller_id))
        if changes.get("password_login") is False:
            raise AdminConflict("would lock you out")
        return {**await self.login(), **changes, "own_settings": True}

    async def reset_login(self):
        return await self.login()


@pytest.fixture
def backend(monkeypatch):
    made: dict[str, FakeOrgIdentity] = {}

    def make(org_id):
        made.setdefault(org_id, FakeOrgIdentity(org_id))
        return made[org_id]

    monkeypatch.setattr(org_identity_router, "org_identity", make)
    monkeypatch.setenv("SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH", "/run/secrets/admin.pat")
    return made


LDAP_BODY = {
    "name": "Corp AD",
    "servers": ["ldap://dc1:389"],
    "base_dn": "DC=corp,DC=example",
    "bind_dn": "ldapbind@corp.example",
    "bind_password": "very-secret-bind",
}


async def _audit(factory, action):
    async with factory() as session:
        rows = await session.scalars(select(AuditEvent).where(AuditEvent.action == action))
        return rows.all()


@pytest.mark.asyncio
async def test_says_when_the_zitadel_account_is_missing(api_client):
    resp = await api_client.get("/v1/org/identity")
    assert resp.status_code == 200
    assert resp.json()["configured"] is False


@pytest.mark.asyncio
async def test_read_shows_the_callers_org_only(api_client, backend):
    resp = await api_client.get("/v1/org/identity")
    assert resp.status_code == 200
    data = resp.json()
    assert data["org"]["id"] == DEFAULT_TEST_ORG
    assert data["sign_in_scope"] == f"urn:zitadel:iam:org:id:{DEFAULT_TEST_ORG}"
    assert list(backend) == [DEFAULT_TEST_ORG]


@pytest.mark.asyncio
@pytest.mark.parametrize("roles", [("editor",), ("viewer",)])
async def test_only_org_admins(api_client, make_token, backend, roles):
    headers = {"Authorization": f"Bearer {make_token(roles=roles)}"}
    assert (await api_client.get("/v1/org/identity", headers=headers)).status_code == 403
    resp = await api_client.post("/v1/org/identity/providers/ldap", json=LDAP_BODY, headers=headers)
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_a_user_without_an_org_gets_409(api_client, make_token, backend):
    headers = {"Authorization": f"Bearer {make_token(org_id=None, roles=(), user_id='solo')}"}
    assert (await api_client.get("/v1/org/identity", headers=headers)).status_code == 409


@pytest.mark.asyncio
async def test_adding_ldap_is_audited_without_the_password(
    api_client, backend, sqlite_session_factory
):
    resp = await api_client.post("/v1/org/identity/providers/ldap", json=LDAP_BODY)
    assert resp.status_code == 201, resp.text
    assert resp.json()["id"] == "idp1"
    assert "very-secret-bind" not in resp.text
    [ldap] = backend[DEFAULT_TEST_ORG].added
    assert ldap.bind_password == "very-secret-bind" and ldap.servers == ["ldap://dc1:389"]
    [event] = await _audit(sqlite_session_factory, "org.identity.provider_add")
    assert event.org_id == DEFAULT_TEST_ORG
    assert "very-secret-bind" not in json.dumps(event.details)
    assert event.details["kind"] == "ldap"


@pytest.mark.asyncio
async def test_bad_ldap_names_are_422(api_client, backend):
    body = {**LDAP_BODY, "user_filters": ["uid)(objectClass=*"]}
    resp = await api_client.post("/v1/org/identity/providers/ldap", json=body)
    assert resp.status_code == 422
    body = {**LDAP_BODY, "surprise": 1}
    assert (await api_client.post("/v1/org/identity/providers/ldap", json=body)).status_code == 422
    body = {**LDAP_BODY, "id_attribute": "objectGUID"}
    resp = await api_client.post("/v1/org/identity/providers/ldap", json=body)
    assert resp.status_code == 422 and "holds bytes" in json.dumps(resp.json())


@pytest.mark.asyncio
async def test_adding_oidc_never_logs_the_secret(api_client, backend, sqlite_session_factory):
    body = {
        "name": "Keycloak",
        "issuer": "https://keycloak.example.com/realms/acme",
        "client_id": "zitadel",
        "client_secret": "kc-client-secret",
    }
    resp = await api_client.post("/v1/org/identity/providers/oidc", json=body)
    assert resp.status_code == 201
    [event] = await _audit(sqlite_session_factory, "org.identity.provider_add")
    assert "kc-client-secret" not in json.dumps(event.details)


@pytest.mark.asyncio
async def test_adding_saml_is_audited_without_the_document(
    api_client, backend, sqlite_session_factory
):
    body = {"name": "Uni SAML", "metadata_xml": SAML_METADATA, "binding": "post"}
    resp = await api_client.post("/v1/org/identity/providers/saml", json=body)
    assert resp.status_code == 201
    [added] = backend[DEFAULT_TEST_ORG].added
    assert added.metadata_xml == SAML_METADATA and added.binding == "post"
    [event] = await _audit(sqlite_session_factory, "org.identity.provider_add")
    assert event.details["kind"] == "saml" and event.details["metadata_document"] is True
    assert "IDPSSODescriptor" not in json.dumps(event.details)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"name": "x"},
        {"name": "x", "metadata_url": "https://a", "metadata_xml": SAML_METADATA},
        {"name": "x", "metadata_url": "https://a", "binding": "artifact"},
        {"name": "x", "metadata_url": "https://a", "name_id_format": "transient"},
    ],
)
async def test_bad_saml_settings_are_422(api_client, backend, body):
    resp = await api_client.post("/v1/org/identity/providers/saml", json=body)
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_remove_unknown_is_404_and_audited(api_client, backend, sqlite_session_factory):
    assert (await api_client.delete("/v1/org/identity/providers/nope")).status_code == 404
    assert (await api_client.delete("/v1/org/identity/providers/a..b")).status_code == 404
    assert (await api_client.delete("/v1/org/identity/providers/idp1")).status_code == 204
    events = await _audit(sqlite_session_factory, "org.identity.provider_remove")
    # The refused id and the removal; "a..b" never reaches the back end.
    assert sorted(e.outcome for e in events) == ["failure", "success"]


@pytest.mark.asyncio
async def test_ldap_test_never_logs_the_password(api_client, backend, sqlite_session_factory):
    resp = await api_client.post(
        "/v1/org/identity/providers/idp1/test",
        json={"username": "alice", "password": "alice-secret"},
    )
    assert resp.status_code == 200 and resp.json()["ok"] is True
    [event] = await _audit(sqlite_session_factory, "org.identity.provider_test")
    assert event.details["username"] == "alice" and "alice-secret" not in json.dumps(event.details)


@pytest.mark.asyncio
async def test_oidc_check_returns_to_this_server(api_client, backend):
    resp = await api_client.post("/v1/org/identity/providers/idp1/test")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "reason": None, "sign_in_host": "idp.example.com"}
    assert backend[DEFAULT_TEST_ORG].return_url.endswith("/app/")


@pytest.mark.asyncio
async def test_login_change_names_the_caller_and_refusals_are_409(
    api_client, backend, sqlite_session_factory
):
    resp = await api_client.patch("/v1/org/identity/login", json={"mfa_required": True})
    assert resp.status_code == 200 and resp.json()["mfa_required"] is True
    resp = await api_client.patch("/v1/org/identity/login", json={"password_login": False})
    assert resp.status_code == 409
    assert [c for _, c in backend[DEFAULT_TEST_ORG].login_changes] == ["user-test", "user-test"]
    events = await _audit(sqlite_session_factory, "org.identity.login_update")
    assert sorted(e.outcome for e in events) == ["denied", "success"]
    assert (await api_client.patch("/v1/org/identity/login", json={})).status_code == 422
    assert (await api_client.delete("/v1/org/identity/login")).status_code == 200


# --- guided setup: issuers as admins paste them, and a real test sign-in -------------

TENANT = "8f2e1c4a-1b2c-4d5e-8f90-123456789abc"
APP = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"


@pytest.mark.parametrize(
    "pasted",
    [
        f"https://login.microsoftonline.com/{TENANT}/v2.0",
        f"https://login.microsoftonline.com/{TENANT}/v2.0/",
        f"https://login.microsoftonline.com/{TENANT}/v2.0/.well-known/openid-configuration",
        f"https://login.microsoftonline.com/{TENANT}",
        f"https://login.microsoftonline.com/{TENANT}/.well-known/openid-configuration",
        f"https://sts.windows.net/{TENANT}/",
        f"  https://login.microsoftonline.com/{TENANT.upper()}/oauth2/v2.0/authorize ",
    ],
)
def test_entra_issuers_become_the_v2_one(pasted):
    expected = f"https://login.microsoftonline.com/{TENANT}/v2.0"
    assert normalize_oidc(pasted, APP, "s3cr3t~value") == expected


@pytest.mark.parametrize(
    "issuer,client_id,secret,message",
    [
        ("https://login.microsoftonline.com/common/v2.0", APP, "v", "any Microsoft account"),
        ("https://login.microsoftonline.com/organizations/v2.0", APP, "v", "any Microsoft"),
        ("https://login.microsoftonline.com/contoso.com/v2.0", APP, "v", "not a domain"),
        (f"https://login.microsoftonline.com/{TENANT}/v2.0", TENANT, "v", "same as the directory"),
        (f"https://login.microsoftonline.com/{TENANT}/v2.0", "swarmforge", "v", "a GUID"),
        (f"https://login.microsoftonline.com/{TENANT}/v2.0", APP, APP.upper(), "Secret ID"),
    ],
)
def test_entra_mistakes_are_named(issuer, client_id, secret, message):
    with pytest.raises(ValueError, match=message):
        normalize_oidc(issuer, client_id, secret)


@pytest.mark.parametrize(
    "pasted,expected",
    [
        (
            "https://accounts.google.com/.well-known/openid-configuration",
            "https://accounts.google.com",
        ),
        ("https://acme-admin.okta.com/", "https://acme.okta.com"),
        (
            "https://acme.okta.com/oauth2/default/.well-known/openid-configuration",
            "https://acme.okta.com/oauth2/default",
        ),
        (
            "https://sso.acme.com/realms/acme/protocol/openid-connect/auth",
            "https://sso.acme.com/realms/acme",
        ),
        (
            "https://sso.acme.com:8443/auth/realms/acme/",
            "https://sso.acme.com:8443/auth/realms/acme",
        ),
        (
            "https://adfs.acme.com/adfs/.well-known/openid-configuration",
            "https://adfs.acme.com/adfs",
        ),
        ("https://idp.acme.com/oidc/", "https://idp.acme.com/oidc"),
    ],
)
def test_other_issuers_are_tidied(pasted, expected):
    client = "123-abc.apps.googleusercontent.com" if "google" in pasted else "swarmforge"
    assert normalize_oidc(pasted, client, "secret") == expected


def test_a_google_client_id_is_checked():
    with pytest.raises(ValueError, match="apps.googleusercontent.com"):
        normalize_oidc("https://accounts.google.com", "swarmforge", "secret")


@pytest.mark.parametrize(
    "issuer,preset",
    [
        (f"https://login.microsoftonline.com/{TENANT}/v2.0", "entra"),
        ("https://accounts.google.com", "google"),
        ("https://acme.okta.com", "okta"),
        ("https://sso.acme.com/realms/acme", "keycloak"),
        ("https://adfs.acme.com/adfs", "adfs"),
        ("https://idp.acme.com", ""),
    ],
)
def test_presets_are_recognised(issuer, preset):
    assert oidc_preset(issuer) == preset


@pytest.mark.asyncio
async def test_entra_is_added_with_the_v2_issuer_and_id_token_mapping(identity, fake):
    await identity.add_oidc(
        OidcSettings(
            name="Microsoft",
            issuer=f"https://login.microsoftonline.com/{TENANT}/v2.0/.well-known/openid-configuration",
            client_id=APP,
            client_secret="s3cr3t~value",
        )
    )
    body = next(b for m, p, b in fake.calls if p == "/management/v1/idps/generic_oidc")
    assert body["issuer"] == f"https://login.microsoftonline.com/{TENANT}/v2.0"
    assert body["isIdTokenMapping"] is True
    [provider] = await identity.providers()
    assert provider["details"]["preset"] == "entra"


def _finish_sign_in(fake, idp_id, raw, linked=None):
    intent_id = fake._id("intent")
    fake.intents[intent_id] = {
        "idpId": idp_id,
        "userName": "dana@acme.example",
        "rawInformation": raw,
        "oauth": {"accessToken": "at-secret", "idToken": "id-secret"},
        "linkedUser": linked,
    }
    return intent_id


@pytest.mark.asyncio
async def test_a_real_sign_in_test(identity, fake):
    idp_id = await identity.add_oidc(_oidc())
    started = await identity.start_sign_in_test(idp_id, "https://api.example.com/app/sign-in")
    assert started == {"ok": True, "auth_url": "https://keycloak.example.com/realms/acme/auth?x=1"}
    start = next(b for m, p, b in fake.calls if p == "/v2/idp_intents")
    assert start["urls"]["successUrl"] == start["urls"]["failureUrl"]

    intent = _finish_sign_in(fake, idp_id, {"email": "dana@acme.example", "name": "Dana"})
    result = await identity.sign_in_test_result(idp_id, intent, "tok")
    assert result == {
        "ok": True,
        "username": "dana@acme.example",
        "email": "dana@acme.example",
        "display_name": "Dana",
        "existing_user": False,
        "missing": [],
    }
    assert "secret" not in json.dumps(result)


@pytest.mark.asyncio
async def test_a_sign_in_without_an_email_says_so(identity, fake):
    idp_id = await identity.add_oidc(_oidc())
    intent = _finish_sign_in(fake, idp_id, {"preferred_username": "dana@acme.example"}, "u-1")
    result = await identity.sign_in_test_result(idp_id, intent, "tok")
    assert result["ok"] is True and result["missing"] == ["email", "name"]
    assert result["existing_user"] is True


@pytest.mark.asyncio
async def test_saml_attributes_are_read(identity, fake):
    idp_id = await identity.add_saml(_saml())
    claims = "http://schemas.xmlsoap.org/ws/2005/05/identity/claims"
    raw = {
        "id": "G-1234",
        "Response": {
            "Attributes": {
                f"{claims}/EmailAddress": ["d@acme.example"],
                "http://schemas.microsoft.com/identity/claims/displayname": ["Dana D"],
            }
        },
    }
    intent = _finish_sign_in(fake, idp_id, raw)
    result = await identity.sign_in_test_result(idp_id, intent, "tok")
    assert result["email"] == "d@acme.example" and result["display_name"] == "Dana D"


@pytest.mark.asyncio
async def test_a_sign_in_through_another_provider_or_a_bad_token_isnt_accepted(identity, fake):
    first = await identity.add_oidc(_oidc("One"))
    second = await identity.add_oidc(_oidc("Two"))
    intent = _finish_sign_in(fake, second, {"email": "x@y"})
    other = await identity.sign_in_test_result(first, intent, "tok")
    assert other["ok"] is False and "another provider" in other["reason"]
    bad = await identity.sign_in_test_result(second, intent, "wrong")
    assert bad["ok"] is False
    with pytest.raises(AdminNotFound):
        await identity.sign_in_test_result("other-ldap", intent, "tok")


@pytest.mark.asyncio
async def test_sign_in_test_with_saml_post_and_unreachable(identity, fake):
    idp_id = await identity.add_saml(_saml(binding="post"))
    started = await identity.start_sign_in_test(idp_id, "https://api.example.com/app/sign-in")
    assert started["form_url"].startswith("https://keycloak.example.com/")
    assert started["form_fields"] == {"SAMLRequest": "x"}
    fake.oidc_reachable = False
    down = await identity.start_sign_in_test(idp_id, "https://api.example.com/app/sign-in")
    assert down["ok"] is False and "Discovery" in down["reason"]
    ldap_id = await identity.add_ldap(_ldap())
    with pytest.raises(ValueError):
        await identity.start_sign_in_test(ldap_id, "https://api.example.com/app/sign-in")


@pytest.mark.asyncio
async def test_sign_in_test_api_returns_to_the_sign_in_page_and_is_audited(
    api_client, backend, sqlite_session_factory
):
    resp = await api_client.post("/v1/org/identity/providers/idp1/sign-in-test")
    assert resp.status_code == 200
    assert resp.json()["auth_url"] == "https://idp.example.com/auth"
    assert backend[DEFAULT_TEST_ORG].test_return.endswith("/app/sign-in?idp_test=idp1")
    resp = await api_client.post(
        "/v1/org/identity/providers/idp1/sign-in-test/result",
        json={"intent_id": "intent1", "token": "tok-secret"},
    )
    assert resp.status_code == 200 and resp.json()["email"] == "dana@acme.example"
    events = await _audit(sqlite_session_factory, "org.identity.provider_test")
    assert [e.details["step"] for e in events] == ["start", "result"]
    assert "tok-secret" not in json.dumps([e.details for e in events])
    bad = await api_client.post(
        "/v1/org/identity/providers/idp1/sign-in-test/result",
        json={"intent_id": "../x", "token": "t"},
    )
    assert bad.status_code == 422


@pytest.mark.asyncio
async def test_adding_entra_with_the_tenant_as_client_id_is_422(api_client, backend):
    resp = await api_client.post(
        "/v1/org/identity/providers/oidc",
        json={
            "name": "Microsoft",
            "issuer": f"https://login.microsoftonline.com/{TENANT}/v2.0",
            "client_id": TENANT,
            "client_secret": "value",
        },
    )
    assert resp.status_code == 422
    assert "tenant" in resp.text
