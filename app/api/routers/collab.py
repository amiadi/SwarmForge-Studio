"""The "Collaboration tools" area (web interface /app/collab): each
service the user connected (app/api/routers/integrations.py), worked with
directly — browse, read, create, comment, send, live updates, and a link
to the user's own place in the service.

Everything is scoped to the caller's own connections and runs with their
own token, refreshed when needed; nobody else's connection is ever used.
What a tool offers is limited to the permissions the user granted when
they connected (app/integrations/workspace.py `granted`). Each write is
recorded in the audit log (`collab.action`) with the tool, the action and
its target, never the text written.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.auth import AuthContext, get_current_user
from app.api.db import get_session, get_session_factory
from app.api.ratelimit import limit_api_requests
from app.api.routers.org_collab import settings_for
from app.integrations import service, workspace
from app.integrations.base import CollabTool, ConnectedAccount, OAuthExchangeError
from app.integrations.config import get_integration_settings, refresh_integration_apps
from app.integrations.confluence import for_site
from app.integrations.models import IntegrationUpdate, UserConnection
from app.integrations.registry import (
    UnknownProviderError,
    all_collab_tools,
    get_collab_tool,
    get_provider,
)
from app.integrations.schemas import IntegrationUpdateRead
from app.security.audit import audit_user_action

logger = logging.getLogger(__name__)


async def _integration_apps() -> None:
    await refresh_integration_apps()


T = TypeVar("T")

router = APIRouter(
    prefix="/v1/me/collab",
    tags=["collab"],
    dependencies=[Depends(limit_api_requests), Depends(_integration_apps)],
)


class ActionRequest(BaseModel):
    model_config = {"extra": "forbid"}

    # The item the action is on (a page, a channel), or the collection's
    # parent for a new item (a space).
    target: str | None = Field(default=None, max_length=500)
    values: dict[str, str] = Field(default_factory=dict)


def _tool_or_404(tool_id: str) -> CollabTool:
    try:
        return get_collab_tool(tool_id)
    except UnknownProviderError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def org_blocks(tool: CollabTool, org: dict[str, Any]) -> str | None:
    """Why the org's settings keep the caller from this tool, if they do."""
    if tool.id in (org.get("disabled_tools") or []):
        return f"your organization turned {tool.display_name} off"
    return None


def account_for(
    tool: CollabTool, connection: UserConnection, org: dict[str, Any]
) -> ConnectedAccount | None:
    """The connection's account as the org allows it to be used: for
    Atlassian, on one of the org's own sites (None: none of them)."""
    account = service.account_of(connection)
    if tool.provider == "confluence":
        return for_site(account, org.get("atlassian_sites") or None)
    return account


async def _use(
    session: AsyncSession, user: AuthContext, tool: CollabTool
) -> tuple[UserConnection, ConnectedAccount]:
    org = await settings_for(session, user.org_id)
    blocked = org_blocks(tool, org)
    if blocked:
        raise HTTPException(status_code=403, detail=blocked)
    connection = await _connection(session, user, tool)
    account = account_for(tool, connection, org)
    if account is None:
        sites = ", ".join(org.get("atlassian_sites") or [])
        raise HTTPException(
            status_code=403,
            detail=f"your organization uses {tool.display_name} only on {sites}; "
            "connect an Atlassian account that reaches it",
        )
    return connection, account


async def _connection(session: AsyncSession, user: AuthContext, tool: CollabTool) -> UserConnection:
    connection = (
        await session.scalars(
            select(UserConnection).where(
                UserConnection.user_id == user.user_id, UserConnection.provider == tool.provider
            )
        )
    ).first()
    if connection is None or not tool.connection.tool_available(
        tool.id, service.account_of(connection)
    ):
        raise HTTPException(status_code=404, detail=f"you haven't connected {tool.display_name}")
    if tool.connection.is_disabled():
        raise HTTPException(
            status_code=503,
            detail=f"{tool.display_name} is turned off on this server by a system admin",
        )
    return connection


async def _token(session: AsyncSession, connection: UserConnection, force: bool = False) -> str:
    try:
        return await service.fresh_access_token(session, connection, force=force)
    except (service.ConnectionExpiredError, OAuthExchangeError) as exc:
        raise HTTPException(status_code=409, detail=f"{exc}; reconnect the service") from exc


async def _as_user(
    session: AsyncSession, connection: UserConnection, call: Callable[[str], Awaitable[T]]
) -> T:
    """Runs `call` with the connection's token. A service that refuses the
    token (it was revoked or ended early) gets one try with a new one
    from the refresh token before the person is asked to reconnect; a
    refused request changed nothing, so trying again is safe."""
    try:
        return await call(await _token(session, connection))
    except workspace.WorkspaceError as exc:
        if exc.status != 409 or not service.can_refresh(connection):
            raise
    return await call(await _token(session, connection, force=True))


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, workspace.WorkspaceError):
        return HTTPException(status_code=exc.status, detail=exc.message)
    if isinstance(exc, NotImplementedError):
        return HTTPException(status_code=404, detail=str(exc))
    raise exc


