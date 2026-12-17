"""Personal API keys: `/v1/api-keys` (app/api/api_keys.py).

- `GET` lists the caller's own keys in the current scope, never with
  the key itself. An org admin can add `?all=true` for every key in the
  org, with each owner's user id.
- `POST` makes a key and returns it whole, this once (`key`). Its role
  is at most the caller's own role here; at most 20 active keys per
  user; it expires after `expires_in_days` (default 90, at most 365).
- `DELETE /{id}` revokes a key: the caller's own, or, for an org admin,
  any key in the org.

A request made with an API key can list its owner's keys but can't
make, revoke, or list others' keys (403).

Audit: `api_key.create`, `api_key.revoke` (also written when a member's
role change or removal revokes keys: app/api/routers/members.py).
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import api_keys
from app.api.auth import AuthContext, get_current_user, is_personal, reject_api_key
from app.api.db import get_session
from app.api.ratelimit import limit_api_requests
from app.api.schemas import ApiKeyCreate, ApiKeyCreated, ApiKeyRead
from app.security.audit import audit_user_action

router = APIRouter(
    prefix="/v1/api-keys",
    tags=["api-keys"],
    dependencies=[Depends(limit_api_requests)],
)


def _is_org_admin(user: AuthContext) -> bool:
    return not is_personal(user) and user.has_role_at_least("admin")


@router.get("", response_model=list[ApiKeyRead])
async def list_api_keys(
    request: Request,
    all_keys: bool = Query(
        False, alias="all", description="Every key in the org (org admins only)."
    ),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> list[ApiKeyRead]:
    if all_keys:
        await reject_api_key(request, user, "list other people's API keys")
        if not _is_org_admin(user):
            raise HTTPException(
                status_code=403, detail="only an admin of the org can see every key in it"
            )
        rows = await api_keys.list_keys(session, user.org_id)
    else:
        rows = await api_keys.list_keys(session, user.org_id, user.user_id)
    return [api_keys.to_read(row) for row in rows]


@router.post("", response_model=ApiKeyCreated, status_code=201)
async def create_api_key(
    data: ApiKeyCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> ApiKeyCreated:
    await reject_api_key(request, user, "make API keys")
    try:
        row, key = await api_keys.create(session, user, data.name, data.role, data.expires_in_days)
    except api_keys.RoleTooHighError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except api_keys.TooManyKeysError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await audit_user_action(
        request,
        user,
        "api_key.create",
        resource_type="api_key",
        resource_id=row.id,
        details={
            "name": row.name,
            "role": row.role,
            "prefix": row.prefix,
            "expires_at": api_keys.to_read(row).expires_at.isoformat(),
        },
    )
    return ApiKeyCreated(**api_keys.to_read(row).model_dump(), key=key)


@router.delete("/{key_id}", status_code=204)
async def revoke_api_key(
    key_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> None:
    await reject_api_key(request, user, "revoke API keys")
    try:
        row = await api_keys.get_in_scope(session, user.org_id, key_id)
    except api_keys.ApiKeyNotFoundError as exc:
        raise HTTPException(status_code=404, detail="no such API key here") from exc
    if row.user_id != user.user_id and not _is_org_admin(user):
        # Someone else's key: as far as they're concerned it isn't there.
        raise HTTPException(status_code=404, detail="no such API key here")
    already = row.revoked_at is not None
    await api_keys.revoke(session, row)
    if already:
        return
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
            "reason": "by owner" if row.user_id == user.user_id else "by org admin",
        },
    )
