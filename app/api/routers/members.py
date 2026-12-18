"""Org members: `/v1/members`. List, invite, change role, remove —
done in Zitadel through its API (app/api/zitadel_members.py), so
Zitadel's console and this API always agree.

Everything here needs the `admin` role in the caller's own org, and
acts on that org only. A user who belongs to no org has a personal
space with no other members, so these calls answer 409 for them.

A role change or removal reaches the member with their *next* token;
a token they hold keeps its roles until it expires.

Handing over: `POST /v1/members/{user_id}/handover` makes that member
an admin and then gives the caller the role they chose (editor or
viewer), so an org always has an admin while the role moves.

Every change is written to the audit log: `member.invite`,
`member.role_change`, `member.remove`, `member.invitation_resend`,
`member.handover`, including refusals.

Personal API keys (app/api/api_keys.py): a request made with a key can
list members (if its role is admin) but can't change anything here
(403). Lowering a member's role revokes their keys in this org above the
new role; removing a member revokes all of their keys in this org; each
is audited as `api_key.revoke` with the reason.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import api_keys
from app.api import teams as team_store
from app.api.auth import (
    AuthContext,
    get_current_user,
    is_personal,
    reject_api_key,
    require_role,
)
from app.api.config import get_settings
from app.api.db import get_session
from app.api.ratelimit import limit_api_requests
from app.api.schemas import (
    MemberHandedOver,
    MemberHandover,
    MemberInvitationSent,
    MemberInvite,
    MemberInvited,
    MemberRead,
    MemberRoleUpdate,
)
from app.api.zitadel_members import (
    Member,
    MemberConflict,
    MemberNotFound,
    MemberProtected,
    MembersNotConfigured,
    ZitadelError,
    ZitadelMembers,
    is_configured,
)
from app.security.audit import OUTCOME_DENIED, OUTCOME_FAILURE, audit_user_action

router = APIRouter(
    prefix="/v1/members",
    tags=["members"],
    dependencies=[Depends(limit_api_requests)],
)

_NOT_CONFIGURED = (
    "member management isn't set up on this server: it needs a Zitadel service "
    "account token (SWARMFORGE_ZITADEL_API_TOKEN_PATH, role IAM_USER_MANAGER). "
    "Until then, manage members in Zitadel's console"
)


async def _org_admin(
    request: Request, user: AuthContext = Depends(get_current_user)
) -> AuthContext:
    if is_personal(user):
        raise HTTPException(
            status_code=409,
            detail="you belong to no organization, so there are no members to manage",
        )
    return await require_role("admin")(request, user)


async def _org_admin_signed_in(
    request: Request, user: AuthContext = Depends(_org_admin)
) -> AuthContext:
    """For every change here: an org admin who signed in, not an API key."""
    await reject_api_key(request, user, "change members or roles")
    return user


async def _revoke_keys(
    request: Request,
    user: AuthContext,
    session: AsyncSession,
    member_id: str,
    new_role: str | None,
    reason: str,
) -> None:
    """Revokes `member_id`'s keys in this org above `new_role` (None: all
    of them), after their role changed or they were removed."""
    for row in await api_keys.revoke_above(session, user.org_id, member_id, new_role):
        await audit_user_action(
            request,
            user,
            "api_key.revoke",
            resource_type="api_key",
            resource_id=row.id,
            details={
                "name": row.name,
                "prefix": row.prefix,
                "owner": row.user_id,
                "role": row.role,
                "reason": reason,
            },
        )


def members_client(org_id: str) -> ZitadelMembers:
    """Overridden in tests."""
    settings = get_settings()
    if not is_configured(settings):
        raise MembersNotConfigured(_NOT_CONFIGURED)
    return ZitadelMembers(settings, org_id)


def _client(user: AuthContext) -> ZitadelMembers:
    try:
        return members_client(user.org_id)
    except MembersNotConfigured as exc:
        raise HTTPException(status_code=501, detail=_NOT_CONFIGURED) from exc


def _read(member: Member, user: AuthContext) -> MemberRead:
    return MemberRead(
        user_id=member.user_id,
        grant_id=member.grant_id,
        role=member.role,
        roles=member.roles,
        email=member.email,
        username=member.username,
        display_name=member.display_name,
        state=member.state,
        is_you=member.user_id == user.user_id,
        system_admin=member.system_admin,
    )


async def _fail(
    request: Request,
    user: AuthContext,
    action: str,
    exc: Exception,
    resource_id: str | None,
    details: dict,
) -> HTTPException:
    """Maps an error to its HTTP answer and records it in the audit log."""
    if isinstance(exc, MemberNotFound):
        status, outcome = 404, OUTCOME_DENIED
    elif isinstance(exc, MemberProtected):
        status, outcome = 403, OUTCOME_DENIED
    elif isinstance(exc, MemberConflict):
        status, outcome = 409, OUTCOME_DENIED
    elif isinstance(exc, MembersNotConfigured):
        status, outcome = 501, OUTCOME_FAILURE
    elif isinstance(exc, ZitadelError):
        # Zitadel refusing us (403) means the service account lacks a
        # role; anything else is Zitadel's problem, not the caller's.
        status = 409 if exc.status in (400, 409, 412) else 502
        outcome = OUTCOME_FAILURE
    else:
        status, outcome = 502, OUTCOME_FAILURE
    await audit_user_action(
        request,
        user,
        action,
        outcome=outcome,
        resource_type="member",
        resource_id=resource_id,
        details={**details, "reason": str(exc)[:300]},
    )
    detail = str(exc) if status != 502 else f"Zitadel: {exc}"
    if isinstance(exc, MembersNotConfigured):
        detail = _NOT_CONFIGURED
    return HTTPException(status_code=status, detail=detail)


@router.get("", response_model=list[MemberRead])
async def list_members(user: AuthContext = Depends(_org_admin)) -> list[MemberRead]:
    client = _client(user)
    try:
        members = await client.list_members()
    except (MemberConflict, ZitadelError, MembersNotConfigured) as exc:
        status = 501 if isinstance(exc, MembersNotConfigured) else 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return [_read(m, user) for m in members]


@router.get("/without-access", response_model=list[MemberRead])
async def list_without_access(user: AuthContext = Depends(_org_admin)) -> list[MemberRead]:
    """People of this org with no role yet, such as someone whose first
    sign-in through the org's own directory created their user."""
    client = _client(user)
    try:
        people = await client.without_access()
    except (MemberConflict, ZitadelError, MembersNotConfigured) as exc:
        status = 501 if isinstance(exc, MembersNotConfigured) else 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return [_read(m, user) for m in people]


