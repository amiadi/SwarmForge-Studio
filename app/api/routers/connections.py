from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import service
from app.api.auth import AuthContext, require_role
from app.api.db import get_session
from app.api.ratelimit import limit_api_requests
from app.api.schemas import ConnectionCreate, ConnectionCreatedRead, ConnectionRead
from app.api.service import NotFoundError
from app.security.audit import audit_user_action

router = APIRouter(
    prefix="/v1/connections", tags=["connections"], dependencies=[Depends(limit_api_requests)]
)


@router.post("", response_model=ConnectionCreatedRead, status_code=201)
async def create_connection(
    data: ConnectionCreate,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("editor")),
) -> ConnectionCreatedRead:
    connection, webhook_token = await service.create_connection(session, user.org_id, data)
    await audit_user_action(
        request,
        user,
        "connection.create",
        resource_type="connection",
        resource_id=connection.id,
        details={"kind": connection.kind.value, "name": connection.name},
    )
    return ConnectionCreatedRead(
        **ConnectionRead.model_validate(connection).model_dump(), webhook_token=webhook_token
    )


@router.get("", response_model=list[ConnectionRead])
async def list_connections(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("viewer")),
) -> list[ConnectionRead]:
    connections = await service.list_connections(session, user.org_id)
    return [ConnectionRead.model_validate(connection) for connection in connections]


@router.get("/{connection_id}", response_model=ConnectionRead)
async def get_connection(
    connection_id: str,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("viewer")),
) -> ConnectionRead:
    try:
        connection = await service.get_connection(session, user.org_id, connection_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ConnectionRead.model_validate(connection)


@router.delete("/{connection_id}", status_code=204)
async def delete_connection(
    connection_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role("admin")),
) -> None:
    try:
        await service.delete_connection(session, user.org_id, connection_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await audit_user_action(
        request, user, "connection.delete", resource_type="connection", resource_id=connection_id
    )
