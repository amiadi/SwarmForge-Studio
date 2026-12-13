from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import service
from app.api.auth import AuthContext, require_role
from app.api.db import get_session
from app.api.schemas import RunRead
from app.api.service import NotFoundError

router = APIRouter(prefix="/v1/runs", tags=["runs"])


@router.get("/{run_id}", response_model=RunRead)
async def get_run(
    run_id: str,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("viewer")),
) -> RunRead:
    try:
        run = await service.get_run(session, user.org_id, run_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return RunRead.model_validate(run)
