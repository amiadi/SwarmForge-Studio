"""A run's live events: what each agent did, written as it happens.

The workflow alone only knows when an agent's whole turn is done — the
model calls and tool calls inside a turn all happen in one activity
(app/durable/activities.py). So the activity records them itself, one row
per event in `run_events` (app/api/models.py, migration 0007), and
`GET /v1/runs/{id}/events` streams those rows to whoever is watching the
run (app/api/routers/runs.py).

Event types (`type`) and what their `data` holds:

- `agent_started`: `model`, `tools` (names)
- `model_response`: `round`, `model`, `content`, `tool_calls` (`id`,
  `name`, `arguments`), `usage` (`input` and `output` tokens, `cost_usd`,
  each null when unknown) — one per model call; the last one of a turn
  has no tool calls and its content is the agent's answer. Its usage is
  also written as a `run_usage` row (app/api/models.py), with no content
- `tool_call`: `round`, `call_id`, `tool`, `arguments`
- `tool_result`: `round`, `call_id`, `tool`, `outcome` (ok, error,
  timeout, unknown_tool), `result`, `duration_ms`
- `agent_finished`: `output`, `duration_ms`
- `agent_failed`: `error`, `retryable` — a retryable failure is followed
  by the same agent starting again with `attempt` one higher
- `routed`: `next_agent` — a router's choice of who goes next (null
  means the default next agent)
- `turn_resumed`: `round`, `pending_tool_calls` — a retried turn
  carrying on after its last write to another service instead of starting
  over (app/durable/turn_journal.py), so that write isn't sent again

Every event also carries the agent's name, its step number in the run
and the activity attempt, so a retried turn's events can be told apart
from the first try's.

What's kept: never a credential — the activity never hands one to the
recorder — and every string goes through the same redaction the audit
log uses (app/security/redaction.py) and is cut to
`SWARMFORGE_RUN_EVENT_MAX_CHARS`. With `SWARMFORGE_RUN_EVENTS_DETAIL=
metadata` the content (model text, tool arguments and results) isn't
kept at all, only names, outcomes, sizes and timings. The payload is
encrypted at rest with the secrets key ring, since a tool result can
quote whatever the tool read. The system prompt and the task are never
part of an event.

Recording is best-effort: a failure to write an event is logged and
never fails the agent's turn or the run.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.security.redaction import redact_mapping

logger = logging.getLogger(__name__)

EventSink = Callable[[str, dict[str, Any]], None]

DETAIL_FULL = "full"
DETAIL_METADATA = "metadata"

# Fields that carry content (model text, tool input and output). Dropped,
# leaving only their size, when the detail level is "metadata".
_CONTENT_FIELDS = ("content", "arguments", "result", "output", "error")


def _detail_settings() -> tuple[str, int]:
    from app.api.config import get_settings

    settings = get_settings()
    detail = (settings.run_events_detail or DETAIL_FULL).strip().lower()
    if detail not in (DETAIL_FULL, DETAIL_METADATA):
        detail = DETAIL_FULL
    return detail, max(100, settings.run_event_max_chars)


def _size(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value)
    return len(json.dumps(value, default=str))


def sanitize(data: dict[str, Any], detail: str, max_chars: int) -> dict[str, Any]:
    """What of an event's `data` is kept: redacted and cut to size, or,
    with detail "metadata", the content fields replaced by their sizes."""
    data = dict(data)
    if detail == DETAIL_METADATA:
        for name in _CONTENT_FIELDS:
            if name in data:
                data[f"{name}_chars"] = _size(data.pop(name))
        calls = data.get("tool_calls")
        if isinstance(calls, list):
            data["tool_calls"] = [
                {"id": c.get("id"), "name": c.get("name")} for c in calls if isinstance(c, dict)
            ]
    return redact_mapping(data, max_string=max_chars)


def encode_payload(data: dict[str, Any]) -> str:
    from app.api.secrets import encrypt_secret

    return encrypt_secret(json.dumps(data, default=str, ensure_ascii=False))


def decode_payload(encrypted: str | None) -> dict[str, Any]:
    """The event's `data`, or a marker when it can't be read (a key that
    was removed from the ring since it was written)."""
    if not encrypted:
        return {}
    from app.api.secrets import decrypt_secret

    try:
        value = json.loads(decrypt_secret(encrypted))
    except Exception:
        return {"unreadable": True}
    return value if isinstance(value, dict) else {"value": value}


@dataclass
class _Pending:
    type: str
    data: dict[str, Any]
    created_at: datetime


class RunEventRecorder:
    """Collects one agent turn's events and writes them in order.

    `emit` may be called from any thread (the turn runs in a worker
    thread so the event loop stays free); it only queues the event. A
    single writer task on the activity's event loop saves them one at a
    time, so their ids come out in the order they happened. `close()`
    waits for everything queued to be written.

    With no `run_id` (a workflow started before run events existed, or
    the in-process LangGraph path) it records nothing.
    """

    def __init__(
        self,
        run_id: str | None,
        org_id: str | None,
        agent: str | None,
        step: int | None,
        attempt: int = 1,
    ) -> None:
        self.run_id = run_id
        self.org_id = org_id
        self.agent = agent
        self.step = step
        self.attempt = attempt
        self.enabled = bool(run_id and org_id)
        self._detail, self._max_chars = _detail_settings() if self.enabled else (DETAIL_FULL, 0)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[_Pending | None] | None = None
        self._writer: asyncio.Task[None] | None = None
        self._failed_writes = 0

    async def __aenter__(self) -> RunEventRecorder:
        if self.enabled:
            self._loop = asyncio.get_running_loop()
            self._queue = asyncio.Queue()
            self._writer = asyncio.create_task(self._write_all())
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    def emit(self, type: str, data: dict[str, Any] | None = None) -> None:
        """Queues one event. Never raises."""
        if not self.enabled or self._loop is None or self._queue is None:
            return
        try:
            pending = _Pending(
                type=type,
                data=sanitize(data or {}, self._detail, self._max_chars),
                created_at=datetime.now(timezone.utc),
            )
            self._loop.call_soon_threadsafe(self._queue.put_nowait, pending)
        except Exception:  # a closed loop, an unserializable value: never fail the turn
            logger.warning("could not queue run event %s for run %s", type, self.run_id)

    async def close(self) -> None:
        if self._writer is None or self._queue is None:
            return
        # Let anything queued from another thread land first.
        await asyncio.sleep(0)
        self._queue.put_nowait(None)
        try:
            await self._writer
        finally:
            self._writer = None

    async def _write_all(self) -> None:
        assert self._queue is not None
        while True:
            pending = await self._queue.get()
            if pending is None:
                return
            try:
                await self._write(pending)
            except Exception:
                self._failed_writes += 1
                logger.exception(
                    "failed writing run event %s for run %s", pending.type, self.run_id
                )

    async def _write(self, pending: _Pending) -> None:
        from app.api.db import get_session_factory
        from app.api.models import RunEvent

        event = RunEvent(
            run_id=self.run_id,
            org_id=self.org_id,
            type=pending.type,
            agent=self.agent,
            step=self.step,
            attempt=self.attempt,
            encrypted_payload=encode_payload(pending.data),
            created_at=pending.created_at,
        )
        async with get_session_factory()() as session:
            session.add(event)
            usage = self._usage_row(pending)
            if usage is not None:
                session.add(usage)
            await session.commit()

    def _usage_row(self, pending: _Pending) -> Any:
        """A model call's `run_usage` row, from its event."""
        if pending.type != "model_response":
            return None
        usage = pending.data.get("usage")
        if not isinstance(usage, dict):
            return None
        from app.api.models import RunUsage

        model = pending.data.get("model")
        return RunUsage(
            run_id=self.run_id,
            org_id=self.org_id,
            agent=self.agent,
            step=self.step,
            attempt=self.attempt,
            model=model[:200] if isinstance(model, str) else None,
            input_tokens=_count(usage.get("input")),
            output_tokens=_count(usage.get("output")),
            cost_usd=_money(usage.get("cost_usd")),
            created_at=pending.created_at,
        )


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _money(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return float(value)
