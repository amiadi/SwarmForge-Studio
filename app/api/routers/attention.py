"""`/v1/attention`: the home page's "needs you" list (app/api/attention.py).

- `GET /v1/attention`: what needs the caller in their current space.
- `POST /v1/attention/dismissals` `{key}`: clears one item for them.
- `DELETE /v1/attention/dismissals`: brings back what they cleared here.

Each person sees and clears only their own list.
"""

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import attention
from app.api.auth import AuthContext, require_role_or_personal
from app.api.db import get_session
from app.api.ratelimit import limit_api_requests
from app.api.schemas import AttentionDismiss, AttentionItemRead, AttentionRead

router = APIRouter(
    prefix="/v1/attention", tags=["attention"], dependencies=[Depends(limit_api_requests)]
)


@router.get("", response_model=AttentionRead)
async def needs_you(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> AttentionRead:
    found = await attention.items(session, user)
    return AttentionRead(
        items=[AttentionItemRead.model_validate(item, from_attributes=True) for item in found],
        dismissed=len(await attention.dismissed_keys(session, user)),
    )


@router.post("/dismissals", status_code=204)
async def dismiss(
    data: AttentionDismiss,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> Response:
    await attention.dismiss(session, user, data.key)
    return Response(status_code=204)


@router.delete("/dismissals", status_code=204)
async def restore(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> Response:
    await attention.restore(session, user)
    return Response(status_code=204)