def _tool_read(
    tool: CollabTool, connection: UserConnection | None, org: dict[str, Any], org_id: str | None
) -> dict[str, Any]:
    provider = tool.connection
    if provider.needs_org_settings:
        provider = provider.configured_for(org_id, org)
    connected = connection is not None and provider.tool_available(
        tool.id, service.account_of(connection)
    )
    scopes = (connection.scopes or []) if connected and connection else []
    described = workspace.describe(tool.spec, scopes)
    return {
        "id": tool.id,
        "name": tool.display_name,
        "provider": tool.provider,
        "vendor": tool.vendor,
        "configured": provider.is_available(),
        "token_connect": provider.supports_token and not provider.is_disabled(),
        "org_blocked": org_blocks(tool, org),
        "site_blocked": bool(
            connected and connection and account_for(tool, connection, org) is None
        ),
        "connected": connected,
        # Connected to the service, but this tool isn't on the connection.
        "unavailable_reason": (
            provider.unavailable_reason(tool.id, service.account_of(connection))
            if connection is not None and not connected
            else None
        ),
        "connection_id": connection.id if connected and connection else None,
        "account_name": connection.account_name if connected and connection else None,
        "live": "push" if provider.supports_events else "poll" if provider.supports_sync else None,
        "last_synced_at": (
            connection.last_synced_at.isoformat()
            if connected and connection and connection.last_synced_at
            else None
        ),
        **described,
    }


