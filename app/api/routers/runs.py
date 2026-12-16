"""Run endpoints: fetch one run, or follow it live.

`GET /v1/runs/{id}/events` is a Server-Sent Events stream. It sends:

- `event: run` with the same JSON body `GET /v1/runs/{id}` returns, once
  straight away and again every time the run's status changes;
- one event per thing an agent did, as it happens — `agent_started`,
  `model_response`, `tool_call`, `tool_result`, `agent_finished`,
  `agent_failed`, `routed` — each with `id:` set and a JSON body shaped
  like `RunEventRead` (app/durable/run_events.py lists the types and
  their `data`).

It first replays the run's events so far, so a viewer who opens a run
midway (or after it ended) sees it from the start. A client that
reconnects with a `Last-Event-ID` header, or `?after=<id>`, gets only
what came after that id. The stream closes after the run reaches
`succeeded`, `failed` or `cancelled`, with every agent event already sent before the
final `run` event. Between events it sends a `: keep-alive` comment now
and then so idle proxies don't drop the connection.

`GET /v1/runs/{id}/timeline` returns the same agent events as a plain
JSON list, for loading a finished run's history in one request.

Who sees what: the same people who can read the run (its org's members
with at least the viewer role, or the one user of a personal scope).
Events never hold a credential; their content is redacted and cut to
size, and a deployment can keep only metadata (see run_events.py).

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

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import service
from app.api.auth import AuthContext, require_role_or_personal
from app.api.config import get_settings
from app.api.db import get_session, get_session_factory
from app.api.models import RunStatus, SwarmDefinition
from app.api.ratelimit import limit_api_requests
from app.api.schemas import RunEventRead, RunRead
from app.api.service import NotFoundError, RunNotActiveError
from app.security.audit import audit_user_action

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/runs", tags=["runs"], dependencies=[Depends(limit_api_requests)])


TOTAL_COUNT_HEADER = "X-Total-Count"
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 500


@router.get("", response_model=list[RunRead])
async def list_runs(
    response: Response,
    status: RunStatus | None = Query(None),
    swarm_id: str | None = Query(None, max_length=36),
    mine: bool = Query(False, description="only runs the caller started"),
    q: str | None = Query(None, max_length=200, description="text in the run's task"),
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> list[RunRead]:
    """Every run in the caller's org (or personal space), newest first,
    with each run's swarm name. The total that match is in
    `X-Total-Count`."""
    started_by = user.user_id if mine else None
    search = q or None
    runs = await service.list_runs(
        session,
        user.org_id,
        status=status,
        swarm_id=swarm_id,
        started_by=started_by,
        search=search,
        limit=limit,
        offset=offset,
    )
    total = await service.count_runs(
        session,
        user.org_id,
        status=status,
        swarm_id=swarm_id,
        started_by=started_by,
        search=search,
    )
    response.headers[TOTAL_COUNT_HEADER] = str(total)
    swarm_ids = {run.swarm_id for run in runs}
    names: dict[str, str] = {}
    if swarm_ids:
        rows = await session.execute(
            select(SwarmDefinition.id, SwarmDefinition.name).where(
                SwarmDefinition.org_id == user.org_id, SwarmDefinition.id.in_(swarm_ids)
            )
        )
        names = {row.id: row.name for row in rows}
    return [
        RunRead.model_validate(run).model_copy(update={"swarm_name": names.get(run.swarm_id)})
        for run in runs
    ]


async def _named(session: AsyncSession, org_id: str, run: object) -> RunRead:
    """A run as the API shows it, with its swarm's name."""
    read = RunRead.model_validate(run)
    name = await session.scalar(
        select(SwarmDefinition.name).where(
            SwarmDefinition.org_id == org_id, SwarmDefinition.id == read.swarm_id
        )
    )
    return read.model_copy(update={"swarm_name": name})


