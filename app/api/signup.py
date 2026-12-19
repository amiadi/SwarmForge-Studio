"""People create their own account: alone, or with a new organization.

Off unless the system admin turns it on (SWARMFORGE_SIGNUP_ENABLED, the
installer's `signup.enabled`), and only for the kinds allowed
(SWARMFORGE_SIGNUP_KINDS):

- "individual": an account of their own. It's kept in the individuals'
  org (SWARMFORGE_SIGNUP_INDIVIDUALS_ORG_ID, which the installer makes),
  with no role there, so they work in their personal space
  (app/api/auth.py `home_org`) and see no one else.
- "org": a new Zitadel organization, with the SwarmForge project granted
  to it (admin, editor and viewer, never system_admin), and the person
  as its first admin. They can hand that role over later like any admin.

Either way the account starts without a password: Zitadel emails an
invitation, and the person sets a password from the link in it. That is
also what proves they own the address. So sign-up needs Zitadel to send
mail (SWARMFORGE_MEMBER_INVITES=email); in link mode the link would go
to whoever filled in the form, and sign-up stays closed.

Someone who signs up with an address that already has an account gets
the same answer as a new one, and nothing is created or sent: the answer
never tells a stranger whether an address is registered.

They accept the terms and the privacy notice (SWARMFORGE_TERMS_URL,
SWARMFORGE_PRIVACY_URL) of the current version (SWARMFORGE_TERMS_VERSION);
the acceptance is written to the audit log of the new account's space.
Without both addresses nobody can sign up. No payment.

The Zitadel calls use the two service accounts the installer makes: the
admin API's (IAM_OWNER) creates the org and grants it the project, the
member-management one (IAM_USER_MANAGER) creates the user, its role and
the invitation. A sign-up that fails halfway is undone.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from app.admin.common import AdminNotConfigured, UpstreamError
from app.admin.zitadel import ZitadelAdmin, admin_configured
from app.api import zitadel_members
from app.api.config import Settings

logger = logging.getLogger(__name__)

INDIVIDUAL = "individual"
ORG = "org"
KINDS = (INDIVIDUAL, ORG)
# The roles a signed-up org may hand out: never system_admin.
ORG_ROLES = ("admin", "editor", "viewer")


class SignupClosed(Exception):
    """Sign-up, or this kind of it, isn't open on this server."""


class SignupConflict(Exception):
    """Something the person chose is taken (an organization's name)."""


class SignupFailed(Exception):
    """Zitadel refused or couldn't be reached; nothing was kept."""


class SignupOutdated(Exception):
    """They accepted a version of the terms that is no longer current."""


@dataclass(frozen=True)
class SignupInfo:
    kinds: tuple[str, ...]
    terms_url: str | None
    privacy_url: str | None
    terms_version: str

    @property
    def open(self) -> bool:
        return bool(self.kinds)


@dataclass(frozen=True)
class SignupResult:
    kind: str
    # Both None when the address already had an account.
    user_id: str | None
    org_id: str | None

    @property
    def created(self) -> bool:
        return self.user_id is not None


def _wanted_kinds(settings: Settings) -> list[str]:
    raw = [k.strip().lower() for k in (settings.signup_kinds or "").split(",")]
    return [k for k in KINDS if k in raw]


def closed_reason(settings: Settings) -> str | None:
    """Why sign-up is closed altogether, for the system admin (logs and
    docs), or None when it's open for at least one kind."""
    if not settings.signup_enabled:
        return "sign-up is off (SWARMFORGE_SIGNUP_ENABLED)"
    if not settings.terms_url or not settings.privacy_url:
        return "no terms or privacy notice to accept (SWARMFORGE_TERMS_URL, SWARMFORGE_PRIVACY_URL)"
    if settings.member_invites != "email":
        return "Zitadel doesn't email invitations (SWARMFORGE_MEMBER_INVITES=email)"
    if not zitadel_members.is_configured(settings):
        return "no member-management account (SWARMFORGE_ZITADEL_API_TOKEN_PATH)"
    if not _available_kinds(settings):
        return "no kind of sign-up can be offered (SWARMFORGE_SIGNUP_KINDS)"
    return None


def _available_kinds(settings: Settings) -> tuple[str, ...]:
    kinds = []
    for kind in _wanted_kinds(settings):
        if kind == INDIVIDUAL and not settings.signup_individuals_org_id:
            continue
        if kind == ORG and not (admin_configured(settings) and settings.system_admin_org_id()):
            continue
        kinds.append(kind)
    return tuple(kinds)


def info(settings: Settings) -> SignupInfo:
    """What the sign-up page offers. Closed: no kinds."""
    if not settings.signup_enabled or not settings.terms_url or not settings.privacy_url:
        kinds: tuple[str, ...] = ()
    elif settings.member_invites != "email" or not zitadel_members.is_configured(settings):
        kinds = ()
    else:
        kinds = _available_kinds(settings)
    return SignupInfo(
        kinds=kinds,
        terms_url=settings.terms_url if kinds else None,
        privacy_url=settings.privacy_url if kinds else None,
        terms_version=settings.terms_version,
    )


