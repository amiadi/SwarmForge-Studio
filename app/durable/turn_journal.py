"""Keeps an agent's turn from sending the same thing twice on a retry.

A whole agent turn, every model call and tool call in it, runs as one
Temporal activity (app/durable/activities.py). When the turn fails after
it already sent a mail or posted a message, for instance because the
next model call got a 429, Temporal retries the activity, and before this
journal the retry started the turn over: the same mail went out again.

Now the activity keeps a journal of the turn in `turn_checkpoints`
(app/api/models.py, migration 0014):

- Right before a write tool runs (a tool that declares the
  `external_write` permission, `ToolSpec.permissions`), the turn as it
  stands is saved with that tool's name in `in_doubt`.
- Right after it returns, the turn is saved again, now with the tool's
  result and nothing in doubt.
- A retry of the same turn (same run, same step) reads the row. If
  nothing is in doubt it carries on from there: the model calls and the
  writes before that point aren't repeated. If a write is in doubt, it
  started and was never confirmed (the worker stopped, or the database
  went away, in between), so the turn stops with `WriteOutcomeUnknown`
  instead of calling it again. A person checks whether it went out.
- The row is deleted when the turn finishes. It goes with its run too.

A save that fails before a write stops the turn before the write runs, so
a write never happens without a record. A save that fails after one
leaves it in doubt, which errs on the side of not sending twice.

What's saved: the messages after the system prompt and the task (those
come from the activity's own input again on a retry), encrypted with the
key ring like run events. Never a credential.

Without a run id (a workflow started before run ids reached the
activity, or the in-process LangGraph path) there's no journal and a
retry starts over, as before.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any

from app.agents.turn import SavedTurn
from app.providers import LLMMessage, ToolCall

logger = logging.getLogger(__name__)

# How long the turn's thread waits for a save before giving up (and so
# not running the write).
SAVE_TIMEOUT_SECONDS = 30.0


class JournalClosed(RuntimeError):
    """The activity this turn belonged to has ended (it timed out or was
    cancelled), but its thread is still going. A newer attempt may have
    taken the turn over, so this one must not write anything more."""


def message_to_dict(message: LLMMessage) -> dict[str, Any]:
    data: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_call_id is not None:
        data["tool_call_id"] = message.tool_call_id
    if message.name is not None:
        data["name"] = message.name
    if message.tool_calls:
        data["tool_calls"] = [
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in message.tool_calls
        ]
    return data


def message_from_dict(data: dict[str, Any]) -> LLMMessage:
    return LLMMessage(
        role=str(data["role"]),
        content=data.get("content") or "",
        tool_call_id=data.get("tool_call_id"),
        name=data.get("name"),
        tool_calls=tuple(
            ToolCall(id=str(c["id"]), name=str(c["name"]), arguments=dict(c.get("arguments") or {}))
            for c in data.get("tool_calls") or ()
        ),
    )


def encode_messages(messages: list[LLMMessage]) -> str:
    from app.api.secrets import encrypt_secret

    return encrypt_secret(
        json.dumps([message_to_dict(m) for m in messages], default=str, ensure_ascii=False)
    )


def decode_messages(encrypted: str) -> tuple[LLMMessage, ...]:
    from app.api.secrets import decrypt_secret

    return tuple(message_from_dict(m) for m in json.loads(decrypt_secret(encrypted)))


class DatabaseTurnJournal:
    """The database journal of one turn (`run_id`, `step`).

    Open it with `load()` on the activity's event loop. `before_write` and
    `after_write` are called from the turn's worker thread: each one runs
    its save on that loop and waits for it, so the write tool runs only
    once its record is in the database.
    """

    # The system prompt and the task: rebuilt from the activity's input.
    _LEADING_MESSAGES = 2

    def __init__(
        self,
        run_id: str,
        org_id: str,
        step: int,
        agent: str | None,
        attempt: int,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self.run_id = run_id
        self.org_id = org_id
        self.step = step
        self.agent = agent
        self.attempt = attempt
        self._loop = loop
        self._closed = False
        # The write this attempt started and hasn't confirmed yet.
        self.writing: str | None = None
        self.saved: SavedTurn | None = None

    @classmethod
    async def load(
        cls,
        run_id: str | None,
        org_id: str | None,
        step: int | None,
        agent: str | None,
        attempt: int,
    ) -> DatabaseTurnJournal | None:
        """The journal of this turn, with what an earlier attempt saved,
        or None when the turn has no run id to keep one under."""
        if not run_id or not org_id or step is None:
            return None
        from app.api.db import get_session_factory
        from app.api.models import TurnCheckpoint

        journal = cls(run_id, org_id, step, agent, attempt, asyncio.get_running_loop())
        async with get_session_factory()() as session:
            row = await session.get(TurnCheckpoint, (run_id, step))
        if row is not None and row.org_id == org_id:
            journal.saved = SavedTurn(
                round=row.round,
                messages=decode_messages(row.encrypted_state),
                in_doubt=row.in_doubt,
            )
        return journal

    def before_write(self, round: int, messages: list[LLMMessage], call: ToolCall) -> None:
        self.writing = call.name
        self._save(round, messages, in_doubt=call.name)
        if self._closed:  # the activity ended while this was being saved
            raise JournalClosed(
                f"the activity for step {self.step} of run {self.run_id} already ended"
            )

    def after_write(self, round: int, messages: list[LLMMessage]) -> None:
        self._save(round, messages, in_doubt=None)
        self.writing = None

    def close(self) -> None:
        """Called when the activity ends, however it ends: from here on
        this attempt's thread may not save or write anything."""
        self._closed = True

    async def finish(self) -> None:
        """The turn is done: its journal isn't needed any more."""
        from sqlalchemy import delete

        from app.api.db import get_session_factory
        from app.api.models import TurnCheckpoint

        async with get_session_factory()() as session:
            await session.execute(
                delete(TurnCheckpoint).where(
                    TurnCheckpoint.run_id == self.run_id, TurnCheckpoint.step == self.step
                )
            )
            await session.commit()

    def _save(self, round: int, messages: list[LLMMessage], in_doubt: str | None) -> None:
        if self._closed:
            raise JournalClosed(
                f"the activity for step {self.step} of run {self.run_id} already ended"
            )
        state = encode_messages(list(messages[self._LEADING_MESSAGES :]))
        future = asyncio.run_coroutine_threadsafe(self._upsert(round, in_doubt, state), self._loop)
        future.result(timeout=SAVE_TIMEOUT_SECONDS)

    async def _upsert(self, round: int, in_doubt: str | None, state: str) -> None:
        from app.api.db import get_session_factory
        from app.api.models import TurnCheckpoint

        now = datetime.now(timezone.utc)
        async with get_session_factory()() as session:
            row = await session.get(TurnCheckpoint, (self.run_id, self.step))
            if row is None:
                row = TurnCheckpoint(run_id=self.run_id, step=self.step, org_id=self.org_id)
                session.add(row)
            row.agent = self.agent
            row.attempt = self.attempt
            row.round = round
            row.in_doubt = in_doubt
            row.encrypted_state = state
            row.updated_at = now
            await session.commit()
