"""Run endpoints: fetch one run, or follow it live.

`GET /v1/runs/{id}/events` is a Server-Sent Events stream: it sends the
run once straight away, then again every time its status changes, and
closes after the run reaches `succeeded` or `failed`. Each event is
`event: run` with the same JSON body `GET /v1/runs/{id}` returns. Between
events it sends a `: keep-alive` comment now and then so idle proxies
don't drop the connection.

There's no separate background syncer: an open stream does the same lazy
Temporal sync `GET /v1/runs/{id}` does (see app/api/service.py), every
`SWARMFORGE_RUN_EVENTS_POLL_SECONDS`, using its own short-lived DB
session per check (the request's own session is closed before a
streaming response starts sending).

Browsers' built-in `EventSource` can't send an `Authorization` header,
so a browser client should read this stream with `fetch()` (or an
SSE library that supports headers) and the same bearer token as every
other `/v1/*` call.
"""

import asyncio
import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import service
from app.api.auth import AuthContext, require_role
from app.api.config import get_settings
from app.api.db import get_session, get_session_factory
from app.api.ratelimit import limit_api_requests
from app.api.schemas import RunRead
from app.api.service import NotFoundError

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/v1/runs", tags=["runs"], dependencies=[Depends(limit_api_requests)]
)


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


@router.get("/{run_id}/events")
async def stream_run_events(
    run_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    user: AuthContext = Depends(require_role("viewer")),
) -> StreamingResponse:
    try:
        run = await service.get_run(session, user.org_id, run_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return StreamingResponse(
        _run_events(request, session_factory, user.org_id, RunRead.model_validate(run)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse_event(run: RunRead) -> str:
    return f"event: run\ndata: {run.model_dump_json()}\n\n"


def _is_finished(run: RunRead) -> bool:
    return run.status in (service.RunStatus.succeeded, service.RunStatus.failed)


async def _run_events(
    request: Request,
    session_factory: async_sessionmaker[AsyncSession],
    org_id: str,
    initial: RunRead,
) -> AsyncIterator[str]:
    yield _sse_event(initial)
    if _is_finished(initial):
        return

    settings = get_settings()
    last_status = initial.status
    since_last_send = 0.0
    while not await request.is_disconnected():
        await asyncio.sleep(settings.run_events_poll_seconds)
        since_last_send += settings.run_events_poll_seconds
        try:
            async with session_factory() as session:
                current = RunRead.model_validate(
                    await service.get_run(session, org_id, initial.id)
                )
        except Exception:
            # Temporal or Postgres briefly unreachable: keep the stream
            # open and try again on the next tick rather than dropping it.
            logger.exception("failed checking run %s for its event stream", initial.id)
            continue

        if current.status != last_status:
            last_status = current.status
            since_last_send = 0.0
            yield _sse_event(current)
            if _is_finished(current):
                return
        elif since_last_send >= settings.run_events_heartbeat_seconds:
            since_last_send = 0.0
            yield ": keep-alive\n\n"
