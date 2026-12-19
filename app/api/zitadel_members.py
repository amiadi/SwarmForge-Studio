"""Org member management backed by Zitadel: list, invite, change role,
remove — what powers `/v1/members` (app/api/routers/members.py).

Zitadel stays the source of truth for who exists and which role they
hold. A "member" of an org here is a user of that Zitadel org who has a
*user grant* (Zitadel's name for an authorization) on SwarmForge's
Zitadel project, with one of the roles `admin`, `editor` or `viewer` —
the same roles the API reads from every token
(`urn:zitadel:iam:org:project:roles`, app/api/auth.py). So a change
here shows up in that member's *next* token; a token they already hold
keeps its old roles until it expires or they sign in again.

**Which credential.** This API calls Zitadel's own management APIs as a
service identity, never with a human admin's password:

- `SWARMFORGE_ZITADEL_API_TOKEN_PATH`: a file holding a Personal Access
  Token of a Zitadel service account (machine user) that has the
  instance role `IAM_USER_MANAGER` (users and their grants in every
  org; no settings, no billing, no other admins). Read on every call,
  so rotating it is replacing the file.
- Otherwise, the System API user this deployment may already have for
  adding domains (`SWARMFORGE_ZITADEL_SYSTEM_*`, app/api/zitadel_system.
  py), if its memberships in `ZITADEL_SYSTEMAPIUSERS` include an
  instance role that covers users and grants (scripts/zitadel_system_
  key.sh adds `IAM_USER_MANAGER`).

With neither, `/v1/members` answers 501 and members are managed in
Zitadel's own console, as before.

**Which org.** Every call acts on the caller's own org only
(`x-zitadel-orgid` = the org id from their token). A user found in
another org is never touched: inviting an email that belongs to a user
of a different org is refused.

**Which project.** `SWARMFORGE_ZITADEL_PROJECT_ID` if set, else the
project named `SWARMFORGE_ZITADEL_PROJECT_NAME` ("SwarmForge Studio
API", what deploy/seed_admin_org.py creates). It's either owned by the
caller's org, or granted to it by the owning org (a *project grant*),
in which case each user grant carries that project grant's id.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from app.api.config import Settings

ROLES = ("admin", "editor", "viewer")
# Not an org role: never granted or taken away here (deploy/
# ensure_system_access.py does that), only kept on a member's grant.
SYSTEM_ADMIN_ROLE = "system_admin"
_ROLE_RANK = {"viewer": 0, "editor": 1, "admin": 2}
_TIMEOUT = 15.0


class MembersNotConfigured(RuntimeError):
    """No credential for Zitadel's management API is configured."""


class MemberProtected(Exception):
    """The member is a system administrator of the deployment, and the
    caller isn't one."""


class MemberNotFound(LookupError):
    pass


class MemberConflict(RuntimeError):
    """The change can't be made as asked (an email taken by a user of
    another org, removing the org's last admin, ...)."""


class ZitadelError(RuntimeError):
    """Zitadel answered with an error. `status` is its HTTP status;
    the message is Zitadel's own short message, never the request."""

    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


@dataclass
class Member:
    user_id: str
    grant_id: str
    role: str
    roles: list[str]
    email: str | None
    username: str | None
    display_name: str | None
    state: str
    # Set only when an invitation was just created in link mode.
    invite_link: str | None = None
    # Also holds `system_admin` on the same grant (app/api/auth.py). Kept
    # through a role change; only a system admin can change or remove
    # such a member.
    system_admin: bool = False

    @classmethod
    def from_grant(cls, grant: dict[str, Any]) -> Member:
        keys = grant.get("roleKeys", []) or []
        roles = [r for r in keys if r in ROLES]
        role = max(roles, key=lambda r: _ROLE_RANK[r]) if roles else "none"
        state = str(grant.get("state", "")).removeprefix("USER_GRANT_STATE_").lower()
        return cls(
            user_id=str(grant.get("userId", "")),
            grant_id=str(grant.get("id", "")),
            role=role,
            roles=sorted(roles, key=lambda r: -_ROLE_RANK[r]),
            email=grant.get("email") or None,
            username=grant.get("userName") or grant.get("preferredLoginName") or None,
            display_name=grant.get("displayName") or None,
            state=state or "active",
            system_admin=SYSTEM_ADMIN_ROLE in keys,
        )


