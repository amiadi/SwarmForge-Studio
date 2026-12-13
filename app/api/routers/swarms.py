from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import service
from app.api.db import get_session
from app.api.schemas import RunCreate, RunRead, SwarmDefinitionCreate, SwarmDefinitionRead
from app.api.service import NotFoundError

router = APIRouter(prefix="/v1/swarms", tags=["swarms"])


@router.post("", response_model=SwarmDefinitionRead, status_code=201)
async def create_swarm(
    data: SwarmDefinitionCreate, session: AsyncSession = Depends(get_session)
) -> SwarmDefinitionRead:
    swarm = await service.create_swarm(session, data)
    return SwarmDefinitionRead.model_validate(swarm)


@router.get("", response_model=list[SwarmDefinitionRead])
async def list_swarms(session: AsyncSession = Depends(get_session)) -> list[SwarmDefinitionRead]:
    swarms = await service.list_swarms(session)
    return [SwarmDefinitionRead.model_validate(swarm) for swarm in swarms]


@router.get("/{swarm_id}", response_model=SwarmDefinitionRead)
async def get_swarm(
    swarm_id: str, session: AsyncSession = Depends(get_session)
) -> SwarmDefinitionRead:
    try:
        swarm = await service.get_swarm(session, swarm_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return SwarmDefinitionRead.model_validate(swarm)


@router.post("/{swarm_id}/runs", response_model=RunRead, status_code=201)
async def start_run(
    swarm_id: str, data: RunCreate, session: AsyncSession = Depends(get_session)
) -> RunRead:
    try:
        swarm = await service.get_swarm(session, swarm_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    run = await service.start_run(session, swarm, data.task, data.credential)
    return RunRead.model_validate(run)


@router.get("/{swarm_id}/runs", response_model=list[RunRead])
async def list_runs(
    swarm_id: str, session: AsyncSession = Depends(get_session)
) -> list[RunRead]:
    try:
        await service.get_swarm(session, swarm_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    runs = await service.list_runs_for_swarm(session, swarm_id)
    return [RunRead.model_validate(run) for run in runs]