@router.post("/without-access/{user_id}", response_model=MemberRead, status_code=201)
async def give_access(
    user_id: str,
    data: MemberRoleUpdate,
    request: Request,
    user: AuthContext = Depends(_org_admin_signed_in),
) -> MemberRead:
    client = _client(user)
    try:
        member = await client.give_access(user_id, data.role)
    except (MemberNotFound, MemberConflict, ZitadelError, MembersNotConfigured) as exc:
        raise await _fail(
            request, user, "member.give_access", exc, user_id, {"role": data.role}
        ) from exc
    await audit_user_action(
        request,
        user,
        "member.give_access",
        resource_type="member",
        resource_id=user_id,
        details={"email": member.email, "role": data.role},
    )
    return _read(member, user)


@router.post("/invitations", response_model=MemberInvited, status_code=201)
async def invite_member(
    data: MemberInvite,
    request: Request,
    user: AuthContext = Depends(_org_admin_signed_in),
) -> MemberInvited:
    client = _client(user)
    details = {"email": data.email, "role": data.role}
    try:
        member, created = await client.invite(
            data.email, data.role, data.given_name, data.family_name
        )
    except (MemberConflict, ZitadelError, MembersNotConfigured) as exc:
        raise await _fail(request, user, "member.invite", exc, None, details) from exc
    await audit_user_action(
        request,
        user,
        "member.invite",
        resource_type="member",
        resource_id=member.user_id,
        details={
            **details,
            "new_user": created,
            "invitation": ("link" if member.invite_link else "email") if created else "none",
        },
    )
    return MemberInvited(
        **_read(member, user).model_dump(), created=created, invite_link=member.invite_link
    )


@router.patch("/{user_id}", response_model=MemberRead)
async def change_member_role(
    user_id: str,
    data: MemberRoleUpdate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_org_admin_signed_in),
) -> MemberRead:
    client = _client(user)
    try:
        member, previous = await client.set_role(
            user_id, data.role, by_system_admin=user.system_admin
        )
    except (
        MemberNotFound,
        MemberProtected,
        MemberConflict,
        ZitadelError,
        MembersNotConfigured,
    ) as exc:
        raise await _fail(
            request, user, "member.role_change", exc, user_id, {"role": data.role}
        ) from exc
    await audit_user_action(
        request,
        user,
        "member.role_change",
        resource_type="member",
        resource_id=user_id,
        details={"email": member.email, "from": previous, "to": data.role},
    )
    await _revoke_keys(
        request, user, session, user_id, data.role, f"role changed from {previous} to {data.role}"
    )
    return _read(member, user)