def is_configured(settings: Settings) -> bool:
    return bool(settings.zitadel_api_token_path) or bool(
        settings.zitadel_system_user_id
        and settings.zitadel_system_key_path
        and settings.zitadel_system_api_url
    )


def _api_base(settings: Settings) -> str:
    if settings.zitadel_api_url:
        return settings.zitadel_api_url.rstrip("/")
    if settings.zitadel_system_api_url:
        return settings.zitadel_system_api_url.rstrip("/")
    if settings.zitadel_jwks_url:
        parts = urlsplit(settings.zitadel_jwks_url)
        return f"{parts.scheme}://{parts.netloc}"
    return settings.zitadel_issuer.rstrip("/")


def _host_header(settings: Settings, base: str) -> str | None:
    """Zitadel picks the instance by Host; when we reach it at an
    internal address, send the public issuer's host instead."""
    issuer_host = urlsplit(settings.zitadel_issuer).netloc
    return issuer_host if urlsplit(base).netloc != issuer_host else None


def _bearer(settings: Settings) -> str:
    if settings.zitadel_api_token_path:
        try:
            with open(settings.zitadel_api_token_path, encoding="utf-8") as f:
                token = f.read().strip()
        except OSError as exc:
            raise MembersNotConfigured(f"Zitadel API token file unreadable: {exc}") from exc
        if not token:
            raise MembersNotConfigured("Zitadel API token file is empty")
        return token
    if (
        settings.zitadel_system_user_id
        and settings.zitadel_system_key_path
        and settings.zitadel_system_api_url
    ):
        try:
            with open(settings.zitadel_system_key_path, encoding="utf-8") as f:
                private_key = f.read()
        except OSError as exc:
            raise MembersNotConfigured(f"system key file unreadable: {exc}") from exc
        now = int(time.time())
        claims = {
            "iss": settings.zitadel_system_user_id,
            "sub": settings.zitadel_system_user_id,
            "aud": settings.zitadel_issuer,
            "iat": now,
            "exp": now + 300,
        }
        return jwt.encode(claims, private_key, algorithm="RS256")
    raise MembersNotConfigured(
        "no Zitadel API credential is configured (SWARMFORGE_ZITADEL_API_TOKEN_PATH, "
        "or a system user with SWARMFORGE_ZITADEL_SYSTEM_*); manage members in "
        "Zitadel's console instead"
    )


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"Zitadel returned {response.status_code}"
    message = body.get("message") if isinstance(body, dict) else None
    return str(message or f"Zitadel returned {response.status_code}")[:300]