@router.get("")
async def list_tools(
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    """Every collaboration tool this server offers, and for the ones the
    caller connected, what they can do in it."""
    mine = {c.provider: c for c in await service.list_connections(session, user.user_id)}
    org = await settings_for(session, user.org_id)
    return {
        "tools": [_tool_read(t, mine.get(t.provider), org, user.org_id) for t in all_collab_tools()]
    }


@router.get("/{tool_id}/items")
async def list_items(
    tool_id: str,
    collection: str = Query(..., max_length=100),
    parent: str | None = Query(None, max_length=500),
    q: str | None = Query(None, max_length=500),
    cursor: str | None = Query(None, max_length=2000),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    tool = _tool_or_404(tool_id)
    spec = workspace.find_collection(tool.spec, collection)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"{tool.display_name} has no {collection!r}")
    connection, account = await _use(session, user, tool)
    if not workspace.granted(spec.needs, connection.scopes or []):
        raise HTTPException(
            status_code=403,
            detail=f"your {tool.display_name} connection wasn't given permission for this; "
            "reconnect it to grant it",
        )
    query = (q or "").strip() or None
    try:
        listing = await _as_user(
            session,
            connection,
            lambda token: tool.adapter.list_items(
                token, account, collection, parent, query, cursor
            ),
        )
    except Exception as exc:  # noqa: BLE001 - mapped to an HTTP answer
        raise _fail(exc) from exc
    return {"items": [asdict(i) for i in listing.items], "next_cursor": listing.next_cursor}


@router.get("/{tool_id}/item")
async def get_item(
    tool_id: str,
    kind: str = Query(..., max_length=100),
    id: str = Query(..., max_length=500),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    tool = _tool_or_404(tool_id)
    connection, account = await _use(session, user, tool)
    try:
        detail = await _as_user(
            session, connection, lambda token: tool.adapter.get_item(token, account, kind, id)
        )
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    data = asdict(detail)
    data["facts"] = [{"key": k, "value": v} for k, v in detail.facts]
    return data


@router.post("/{tool_id}/actions/{action_id}")
async def run_action(
    tool_id: str,
    action_id: str,
    data: ActionRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    tool = _tool_or_404(tool_id)
    action = workspace.find_action(tool.spec, action_id)
    if action is None:
        raise HTTPException(status_code=404, detail=f"{tool.display_name} has no {action_id!r}")
    connection, account = await _use(session, user, tool)
    if not workspace.granted(action.needs, connection.scopes or []):
        raise HTTPException(
            status_code=403,
            detail=f"your {tool.display_name} connection wasn't given permission for this; "
            "reconnect it to grant it",
        )
    details = {"tool": tool.id, "action": action.id, "target": data.target}
    try:
        result = await _as_user(
            session,
            connection,
            lambda token: tool.adapter.run_action(
                token, account, action.id, data.target, dict(data.values)
            ),
        )
    except Exception as exc:  # noqa: BLE001
        failure = _fail(exc)
        await audit_user_action(
            request,
            user,
            "collab.action",
            outcome="failure",
            resource_type="collab",
            resource_id=tool.id,
            details={**details, "status": failure.status_code},
        )
        raise failure from exc
    await audit_user_action(
        request,
        user,
        "collab.action",
        resource_type="collab",
        resource_id=tool.id,
        details={**details, "item": result.item_id},
    )
    return asdict(result)


def _update_read(row: IntegrationUpdate) -> dict[str, Any]:
    data = IntegrationUpdateRead.model_validate(row).model_dump(mode="json")
    data["open"] = None
    try:
        target = get_provider(row.provider).update_target(row.event_type, row.payload or {})
    except UnknownProviderError:
        target = None
    if target:
        data["open"] = {"tool": target[0], "kind": target[1], "id": target[2]}
    return data


@router.get("/updates")
async def recent_updates(
    tool: str | None = Query(None, max_length=100),
    limit: int = Query(30, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> list[dict[str, Any]]:
    """The newest updates in the caller's inbox, each with where it leads
    in this area; `tool` keeps one tool's."""
    provider = _tool_or_404(tool).provider if tool else None
    rows = await service.list_updates(session, user.user_id, provider, limit, 0)
    out = [_update_read(r) for r in rows]
    if tool:
        out = [u for u in out if not u["open"] or u["open"]["tool"] == tool]
    return out


@router.get("/{tool_id}/home")
async def home(
    tool_id: str,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(get_current_user),
) -> dict[str, str | None]:
    """Where "Open my personal area" goes: the user's own place in the
    service (a personal space, their Slack, their OneDrive)."""
    tool = _tool_or_404(tool_id)
    connection, account = await _use(session, user, tool)
    try:
        url = await _as_user(
            session, connection, lambda token: tool.adapter.home_url(token, account)
        )
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    if not url or not url.startswith("https://"):
        raise HTTPException(status_code=404, detail=f"{tool.display_name} gave no address")
    return {"url": url}


# --- live updates ---------------------------------------------------------------


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


async def _pull_all(session_factory: async_sessionmaker[AsyncSession], user_id: str) -> None:
    """Asks every service of the user's that can't push for its recent
    activity; one that fails doesn't stop the others."""
    async with session_factory() as session:
        connections = await service.list_connections(session, user_id)
        for connection in connections:
            try:
                provider = get_provider(connection.provider)
            except UnknownProviderError:
                continue
            if not provider.supports_sync or provider.is_disabled():
                continue
            try:
                await service.sync_connection(session, user_id, connection.id)
            except Exception:  # noqa: BLE001 - the stream goes on
                logger.info("couldn't pull %s updates for a collab stream", connection.provider)
                await session.rollback()


async def _new_updates(
    session_factory: async_sessionmaker[AsyncSession], user_id: str, since: datetime
) -> list[IntegrationUpdate]:
    async with session_factory() as session:
        rows = await session.scalars(
            select(IntegrationUpdate)
            .where(IntegrationUpdate.user_id == user_id, IntegrationUpdate.received_at >= since)
            .order_by(IntegrationUpdate.received_at, IntegrationUpdate.id)
            .limit(200)
        )
        return list(rows.all())


async def update_stream(
    request: Request,
    session_factory: async_sessionmaker[AsyncSession],
    user_id: str,
) -> AsyncIterator[str]:
    """Each update that reaches the user's inbox from now on, as it
    arrives: pushed ones (Slack) within a few seconds, pulled ones
    (Confluence) within `collab_sync_seconds`, since the stream itself
    does the pulling while it's open."""
    settings = get_integration_settings()
    since = datetime.now(timezone.utc)
    sent: set[str] = set()
    yield _sse("ready", {"at": since.isoformat()})
    next_pull = 0.0
    last_send = time.monotonic()
    while not await request.is_disconnected():
        now = time.monotonic()
        if now >= next_pull:
            next_pull = now + settings.collab_sync_seconds
            await _pull_all(session_factory, user_id)
        try:
            rows = await _new_updates(session_factory, user_id, since)
        except Exception:  # noqa: BLE001
            logger.exception("failed reading a collab stream's updates")
            rows = []
        for row in rows:
            if row.id in sent:
                continue
            sent.add(row.id)
            last_send = time.monotonic()
            yield _sse("update", _update_read(row))
        if time.monotonic() - last_send >= settings.collab_stream_heartbeat_seconds:
            last_send = time.monotonic()
            yield ": keep-alive\n\n"
        await asyncio.sleep(settings.collab_stream_poll_seconds)


@router.get("/stream")
async def stream(
    request: Request,
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    user: AuthContext = Depends(get_current_user),
) -> StreamingResponse:
    return StreamingResponse(
        update_stream(request, session_factory, user.user_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