@router.delete("/{user_id}", status_code=204)
async def remove_member(
    user_id: str,
    request: Request,
    delete_user: bool = Query(
        False,
        description="Also delete the person's Zitadel user (only a user of this org). "
        "Without it, only their access to SwarmForge is removed.",
    ),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_org_admin_signed_in),
) -> None:
    client = _client(user)
    try:
        member = await client.remove(
            user_id, delete_user=delete_user, by_system_admin=user.system_admin
        )
    except (
        MemberNotFound,
        MemberProtected,
        MemberConflict,
        ZitadelError,
        MembersNotConfigured,
    ) as exc:
        raise await _fail(
            request, user, "member.remove", exc, user_id, {"delete_user": delete_user}
        ) from exc
    await audit_user_action(
        request,
        user,
        "member.remove",
        resource_type="member",
        resource_id=user_id,
        details={"email": member.email, "role": member.role, "delete_user": delete_user},
    )
    await _revoke_keys(request, user, session, user_id, None, "member removed")
    # Nothing left in their name: teams, grants, sponsorships.
    forgotten = await team_store.forget_person(session, user.org_id, user_id)
    if forgotten:
        await audit_user_action(
            request,
            user,
            "team.member.forget",
            resource_type="member",
            resource_id=user_id,
            details={
                "teams": forgotten.teams,
                "grants": forgotten.grants,
                "sponsor_cleared": forgotten.sponsored,
            },
        )


@router.post("/{user_id}/invitation", response_model=MemberInvitationSent)
async def resend_invitation(
    user_id: str,
    request: Request,
    user: AuthContext = Depends(_org_admin_signed_in),
) -> MemberInvitationSent:
    client = _client(user)
    try:
        member = await client.get(user_id)
        link = await client.send_invitation(member.user_id)
    except (MemberNotFound, MemberConflict, ZitadelError, MembersNotConfigured) as exc:
        raise await _fail(request, user, "member.invitation_resend", exc, user_id, {}) from exc
    await audit_user_action(
        request,
        user,
        "member.invitation_resend",
        resource_type="member",
        resource_id=user_id,
        details={"invitation": "link" if link else "email"},
    )
    return MemberInvitationSent(user_id=user_id, invite_link=link)


@router.post("/{user_id}/handover", response_model=MemberHandedOver)
async def hand_over_admin(
    user_id: str,
    data: MemberHandover,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(_org_admin_signed_in),
) -> MemberHandedOver:
    """The new admin first, then the caller steps down: if the second
    step fails, the org has two admins rather than none."""
    client = _client(user)
    details = {"your_role": data.your_role}
    if user_id == user.user_id:
        exc = MemberConflict("choose another member to hand the admin role to")
        raise await _fail(request, user, "member.handover", exc, user_id, details)
    try:
        target = await client.get(user_id)
        # The caller has to be a member here to step down: checked
        # before anything changes.
        await client.get(user.user_id)
        if target.state == "inactive":
            raise MemberConflict("this member is deactivated; activate them first")
        new_admin, previous = await client.set_role(
            user_id, "admin", by_system_admin=user.system_admin
        )
        you, _ = await client.set_role(
            user.user_id, data.your_role, by_system_admin=user.system_admin
        )
    except (
        MemberNotFound,
        MemberProtected,
        MemberConflict,
        ZitadelError,
        MembersNotConfigured,
    ) as exc:
        raise await _fail(request, user, "member.handover", exc, user_id, details) from exc
    await audit_user_action(
        request,
        user,
        "member.handover",
        resource_type="member",
        resource_id=user_id,
        details={
            "email": new_admin.email,
            "their_previous_role": previous,
            "your_role": data.your_role,
        },
    )
    await _revoke_keys(
        request,
        user,
        session,
        user.user_id,
        data.your_role,
        f"handed the admin role over, now {data.your_role}",
    )
    return MemberHandedOver(new_admin=_read(new_admin, user), you=_read(you, user))