class ZitadelMembers:
    """One caller org's members. `transport` is for tests."""

    def __init__(
        self,
        settings: Settings,
        org_id: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.org_id = org_id
        self._base = _api_base(settings)
        self._transport = transport
        self._project: tuple[str, str | None] | None = None

    async def _call(
        self, method: str, path: str, body: dict | None = None, *, in_org: bool = True
    ) -> dict:
        headers = {
            "Authorization": f"Bearer {_bearer(self.settings)}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        host = _host_header(self.settings, self._base)
        if host:
            headers["Host"] = host
        if in_org:
            headers["x-zitadel-orgid"] = self.org_id
        async with httpx.AsyncClient(timeout=_TIMEOUT, transport=self._transport) as client:
            response = await client.request(
                method, f"{self._base}{path}", headers=headers, json=body
            )
        if response.status_code >= 400:
            raise ZitadelError(response.status_code, _error_message(response))
        if not response.content:
            return {}
        data = response.json()
        return data if isinstance(data, dict) else {}

    # --- the project -------------------------------------------------------

    async def project(self) -> tuple[str, str | None]:
        """(project id, project grant id or None if this org owns it)."""
        if self._project is not None:
            return self._project
        wanted_id = self.settings.zitadel_project_id
        name = self.settings.zitadel_project_name

        owned = await self._call(
            "POST",
            "/management/v1/projects/_search",
            {
                "queries": [{"nameQuery": {"name": name, "method": "TEXT_QUERY_METHOD_EQUALS"}}]
                if not wanted_id
                else []
            },
        )
        for project in owned.get("result", []):
            if (wanted_id and project.get("id") == wanted_id) or (
                not wanted_id and project.get("name") == name
            ):
                self._project = (str(project["id"]), None)
                return self._project

        granted = await self._call("POST", "/management/v1/granted_projects/_search", {})
        for grant in granted.get("result", []):
            if (wanted_id and grant.get("projectId") == wanted_id) or (
                not wanted_id and grant.get("projectName") == name
            ):
                self._project = (str(grant["projectId"]), str(grant.get("grantId") or ""))
                return self._project
        raise MemberConflict(
            f"this org has no access to the Zitadel project {wanted_id or name!r}; "
            "set SWARMFORGE_ZITADEL_PROJECT_ID or grant the project to this org"
        )

    # --- reading ---------------------------------------------------------------

    async def _grants(self) -> list[dict]:
        project_id, _ = await self.project()
        grants: list[dict] = []
        offset = 0
        while True:
            page = await self._call(
                "POST",
                "/management/v1/users/grants/_search",
                {
                    "query": {"offset": str(offset), "limit": 500},
                    "queries": [{"projectIdQuery": {"projectId": project_id}}],
                },
            )
            result = page.get("result", [])
            grants.extend(g for g in result if g.get("projectId", project_id) == project_id)
            if len(result) < 500:
                return grants
            offset += len(result)

    async def list_members(self) -> list[Member]:
        members = [Member.from_grant(g) for g in await self._grants()]
        return sorted(members, key=lambda m: (-_ROLE_RANK.get(m.role, -1), m.email or ""))

    async def without_access(self) -> list[Member]:
        """People of this org (human users it owns) with no role in the
        project: for example someone whose first sign-in through the
        org's own directory just created their user. Role "none"."""
        granted = {m.user_id for m in await self.list_members()}
        found: list[Member] = []
        offset = 0
        while True:
            page = await self._call(
                "POST",
                "/management/v1/users/_search",
                {
                    "query": {"offset": str(offset), "limit": 500},
                    "queries": [{"typeQuery": {"type": "TYPE_HUMAN"}}],
                },
            )
            result = page.get("result", [])
            for user in result:
                user_id = str(user.get("id", ""))
                if not user_id or user_id in granted:
                    continue
                if (user.get("details") or {}).get("resourceOwner", self.org_id) != self.org_id:
                    continue
                human = user.get("human") or {}
                state = str(user.get("state", "")).removeprefix("USER_STATE_").lower()
                found.append(
                    Member(
                        user_id=user_id,
                        grant_id="",
                        role="none",
                        roles=[],
                        email=(human.get("email") or {}).get("email") or None,
                        username=user.get("userName") or user.get("preferredLoginName") or None,
                        display_name=(human.get("profile") or {}).get("displayName") or None,
                        state=state or "active",
                    )
                )
            if len(result) < 500:
                return sorted(found, key=lambda m: m.email or m.username or "")
            offset += len(result)

    async def give_access(self, user_id: str, role: str) -> Member:
        """Gives a person from `without_access()` a role. The id is
        matched against that list, so only a user of this org without a
        role can be given one here."""
        if role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        person = next((m for m in await self.without_access() if m.user_id == user_id), None)
        if person is None:
            raise MemberNotFound(f"no person without a role with user id {user_id!r} in this org")
        project_id, project_grant_id = await self.project()
        body: dict[str, Any] = {"projectId": project_id, "roleKeys": [role]}
        if project_grant_id:
            body["projectGrantId"] = project_grant_id
        added = await self._call("POST", f"/management/v1/users/{person.user_id}/grants", body)
        person.grant_id = str(added.get("userGrantId", ""))
        person.role = role
        person.roles = [role]
        return person

    async def get(self, user_id: str) -> Member:
        for member in await self.list_members():
            if member.user_id == user_id:
                return member
        raise MemberNotFound(f"no member with user id {user_id!r} in this org")

    async def user_state(self, user_id: str) -> str | None:
        """The user's state in Zitadel, lower case without the prefix
        ("active", "inactive", "locked", "deleted", "initial"), or None
        when Zitadel has no such user. Looked up across orgs."""
        try:
            data = await self._call("GET", f"/v2/users/{user_id}", in_org=False)
        except ZitadelError as exc:
            if exc.status == 404:
                return None
            raise
        state = str((data.get("user") or {}).get("state", "")).removeprefix("USER_STATE_")
        return state.lower() or "active"

    async def _find_user_by_email(self, email: str) -> tuple[str, str] | None:
        """(user id, its org id) for a user with this email, anywhere."""
        found = await self._call(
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
            in_org=False,
        )
        for user in found.get("result", []):
            user_id = user.get("userId")
            org = (user.get("details") or {}).get("resourceOwner")
            if user_id:
                return str(user_id), str(org or "")
        return None

    # --- changes -----------------------------------------------------------------

    async def invite(
        self,
        email: str,
        role: str,
        given_name: str | None = None,
        family_name: str | None = None,
    ) -> tuple[Member, bool]:
        """Adds `email` to this org with `role`. Creates the Zitadel user
        (no password; they set one from the invitation) unless this org
        already has a user with that email. Returns the member and
        whether a new user was created."""
        if role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        existing = await self._find_user_by_email(email)
        created = False
        if existing is not None:
            user_id, user_org = existing
            if user_org and user_org != self.org_id:
                raise MemberConflict(
                    "a user with this email belongs to another organization; "
                    "they can't be added to this one"
                )
            for member in await self.list_members():
                if member.user_id == user_id:
                    raise MemberConflict(
                        f"{email} is already a member (role {member.role}); change their role"
                    )
        else:
            user_id = await self.create_user(email, given_name, family_name)
            created = True

        project_id, project_grant_id = await self.project()
        grant_body: dict[str, Any] = {"projectId": project_id, "roleKeys": [role]}
        if project_grant_id:
            grant_body["projectGrantId"] = project_grant_id
        added = await self._call("POST", f"/management/v1/users/{user_id}/grants", grant_body)

        invite_link = await self.send_invitation(user_id) if created else None
        member = Member(
            user_id=user_id,
            grant_id=str(added.get("userGrantId", "")),
            role=role,
            roles=[role],
            email=email,
            username=email if created else None,
            display_name=None,
            state="active",
            invite_link=invite_link,
        )
        return member, created

    async def create_user(
        self, email: str, given_name: str | None = None, family_name: str | None = None
    ) -> str:
        """A new user of this org, with no password and no role: they set
        a password from the invitation (`send_invitation`). Returns its id."""
        local = email.split("@", 1)[0]
        new_user = await self._call(
            "POST",
            "/v2/users/human",
            {
                "organization": {"orgId": self.org_id},
                "username": email,
                "profile": {
                    "givenName": (given_name or local)[:200],
                    "familyName": (family_name or "-")[:200],
                },
                # The invitation verifies the address; don't send a
                # second, separate verification mail.
                "email": {"email": email, "returnCode": {}},
            },
            in_org=False,
        )
        return str(new_user["userId"])

    async def find_user_by_email(self, email: str) -> str | None:
        """The id of a user with this email in any org, or None."""
        found = await self._find_user_by_email(email)
        return found[0] if found else None

    async def delete_user(self, user_id: str) -> None:
        await self._call("DELETE", f"/v2/users/{user_id}", in_org=False)

    def _public_invite_page(self) -> str | None:
        """Zitadel's own invite page at the address people's browsers
        reach it on, when that differs from the one the API talks to
        (SWARMFORGE_ZITADEL_PUBLIC_URL; the dev stack sets it to its LAN
        address or domain)."""
        public = self.settings.zitadel_public_url
        return f"{public.rstrip('/')}/ui/login/user/invite" if public else None

    async def send_invitation(self, user_id: str) -> str | None:
        """Has Zitadel email an invitation (`email` mode), or returns a
        link the admin can pass on themselves (`link` mode)."""
        public_page = None if self.settings.zitadel_invite_url else self._public_invite_page()
        if self.settings.member_invites == "link":
            result = await self._call(
                "POST", f"/v2/users/{user_id}/invite_code", {"returnCode": {}}, in_org=False
            )
            code = result.get("inviteCode")
            if not code:
                return None
            if public_page:
                query = urlencode({"userID": user_id, "code": code, "orgID": self.org_id})
                return f"{public_page}?{query}"
            template = self.settings.zitadel_invite_url or (
                f"{self.settings.zitadel_issuer.rstrip('/')}/ui/v2/login/verify"
            )
            query = urlencode(
                {"userId": user_id, "code": code, "orgId": self.org_id, "invite": "true"}
            )
            return f"{template}{'&' if '?' in template else '?'}{query}"
        send_code: dict[str, str] = {"applicationName": "SwarmForge Studio"}
        if self.settings.zitadel_invite_url:
            # The emailed link opens the same page a link-mode link does.
            template = self.settings.zitadel_invite_url
            send_code["urlTemplate"] = (
                f"{template}{'&' if '?' in template else '?'}"
                "userId={{.UserID}}&code={{.Code}}&orgId={{.OrgID}}&invite=true"
            )
        elif public_page:
            # Zitadel's own invite page, on the public address. Without
            # this, Zitadel links to the address the API called it on.
            send_code["urlTemplate"] = (
                f"{public_page}?userID={{{{.UserID}}}}&code={{{{.Code}}}}&orgID={{{{.OrgID}}}}"
            )
        await self._call(
            "POST", f"/v2/users/{user_id}/invite_code", {"sendCode": send_code}, in_org=False
        )
        return None

    async def set_role(
        self, user_id: str, role: str, *, by_system_admin: bool = False
    ) -> tuple[Member, str]:
        """Returns the member after the change and their previous role.
        A system admin member keeps `system_admin`, and only a system
        admin (`by_system_admin`) may change their role."""
        if role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        members = await self.list_members()
        member = next((m for m in members if m.user_id == user_id), None)
        if member is None:
            raise MemberNotFound(f"no member with user id {user_id!r} in this org")
        previous = member.role
        self._protect_system_admin(member, by_system_admin)
        if previous == "admin" and role != "admin":
            self._keep_an_admin(members, user_id)
        if previous != role:
            keys = [role] + ([SYSTEM_ADMIN_ROLE] if member.system_admin else [])
            await self._call(
                "PUT",
                f"/management/v1/users/{member.user_id}/grants/{member.grant_id}",
                {"roleKeys": keys},
            )
        member.role = role
        member.roles = [role]
        return member, previous

    async def remove(
        self, user_id: str, delete_user: bool = False, *, by_system_admin: bool = False
    ) -> Member:
        """Takes away the member's access (their grant on the project).
        With `delete_user`, also deletes their Zitadel user — only ever a
        user of this org. A system admin member can only be removed by a
        system admin (`by_system_admin`)."""
        members = await self.list_members()
        member = next((m for m in members if m.user_id == user_id), None)
        if member is None:
            raise MemberNotFound(f"no member with user id {user_id!r} in this org")
        self._protect_system_admin(member, by_system_admin)
        if member.role == "admin":
            self._keep_an_admin(members, user_id)
        await self._call(
            "DELETE", f"/management/v1/users/{member.user_id}/grants/{member.grant_id}"
        )
        if delete_user:
            found = await self._call("GET", f"/v2/users/{member.user_id}", in_org=False)
            owner = ((found.get("user") or {}).get("details") or {}).get("resourceOwner")
            if owner == self.org_id:
                await self._call("DELETE", f"/v2/users/{member.user_id}", in_org=False)
        return member

    @staticmethod
    def _protect_system_admin(member: Member, by_system_admin: bool) -> None:
        if member.system_admin and not by_system_admin:
            raise MemberProtected(
                "this member is a system administrator of the deployment; only a "
                "system administrator can change or remove them"
            )

    @staticmethod
    def _keep_an_admin(members: list[Member], leaving_user_id: str) -> None:
        admins = [m for m in members if m.role == "admin" and m.state != "inactive"]
        if all(m.user_id == leaving_user_id for m in admins):
            raise MemberConflict("the organization must keep at least one admin")
