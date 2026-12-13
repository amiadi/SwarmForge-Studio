"""Phase 5 security endpoints: the org's tool policy and the audit log.

- `GET /v1/security/tool-policy` (viewer+): the org's current tool
  policy, so whoever builds swarms can see what's allowed.
- `PUT /v1/security/tool-policy` (admin): replace it.
- `DELETE /v1/security/tool-policy` (admin): back to unrestricted.
- `GET /v1/audit/events` (admin): the org's audit log, newest first,
  filterable, paged with `limit`/`offset` and `X-Total-Count`.
- `GET /v1/audit/verify` (admin): checks the org's audit hash chain and
  returns its head, to record outside this system.
- `GET /v1/me/audit/events` (any signed-in user): the events you caused,
  in any org.

Reads of the audit log are themselves audited (`audit.read`,
`audit.verify`), as access to logs usually has to be.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import AuthContext, get_current_user, require_role
from app.api.db import get_session
from app.api.ratelimit import limit_api_requests
from app.api.schemas import AuditChainRead, AuditEventRead, ToolPolicyIn, ToolPolicyRead
from app.security import audit, tool_policy_store
from app.security.models import OrgToolPolicy
from app.security.tool_policy import ToolPolicy

router = APIRouter(tags=["security"], dependencies=[Depends(limit_api_requests)])

TOTAL_COUNT_HEADER = "X-Total-Count"


def _policy_read(org_id: str, row: OrgToolPolicy | None) -> ToolPolicyRead:
    policy = ToolPolicy.from_dict(row.policy if row else None)
    return ToolPolicyRead(
        org_id=org_id,
        updated_at=row.updated_at if row else None,
        updated_by=row.updated_by if row else None,
        **policy.to_dict(),
    )


@router.get("/v1/security/tool-policy", response_model=ToolPolicyRead)
async def get_tool_policy(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("viewer")),
) -> ToolPolicyRead:
    return _policy_read(user.org_id, await session.get(OrgToolPolicy, user.org_id))


@router.put("/v1/security/tool-policy", response_model=ToolPolicyRead)
async def put_tool_policy(
    data: ToolPolicyIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("admin")),
) -> ToolPolicyRead:
    before = await tool_policy_store.get_policy(session, user.org_id)
    policy = ToolPolicy.from_dict(data.model_dump())
    row = await tool_policy_store.set_policy(session, user.org_id, policy, user.user_id)
    await audit.audit_user_action(
        request,
        user,
        "tool_policy.update",
        resource_type="tool_policy",
        resource_id=user.org_id,
        details={"before": before.to_dict() if before else None, "after": policy.to_dict()},
    )
    return _policy_read(user.org_id, row)


@router.delete("/v1/security/tool-policy", status_code=204)
async def delete_tool_policy(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("admin")),
) -> None:
    before = await tool_policy_store.get_policy(session, user.org_id)
    if await tool_policy_store.delete_policy(session, user.org_id):
        await audit.audit_user_action(
            request,
            user,
            "tool_policy.delete",
            resource_type="tool_policy",
            resource_id=user.org_id,
            details={"before": before.to_dict() if before else None},
        )


def _filters(
    action: str | None = Query(None, description='exact, or a prefix ending in "*"'),
    actor_id: str | None = None,
    outcome: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> audit.AuditFilters:
    return audit.AuditFilters(
        action=action,
        actor_id=actor_id,
        outcome=outcome,
        resource_type=resource_type,
        resource_id=resource_id,
        since=since,
        until=until,
    )


@router.get("/v1/audit/events", response_model=list[AuditEventRead])
async def list_audit_events(
    request: Request,
    response: Response,
    filters: audit.AuditFilters = Depends(_filters),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("admin")),
) -> list[AuditEventRead]:
    events, total = await audit.list_events(session, user.org_id, filters, limit, offset)
    response.headers[TOTAL_COUNT_HEADER] = str(total)
    await audit.audit_user_action(
        request,
        user,
        "audit.read",
        resource_type="audit_log",
        details={
            "filters": {k: str(v) for k, v in vars(filters).items() if v is not None},
            "limit": limit,
            "offset": offset,
        },
    )
    return [AuditEventRead.model_validate(event) for event in events]


@router.get("/v1/audit/verify", response_model=AuditChainRead)
async def verify_audit_chain(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("admin")),
) -> AuditChainRead:
    result = await audit.verify_chain(session, user.org_id)
    await audit.audit_user_action(
        request,
        user,
        "audit.verify",
        outcome=audit.OUTCOME_SUCCESS if result.ok else audit.OUTCOME_FAILURE,
        resource_type="audit_log",
        details={"ok": result.ok, "head_seq": result.head_seq, "reason": result.reason},
    )
    return AuditChainRead(**vars(result))


@router.get("/v1/me/audit/events", response_model=list[AuditEventRead])
async def list_my_audit_events(
    response: Response,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> list[AuditEventRead]:
    events, total = await audit.list_events(
        session, None, audit.AuditFilters(actor_id=user.user_id), limit, offset
    )
    response.headers[TOTAL_COUNT_HEADER] = str(total)
    return [AuditEventRead.model_validate(event) for event in events]
