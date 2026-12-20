"""Zitadel, for the system admin API: the instance's sign-in settings,
its identity providers (Google, Microsoft), the mail server it sends
through, and who is a system admin.

**Two credentials.**

- Instance settings (sign-in methods, identity providers, mail) need an
  instance owner: the token of the service account
  `swarmforge-admin-api` (instance role `IAM_OWNER`), in the file
  `SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH` (deploy/ensure_members_account.py
  --account admin). Without it these answer 501.
- Who is a system admin is role grants, which the member-management
  account (`IAM_USER_MANAGER`, `SWARMFORGE_ZITADEL_API_TOKEN_PATH`)
  already may change. So that part works on every install that has
  member management.

**Which settings.** The instance's *default* sign-in settings, which
every org uses unless it was given settings of its own in Zitadel's
console. Changing them changes how everyone signs in.

**System admins.** A system admin holds the role `system_admin` on the
main project ("SwarmForge Studio API") in the platform org
(`SWARMFORGE_PLATFORM_ORG_ID`); only users of that org can hold it
(app/api/auth.py). Granting it here also grants the "SwarmForge
System" project (deploy/ensure_system_access.py), which is what lets
them sign in to Grafana and the Temporal UI, so a new system admin
reaches those tools at once, with no installer run. `sync_system_admins`
puts the system project back in step with the main project when a
grant was changed elsewhere (Zitadel's console); the API runs it on a
timer (`SWARMFORGE_SYSTEM_ADMIN_SYNC_SECONDS`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.admin.common import (
    AdminConflict,
    AdminNotConfigured,
    AdminNotFound,
    UpstreamError,
    error_message,
    read_token,
)
from app.api.config import Settings
from app.api.zitadel_members import _api_base, _host_header

logger = logging.getLogger(__name__)

SERVICE = "Zitadel"
SYSTEM_ADMIN_ROLE = "system_admin"
SYSTEM_PROJECT_NAME = "SwarmForge System"
SMTP_DESCRIPTION = "SwarmForge SMTP"  # what deploy/ensure_smtp.py adds
_EMAIL_ACTIVE = "EMAIL_PROVIDER_ACTIVE"
_GRANT_ACTIVE = "USER_GRANT_STATE_ACTIVE"
_TIMEOUT = 15.0

# The sign-in settings this API changes, by our name -> Zitadel's.
LOGIN_SWITCHES = {
    "password_login": "allowUsernamePassword",
    "self_registration": "allowRegister",
    "external_login": "allowExternalIdp",
    "mfa_required": "forceMfa",
    "hide_password_reset": "hidePasswordReset",
}
_PASSKEYS_ALLOWED = "PASSWORDLESS_TYPE_ALLOWED"
_PASSKEYS_NOT_ALLOWED = "PASSWORDLESS_TYPE_NOT_ALLOWED"
# What Zitadel's update takes; it replaces the whole policy, so every
# one of these is sent back as it was unless changed.
_LOGIN_POLICY_FIELDS = (
    "allowUsernamePassword",
    "allowRegister",
    "allowExternalIdp",
    "forceMfa",
    "forceMfaLocalOnly",
    "passwordlessType",
    "hidePasswordReset",
    "ignoreUnknownUsernames",
    "defaultRedirectUri",
    "passwordCheckLifetime",
    "externalLoginCheckLifetime",
    "mfaInitSkipLifetime",
    "secondFactorCheckLifetime",
    "multiFactorCheckLifetime",
    "allowDomainDiscovery",
    "disableLoginWithEmail",
    "disableLoginWithPhone",
)

IDP_KINDS = ("google", "microsoft")
_IDP_TYPES = {"IDP_TYPE_GOOGLE": "google", "IDP_TYPE_AZURE_AD": "microsoft"}
MICROSOFT_TENANTS = {
    "organizations": "AZURE_AD_TENANT_TYPE_ORGANISATIONS",
    "common": "AZURE_AD_TENANT_TYPE_COMMON",
    "consumers": "AZURE_AD_TENANT_TYPE_CONSUMERS",
}


@dataclass
class MailSettings:
    host: str
    sender_address: str
    user: str = ""
    # None on an update: keep the one Zitadel has.
    password: str | None = None
    sender_name: str = "SwarmForge Studio"
    reply_to: str = ""
    tls: bool = True

    def body(self) -> dict[str, Any]:
        return {
            "senderAddress": self.sender_address,
            "senderName": self.sender_name,
            "tls": self.tls,
            "host": self.host,
            "user": self.user,
            "replyToAddress": self.reply_to,
            "description": SMTP_DESCRIPTION,
        }


@dataclass
class SystemAdmin:
    user_id: str
    email: str | None
    display_name: str | None
    username: str | None
    state: str
    # Holds the "SwarmForge System" project too, so may sign in to
    # Grafana and the Temporal UI.
    tools_access: bool


@dataclass
class SyncResult:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def admin_configured(settings: Settings) -> bool:
    return bool(settings.zitadel_admin_token_path)


def members_configured(settings: Settings) -> bool:
    return bool(settings.zitadel_api_token_path)


class ZitadelAdmin:
    """`transport` is for tests."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self._base = _api_base(settings)
        self._transport = transport
        self._projects: dict[str, str | None] = {}

    # --- calls ---------------------------------------------------------------

    def _token(self, kind: str) -> str:
        if kind == "admin":
            return read_token(
                self.settings.zitadel_admin_token_path,
                "SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH",
                "Changing Zitadel's settings (sign-in, identity providers, mail)",
            )
        return read_token(
            self.settings.zitadel_api_token_path,
            "SWARMFORGE_ZITADEL_API_TOKEN_PATH",
            "Managing system admins (it uses the member-management account)",
        )

    def _platform_org(self) -> str:
        org = self.settings.system_admin_org_id()
        if not org:
            raise AdminNotConfigured(
                "the platform org isn't set (SWARMFORGE_PLATFORM_ORG_ID), so this server "
                "can't tell who is a system admin"
            )
        return org

    async def _call(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        token: str = "admin",
        org_id: str | None = None,
        ok: tuple[int, ...] = (),
    ) -> tuple[int, dict]:
        headers = {
            "Authorization": f"Bearer {self._token(token)}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        host = _host_header(self.settings, self._base)
        if host:
            headers["Host"] = host
        if org_id:
            headers["x-zitadel-orgid"] = org_id
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, transport=self._transport) as client:
                response = await client.request(
                    method, f"{self._base}{path}", headers=headers, json=body
                )
        except httpx.HTTPError as exc:
            raise UpstreamError(SERVICE, 0, f"can't be reached: {type(exc).__name__}") from exc
        if response.status_code >= 400 and response.status_code not in ok:
            raise UpstreamError(SERVICE, response.status_code, error_message(response, SERVICE))
        if not response.content:
            return response.status_code, {}
        data = response.json()
        return response.status_code, (data if isinstance(data, dict) else {})

    async def ready(self) -> bool:
        """Zitadel's own readiness, without a credential."""
        headers = {}
        host = _host_header(self.settings, self._base)
        if host:
            headers["Host"] = host
        try:
            async with httpx.AsyncClient(timeout=5.0, transport=self._transport) as client:
                response = await client.get(f"{self._base}/debug/ready", headers=headers)
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    async def token_works(self, kind: str) -> bool | None:
        """None when that token isn't set up; else whether Zitadel takes it."""
        try:
            await self._call("GET", "/auth/v1/users/me", token=kind)
        except AdminNotConfigured:
            return None
        except UpstreamError:
            return False
        return True

    # --- sign-in settings -----------------------------------------------------

    async def _login_policy_raw(self) -> dict:
        _, body = await self._call("GET", "/admin/v1/policies/login")
        return dict(body.get("policy") or {})

    async def login_policy(self) -> dict[str, bool]:
        policy = await self._login_policy_raw()
        settings = {name: bool(policy.get(key)) for name, key in LOGIN_SWITCHES.items()}
        settings["passkeys"] = policy.get("passwordlessType") == _PASSKEYS_ALLOWED
        return settings

    async def update_login_policy(self, changes: dict[str, bool]) -> dict[str, bool]:
        """Changes only the given switches (names in LOGIN_SWITCHES, and
        `passkeys`). Refuses a change that would leave nobody a way to
        sign in."""
        unknown = set(changes) - set(LOGIN_SWITCHES) - {"passkeys"}
        if unknown:
            raise ValueError(f"unknown sign-in settings: {', '.join(sorted(unknown))}")
        policy = await self._login_policy_raw()
        body = {key: policy[key] for key in _LOGIN_POLICY_FIELDS if key in policy}
        for name, value in changes.items():
            if name == "passkeys":
                body["passwordlessType"] = _PASSKEYS_ALLOWED if value else _PASSKEYS_NOT_ALLOWED
            else:
                body[LOGIN_SWITCHES[name]] = bool(value)
        if not body.get("allowUsernamePassword"):
            providers = await self._login_page_providers()
            if not body.get("allowExternalIdp") or not providers:
                raise AdminConflict(
                    "turning off password sign-in would leave no way to sign in: first add "
                    "an identity provider (Google or Microsoft) and allow external sign-in"
                )
        if body != {key: policy[key] for key in _LOGIN_POLICY_FIELDS if key in policy}:
            await self._call("PUT", "/admin/v1/policies/login", body)
        return await self.login_policy()

    # --- identity providers ---------------------------------------------------

    async def _login_page_providers(self) -> set[str]:
        _, body = await self._call("POST", "/admin/v1/policies/login/idps/_search", {})
        return {str(i.get("idpId")) for i in body.get("result") or [] if i.get("idpId")}

    async def identity_providers(self) -> list[dict[str, Any]]:
        _, body = await self._call("POST", "/admin/v1/idps/templates/_search", {})
        on_login_page = await self._login_page_providers()
        providers = []
        for idp in body.get("result") or []:
            idp_id = str(idp.get("id", ""))
            providers.append(
                {
                    "id": idp_id,
                    "name": idp.get("name") or "",
                    "kind": _IDP_TYPES.get(str(idp.get("type", "")), "other"),
                    "state": str(idp.get("state", "")).removeprefix("IDP_STATE_").lower()
                    or "active",
                    "on_login_page": idp_id in on_login_page,
                }
            )
        return providers

    async def add_identity_provider(
        self,
        kind: str,
        name: str,
        client_id: str,
        client_secret: str,
        *,
        tenant: str = "organizations",
        auto_create_users: bool = False,
    ) -> str:
        """Adds a Google or Microsoft sign-in, puts it on the login page
        and allows external sign-in. Returns its id. `tenant` (Microsoft
        only): organizations, common, consumers, or a tenant id."""
        options = {
            "isLinkingAllowed": True,
            "isCreationAllowed": True,
            "isAutoCreation": auto_create_users,
            "isAutoUpdate": True,
        }
        scopes = ["openid", "profile", "email"]
        if kind == "google":
            path = "/admin/v1/idps/google"
            body: dict[str, Any] = {
                "name": name,
                "clientId": client_id,
                "clientSecret": client_secret,
                "scopes": scopes,
                "providerOptions": options,
            }
        elif kind == "microsoft":
            path = "/admin/v1/idps/azure"
            tenant_body = (
                {"tenantType": MICROSOFT_TENANTS[tenant]}
                if tenant in MICROSOFT_TENANTS
                else {"tenantId": tenant}
            )
            body = {
                "name": name,
                "clientId": client_id,
                "clientSecret": client_secret,
                "tenant": tenant_body,
                "emailVerified": True,
                "scopes": scopes,
                "providerOptions": options,
            }
        else:
            raise ValueError(f"kind must be one of {', '.join(IDP_KINDS)}")
        for existing in await self.identity_providers():
            if existing["name"] == name:
                raise AdminConflict(f"an identity provider named {name!r} already exists")
        _, created = await self._call("POST", path, body)
        idp_id = str(created.get("id", ""))
        await self._call("POST", "/admin/v1/policies/login/idps", {"idpId": idp_id}, ok=(409,))
        policy = await self._login_policy_raw()
        if not policy.get("allowExternalIdp"):
            await self.update_login_policy({"external_login": True})
        return idp_id

    async def remove_identity_provider(self, idp_id: str) -> dict[str, Any]:
        providers = {p["id"]: p for p in await self.identity_providers()}
        provider = providers.get(idp_id)
        if provider is None:
            raise AdminNotFound(f"no identity provider with id {idp_id!r}")
        policy = await self._login_policy_raw()
        others = [p for p in providers.values() if p["id"] != idp_id and p["on_login_page"]]
        if not policy.get("allowUsernamePassword") and not others:
            raise AdminConflict(
                "password sign-in is off and this is the last identity provider on the login "
                "page; removing it would leave no way to sign in"
            )
        await self._call("DELETE", f"/admin/v1/policies/login/idps/{idp_id}", ok=(404,))
        await self._call("DELETE", f"/admin/v1/idps/{idp_id}", ok=(404,))
        return provider

    # --- mail -------------------------------------------------------------------

    async def _mail_provider(self) -> dict | None:
        _, found = await self._call("POST", "/admin/v1/email/_search", {})
        smtp = [p for p in found.get("result") or [] if "smtp" in p]
        for provider in smtp:
            if provider.get("description") == SMTP_DESCRIPTION:
                return dict(provider)
        for provider in smtp:
            if provider.get("state") == _EMAIL_ACTIVE:
                return dict(provider)
        return None

    async def mail(self) -> dict[str, Any] | None:
        provider = await self._mail_provider()
        if provider is None:
            return None
        smtp = provider.get("smtp") or {}
        return {
            "id": str(provider.get("id", "")),
            "active": provider.get("state") == _EMAIL_ACTIVE,
            "host": smtp.get("host") or "",
            "user": smtp.get("user") or "",
            "sender_address": smtp.get("senderAddress") or "",
            "sender_name": smtp.get("senderName") or "",
            "reply_to": smtp.get("replyToAddress") or "",
            "tls": bool(smtp.get("tls")),
        }

    async def set_mail(self, mail: MailSettings) -> dict[str, Any]:
        """Adds or updates the mail server and makes it the active one."""
        _, domain = await self._call("GET", "/admin/v1/policies/domain")
        if (domain.get("policy") or {}).get("smtpSenderAddressMatchesInstanceDomain"):
            raise AdminConflict(
                "Zitadel is set to send only from its own domain, so it can't send as "
                f"{mail.sender_address}; turn off 'SMTP sender address matches instance "
                "domain' in Zitadel's domain settings"
            )
        existing = await self._mail_provider()
        if existing:
            provider_id = str(existing["id"])
            # The password goes through its own call: an update that
            # carries it breaks Zitadel's smtp projection (ensure_smtp.py).
            await self._call("PUT", f"/admin/v1/email/smtp/{provider_id}", mail.body())
            if mail.user and mail.password:
                await self._call(
                    "PUT",
                    f"/admin/v1/email/smtp/{provider_id}/password",
                    {"password": mail.password},
                )
        else:
            if mail.user and not mail.password:
                raise ValueError("a new mail server with a user name needs its password")
            body = mail.body()
            if mail.user:
                body["plain"] = {"password": mail.password}
            else:
                body["none"] = {}
            _, created = await self._call("POST", "/admin/v1/email/smtp", body)
            provider_id = str(created["id"])
        if not existing or existing.get("state") != _EMAIL_ACTIVE:
            await self._call("POST", f"/admin/v1/email/{provider_id}/_activate", {})
        current = await self.mail()
        assert current is not None
        return current

    async def test_mail(self, to: str) -> bool:
        """Sends a test email through the saved mail server. False when
        this Zitadel version can't send one (it answers 501)."""
        provider = await self._mail_provider()
        if provider is None:
            raise AdminNotFound("no mail server is set up")
        status, _ = await self._call(
            "POST",
            f"/admin/v1/email/smtp/{provider['id']}/_test",
            {"receiverAddress": to},
            ok=(501,),
        )
        return status != 501

    async def disable_mail(self) -> bool:
        provider = await self._mail_provider()
        if provider is None or provider.get("state") != _EMAIL_ACTIVE:
            return False
        await self._call("POST", f"/admin/v1/email/{provider['id']}/_deactivate", {})
        return True

    # --- system admins ------------------------------------------------------------

    async def _project_id(self, name: str, configured: str | None) -> str | None:
        if configured:
            return configured
        if name in self._projects:
            return self._projects[name]
        _, body = await self._call(
            "POST",
            "/management/v1/projects/_search",
            {"queries": [{"nameQuery": {"name": name, "method": "TEXT_QUERY_METHOD_EQUALS"}}]},
            token="members",
            org_id=self._platform_org(),
        )
        found = [p for p in body.get("result") or [] if p.get("name") == name]
        project_id = str(found[0]["id"]) if found else None
        self._projects[name] = project_id
        return project_id

    async def _main_project(self) -> str:
        project_id = await self._project_id(
            self.settings.zitadel_project_name, self.settings.zitadel_project_id
        )
        if not project_id:
            raise AdminNotConfigured(
                f"the platform org has no project {self.settings.zitadel_project_name!r}; "
                "set SWARMFORGE_ZITADEL_PROJECT_ID"
            )
        return project_id

    async def _system_project(self) -> str | None:
        return await self._project_id(SYSTEM_PROJECT_NAME, self.settings.system_project_id)

    async def _grants(self, project_id: str) -> list[dict]:
        grants: list[dict] = []
        offset = 0
        while True:
            _, body = await self._call(
                "POST",
                "/management/v1/users/grants/_search",
                {
                    "query": {"offset": str(offset), "limit": 200},
                    "queries": [{"projectIdQuery": {"projectId": project_id}}],
                },
                token="members",
                org_id=self._platform_org(),
            )
            page = body.get("result") or []
            grants += [g for g in page if g.get("projectId", project_id) == project_id]
            if len(page) < 200:
                return grants
            offset += len(page)

    @staticmethod
    def _holders(grants: list[dict]) -> dict[str, dict]:
        return {
            str(g["userId"]): g
            for g in grants
            if SYSTEM_ADMIN_ROLE in (g.get("roleKeys") or [])
            and g.get("state", _GRANT_ACTIVE) == _GRANT_ACTIVE
        }

    # --- the whole instance (the system area's overview, versions, orgs) --------

    async def instance(self) -> dict[str, Any]:
        """The instance's version and the addresses it answers on."""
        _, body = await self._call("GET", "/admin/v1/instances/me")
        instance = body.get("instance") or {}
        return {
            "version": instance.get("version") or None,
            "domains": [
                {
                    "domain": str(d.get("domain")),
                    "primary": bool(d.get("primary")),
                    "generated": bool(d.get("generated")),
                }
                for d in instance.get("domains") or []
                if d.get("domain")
            ],
        }

    async def organizations(self, limit: int = 1000) -> list[dict[str, Any]]:
        """Every org of the instance: id, name, state, primary domain and
        when it was made. `state` is active, inactive or removed."""
        _, body = await self._call(
            "POST", "/admin/v1/orgs/_search", {"query": {"limit": limit, "asc": True}}
        )
        orgs = []
        for org in body.get("result") or []:
            if not org.get("id"):
                continue
            state = str(org.get("state") or "")
            orgs.append(
                {
                    "id": str(org["id"]),
                    "name": str(org.get("name") or ""),
                    "state": state.removeprefix("ORG_STATE_").lower() or "unknown",
                    "domain": org.get("primaryDomain") or None,
                    "created_at": (org.get("details") or {}).get("creationDate"),
                }
            )
        return orgs

    async def user_count(self) -> int:
        """How many users (people and service accounts) the instance has."""
        _, body = await self._call("POST", "/v2/users", {"query": {"limit": 1}})
        total = (body.get("details") or {}).get("totalResult")
        return int(total or 0)

    # --- organizations (sign-up, app/api/signup.py) --------------------------

    async def create_org(self, name: str) -> str:
        """A new Zitadel org with no members: its first admin is added by
        the member-management account. Raises UpstreamError with status
        409 when the name is taken."""
        _, body = await self._call("POST", "/v2/organizations", {"name": name})
        org_id = body.get("organizationId")
        if not org_id:
            raise UpstreamError(SERVICE, 502, "made no organization id")
        return str(org_id)

    async def grant_project_to_org(self, org_id: str, roles: tuple[str, ...]) -> None:
        """Lets `org_id`'s users hold the main project's `roles`. Never
        the system admin role: that one stays in the platform org."""
        if SYSTEM_ADMIN_ROLE in roles:
            raise ValueError("the system admin role is never granted to another org")
        project_id = await self._main_project()
        await self._call(
            "POST",
            f"/management/v1/projects/{project_id}/grants",
            {"grantedOrgId": org_id, "roleKeys": list(roles)},
            org_id=self._platform_org(),
        )

    async def delete_org(self, org_id: str) -> None:
        """Undoes a sign-up that failed halfway. Never the platform org."""
        if org_id == self._platform_org():
            raise ValueError("the platform org is never deleted")
        await self._call("DELETE", "/management/v1/orgs/me", org_id=org_id, ok=(404,))

    async def system_admins(self) -> list[SystemAdmin]:
        main = self._holders(await self._grants(await self._main_project()))
        system_project = await self._system_project()
        tools = set(self._holders(await self._grants(system_project))) if system_project else set()
        admins = [
            SystemAdmin(
                user_id=user_id,
                email=grant.get("email") or None,
                display_name=grant.get("displayName") or None,
                username=grant.get("userName") or grant.get("preferredLoginName") or None,
                state=str(grant.get("state", "")).removeprefix("USER_GRANT_STATE_").lower()
                or "active",
                tools_access=user_id in tools,
            )
            for user_id, grant in main.items()
        ]
        return sorted(admins, key=lambda a: a.email or a.username or a.user_id)

    async def _find_platform_user(self, email: str) -> str:
        _, found = await self._call(
            "POST",
            "/v2/users",
            {
                "queries": [
                    {
                        "emailQuery": {
                            "emailAddress": email,
                            "method": "TEXT_QUERY_METHOD_EQUALS_IGNORE_CASE",
                        }
                    }
                ]
            },
            token="members",
        )
        for user in found.get("result") or []:
            owner = (user.get("details") or {}).get("resourceOwner")
            if owner == self._platform_org() and user.get("userId"):
                return str(user["userId"])
        if found.get("result"):
            raise AdminConflict(
                f"{email} belongs to another organization; a system admin must be a user of "
                "the platform organization"
            )
        raise AdminNotFound(
            f"no user with the email {email} in the platform organization; invite them there first"
        )

    async def _add_role(self, project_id: str, user_id: str, grants: list[dict]) -> bool:
        mine = [g for g in grants if str(g.get("userId")) == user_id]
        if mine:
            roles = list(mine[0].get("roleKeys") or [])
            if SYSTEM_ADMIN_ROLE in roles:
                return False
            await self._call(
                "PUT",
                f"/management/v1/users/{user_id}/grants/{mine[0]['id']}",
                {"roleKeys": [*roles, SYSTEM_ADMIN_ROLE]},
                token="members",
                org_id=self._platform_org(),
            )
            return True
        await self._call(
            "POST",
            f"/management/v1/users/{user_id}/grants",
            {"projectId": project_id, "roleKeys": [SYSTEM_ADMIN_ROLE]},
            token="members",
            org_id=self._platform_org(),
        )
        return True

    async def grant_system_admin(
        self, *, user_id: str | None = None, email: str | None = None
    ) -> tuple[str, bool]:
        """Makes a user of the platform org a system admin, on both
        projects. Returns (user id, whether anything changed)."""
        if not user_id:
            if not email:
                raise ValueError("give user_id or email")
            user_id = await self._find_platform_user(email)
        main_project = await self._main_project()
        changed = await self._add_role(main_project, user_id, await self._grants(main_project))
        system_project = await self._system_project()
        if system_project:
            changed |= await self._add_role(
                system_project, user_id, await self._grants(system_project)
            )
        return user_id, changed

    async def _drop_role(self, user_id: str, grant: dict) -> None:
        roles = [r for r in grant.get("roleKeys") or [] if r != SYSTEM_ADMIN_ROLE]
        path = f"/management/v1/users/{user_id}/grants/{grant['id']}"
        if roles:
            await self._call(
                "PUT", path, {"roleKeys": roles}, token="members", org_id=self._platform_org()
            )
        else:
            await self._call(
                "DELETE", path, token="members", org_id=self._platform_org(), ok=(404,)
            )

    async def revoke_system_admin(self, user_id: str) -> SystemAdmin:
        """Takes `system_admin` away on both projects, keeping the
        user's org roles. Refuses the last system admin."""
        admins = {a.user_id: a for a in await self.system_admins()}
        if user_id not in admins:
            raise AdminNotFound(f"user {user_id!r} is not a system admin")
        if len(admins) == 1:
            raise AdminConflict("the deployment must keep at least one system admin")
        main_project = await self._main_project()
        grant = self._holders(await self._grants(main_project)).get(user_id)
        if grant:
            await self._drop_role(user_id, grant)
        system_project = await self._system_project()
        if system_project:
            tools_grant = self._holders(await self._grants(system_project)).get(user_id)
            if tools_grant:
                await self._drop_role(user_id, tools_grant)
        return admins[user_id]

    async def sync_system_admins(self) -> SyncResult:
        """Grants the system project (Grafana, Temporal UI sign-in) to
        exactly who holds `system_admin` on the main project, like
        deploy/ensure_system_access.py --sync-only."""
        result = SyncResult()
        system_project = await self._system_project()
        if not system_project:
            return result
        admins = set(self._holders(await self._grants(await self._main_project())))
        grants = await self._grants(system_project)
        holders = {str(g["userId"]): g for g in grants}
        for user_id in sorted(admins - set(holders)):
            await self._add_role(system_project, user_id, grants)
            result.added.append(user_id)
        for user_id, grant in sorted(holders.items()):
            roles = grant.get("roleKeys") or []
            if user_id not in admins and SYSTEM_ADMIN_ROLE in roles:
                await self._drop_role(user_id, grant)
                result.removed.append(user_id)
        return result