@router.post("/{run_id}/cancel", response_model=RunRead)
async def cancel_run(
    run_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("editor")),
) -> RunRead:
    """Stops a run that is still going. The agent turn under way may
    finish, but no next turn starts; the run ends as `cancelled`. A run
    that already ended answers 409."""
    try:
        run = await service.cancel_run(session, user.org_id, run_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RunNotActiveError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await audit_user_action(
        request,
        user,
        "run.cancel",
        resource_type="run",
        resource_id=run.id,
        details={"swarm_id": run.swarm_id},
    )
    return await _named(session, user.org_id, run)


@router.get("/{run_id}", response_model=RunRead)
async def get_run(
    run_id: str,
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> RunRead:
    try:
        run = await service.get_run(session, user.org_id, run_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return await _named(session, user.org_id, run)


# Most agent events one poll of the stream sends; the rest come on the
# next tick, so one very busy run can't hold a huge batch in memory.
EVENTS_PER_POLL = 500
MAX_TIMELINE_PAGE = 1000


@router.get("/{run_id}/timeline", response_model=list[RunEventRead])
async def get_run_timeline(
    run_id: str,
    after: int = Query(0, ge=0),
    limit: int = Query(MAX_TIMELINE_PAGE, ge=1, le=MAX_TIMELINE_PAGE),
    session: AsyncSession = Depends(get_session),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> list[RunEventRead]:
    try:
        await service.get_run(session, user.org_id, run_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return await service.list_run_events(session, user.org_id, run_id, after=after, limit=limit)


@router.get("/{run_id}/events")
async def stream_run_events(
    run_id: str,
    request: Request,
    after: int | None = Query(None, ge=0),
    last_event_id: str | None = Header(None, alias="Last-Event-ID"),
    session: AsyncSession = Depends(get_session),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    user: AuthContext = Depends(require_role_or_personal("viewer")),
) -> StreamingResponse:
    try:
        run = await service.get_run(session, user.org_id, run_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    resume_after = after if after is not None else _parse_event_id(last_event_id)
    return StreamingResponse(
        _run_events(
            request,
            session_factory,
            user.org_id,
            await _named(session, user.org_id, run),
            resume_after,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _parse_event_id(value: str | None) -> int:
    try:
        return max(0, int(value)) if value else 0
    except ValueError:
        return 0


def _sse_event(run: RunRead) -> str:
    return f"event: run\ndata: {run.model_dump_json()}\n\n"


def _sse_agent_event(event: RunEventRead) -> str:
    return f"id: {event.id}\nevent: {event.type}\ndata: {event.model_dump_json()}\n\n"


async def _new_agent_events(
    session_factory: async_sessionmaker[AsyncSession], org_id: str, run_id: str, after: int
) -> list[RunEventRead]:
    async with session_factory() as session:
        return await service.list_run_events(
            session, org_id, run_id, after=after, limit=EVENTS_PER_POLL
        )


def _is_finished(run: RunRead) -> bool:
    return run.status not in service.ACTIVE_RUN_STATUSES


async def _run_events(
    request: Request,
    session_factory: async_sessionmaker[AsyncSession],
    org_id: str,
    initial: RunRead,
    after: int = 0,
) -> AsyncIterator[str]:
    yield _sse_event(initial)
    last_event_id = after

    async def drain() -> AsyncIterator[str]:
        """Every agent event stored so far, in order."""
        nonlocal last_event_id
        while True:
            batch = await _new_agent_events(session_factory, org_id, initial.id, last_event_id)
            for event in batch:
                last_event_id = event.id
                yield _sse_agent_event(event)
            if len(batch) < EVENTS_PER_POLL:
                return

    try:
        async for chunk in drain():
            yield chunk
    except Exception:
        logger.exception("failed reading events of run %s", initial.id)
    if _is_finished(initial):
        return

    settings = get_settings()
    last_status = initial.status
    since_last_send = 0.0
    while not await request.is_disconnected():
        await asyncio.sleep(settings.run_events_poll_seconds)
        since_last_send += settings.run_events_poll_seconds
        sent_any = False
        try:
            # Agent events first, so the run's final status always comes
            # after everything its agents did.
            async for chunk in drain():
                sent_any = True
                yield chunk
            async with session_factory() as session:
                current = RunRead.model_validate(
                    await service.get_run(session, org_id, initial.id)
                ).model_copy(update={"swarm_name": initial.swarm_name})
            if _is_finished(current):
                # The last agent's events are written before its turn
                # returns, so they're all stored by now.
                async for chunk in drain():
                    sent_any = True
                    yield chunk
        except Exception:
            # Temporal or Postgres briefly unreachable: keep the stream
            # open and try again on the next tick rather than dropping it.
            logger.exception("failed checking run %s for its event stream", initial.id)
            continue

        if sent_any:
            since_last_send = 0.0
        if current.status != last_status:
            last_status = current.status
            since_last_send = 0.0
            yield _sse_event(current)
            if _is_finished(current):
                return
        elif since_last_send >= settings.run_events_heartbeat_seconds:
            since_last_send = 0.0
            yield ": keep-alive\n\n"