async def sign_up(
    settings: Settings,
    *,
    kind: str,
    email: str,
    given_name: str,
    family_name: str,
    org_name: str | None,
    terms_version: str,
    admin: ZitadelAdmin | None = None,
    members_transport: httpx.AsyncBaseTransport | None = None,
) -> SignupResult:
    """Creates the account (and org) and has Zitadel email the
    invitation. `admin` and `members_transport` are for tests."""
    offered = info(settings)
    if kind not in offered.kinds:
        raise SignupClosed(f"sign-up for {kind!r} isn't open here")
    if terms_version != offered.terms_version:
        raise SignupOutdated("the terms changed since the page was opened; read them again")
    if kind == ORG and not (org_name or "").strip():
        raise ValueError("an organization needs a name")

    def members(org_id: str) -> zitadel_members.ZitadelMembers:
        return zitadel_members.ZitadelMembers(settings, org_id, transport=members_transport)

    lookup_org = settings.signup_individuals_org_id or settings.system_admin_org_id() or ""
    try:
        if await members(lookup_org).find_user_by_email(email):
            # The same answer as for a new address, and nothing sent.
            return SignupResult(kind=kind, user_id=None, org_id=None)
    except zitadel_members.ZitadelError as exc:
        raise SignupFailed(f"Zitadel: {exc}") from exc
    except zitadel_members.MembersNotConfigured as exc:
        raise SignupClosed(str(exc)) from exc

    if kind == INDIVIDUAL:
        return await _individual(settings, members, email, given_name, family_name)
    return await _org(
        settings,
        admin or ZitadelAdmin(settings),
        members,
        email,
        given_name,
        family_name,
        (org_name or "").strip(),
    )


Members = Callable[[str], zitadel_members.ZitadelMembers]


async def _individual(
    settings: Settings, members: Members, email: str, given_name: str, family_name: str
) -> SignupResult:
    org_id = str(settings.signup_individuals_org_id)
    people = members(org_id)
    try:
        user_id = await people.create_user(email, given_name, family_name)
    except zitadel_members.ZitadelError as exc:
        raise SignupFailed(f"Zitadel: {exc}") from exc
    try:
        await people.send_invitation(user_id)
    except Exception as exc:
        await _forget_user(people, user_id)
        raise SignupFailed(f"the invitation couldn't be sent: {exc}") from exc
    return SignupResult(kind=INDIVIDUAL, user_id=user_id, org_id=None)


async def _org(
    settings: Settings,
    admin: ZitadelAdmin,
    members: Members,
    email: str,
    given_name: str,
    family_name: str,
    org_name: str,
) -> SignupResult:
    try:
        org_id = await admin.create_org(org_name)
    except UpstreamError as exc:
        if exc.status == 409:
            raise SignupConflict("an organization with this name already exists") from exc
        raise SignupFailed(str(exc)) from exc
    except AdminNotConfigured as exc:
        raise SignupClosed(str(exc)) from exc
    try:
        await admin.grant_project_to_org(org_id, ORG_ROLES)
        member, created = await members(org_id).invite(email, "admin", given_name, family_name)
        if member.invite_link:  # never in email mode; never hand it to a stranger
            raise SignupFailed("Zitadel returned an invitation link instead of emailing it")
    except Exception as exc:
        try:
            await admin.delete_org(org_id)
        except Exception:
            logger.error("sign-up: could not delete half-made org %s", org_id, exc_info=True)
        if isinstance(exc, SignupFailed):
            raise
        raise SignupFailed(f"the organization couldn't be set up: {exc}") from exc
    return SignupResult(kind=ORG, user_id=member.user_id, org_id=org_id)


async def _forget_user(people: zitadel_members.ZitadelMembers, user_id: str) -> None:
    try:
        await people.delete_user(user_id)
    except Exception:
        logger.error("sign-up: could not delete half-made user %s", user_id, exc_info=True)


# --- sign-ups nobody finished (app/api/signup_guard.py sweep) -----------------


async def user_state(
    settings: Settings, user_id: str, transport: httpx.AsyncBaseTransport | None = None
) -> str | None:
    """The account's Zitadel state ("initial" until its invitation is
    opened), or None when it's gone."""
    lookup_org = settings.signup_individuals_org_id or settings.system_admin_org_id() or ""
    people = zitadel_members.ZitadelMembers(settings, lookup_org, transport=transport)
    return await people.user_state(user_id)


async def remove_unfinished(
    settings: Settings,
    kind: str,
    user_id: str | None,
    org_id: str | None,
    *,
    admin: ZitadelAdmin | None = None,
    members_transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    """Removes a sign-up whose invitation nobody opened: the organization
    it made (with the account in it), or the individual account. Written
    to the audit log of the space it made. An organization someone else
    has since joined is kept (False)."""
    from app.security.audit import ACTOR_SYSTEM, record_event

    if kind == ORG and org_id:
        people = zitadel_members.ZitadelMembers(settings, org_id, transport=members_transport)
        everyone = await people.list_members() + await people.without_access()
        if any(m.user_id != user_id for m in everyone):
            return False
        await (admin or ZitadelAdmin(settings)).delete_org(org_id)
    elif user_id:
        org = str(settings.signup_individuals_org_id or "")
        await zitadel_members.ZitadelMembers(
            settings, org, transport=members_transport
        ).delete_user(user_id)
    else:
        return False
    await record_event(
        org_id=org_id or f"personal:{user_id}",
        action="signup.expired",
        actor_type=ACTOR_SYSTEM,
        resource_type="org" if kind == ORG else "user",
        resource_id=org_id if kind == ORG else user_id,
        details={"reason": "the invitation wasn't opened in time"},
    )
    return True
