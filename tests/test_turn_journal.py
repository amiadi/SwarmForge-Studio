"""A retried turn doesn't send the same thing twice: the journal of an
agent's turn (app/durable/turn_journal.py, app/agents/turn.py)."""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from app.agents.spec import AgentSpec
from app.agents.turn import (
    SavedTurn,
    WriteOutcomeUnknown,
    run_agent_turn,
    unanswered_calls,
)
from app.api.models import RunEvent, TurnCheckpoint
from app.durable import run_events
from app.durable.activities import RunAgentStepInput, run_agent_step
from app.durable.errors import is_permanent_error
from app.durable.turn_journal import (
    DatabaseTurnJournal,
    JournalClosed,
    decode_messages,
    encode_messages,
)
from app.providers import ApiKeyCredential, LLMMessage, LLMResponse, ToolCall
from app.tools import ToolSpec, register_tool

CREDENTIAL = ApiKeyCredential(api_key="k")
WRITE = frozenset({"network", "external_write"})


class MemoryJournal:
    """The journal protocol, kept in memory: what a database would hold."""

    def __init__(self, saved: SavedTurn | None = None) -> None:
        self.saved = saved
        self.log: list[tuple[str, int, str | None]] = []

    def before_write(self, round, messages, call):
        self.log.append(("before", round, call.name))
        self.saved = SavedTurn(round=round, messages=tuple(messages[2:]), in_doubt=call.name)

    def after_write(self, round, messages):
        self.log.append(("after", round, None))
        self.saved = SavedTurn(round=round, messages=tuple(messages[2:]))


def _tools():
    sent: list[dict] = []
    send = ToolSpec(
        name="send",
        description="sends",
        parameters={"type": "object", "properties": {}},
        handler=lambda args: sent.append(args) or "sent",
        permissions=WRITE,
    )
    look = ToolSpec(
        name="look",
        description="reads",
        parameters={"type": "object", "properties": {}},
        handler=lambda args: "seen",
        permissions=frozenset({"network"}),
    )
    return send, look, sent


def _call(call_id: str, name: str, **arguments) -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=arguments)


def test_a_retry_after_a_write_carries_on_without_sending_again():
    send, look, sent = _tools()
    agent = AgentSpec(name="a", model="m", system_prompt="s", tools=(send, look))
    journal = MemoryJournal()

    first = MagicMock()
    first.complete.side_effect = [
        LLMResponse(content="", model="m", raw={}, tool_calls=(_call("c1", "send", to="x"),)),
        RuntimeError("429 rate limited"),
    ]
    with pytest.raises(RuntimeError):
        run_agent_turn(first, CREDENTIAL, agent, "task", journal=journal)
    assert sent == [{"to": "x"}]
    assert journal.log == [("before", 1, "send"), ("after", 1, None)]
    assert journal.saved is not None and journal.saved.in_doubt is None

    retry = MagicMock()
    retry.complete.return_value = LLMResponse(content="done", model="m", raw={})
    events: list[tuple[str, dict]] = []
    output = run_agent_turn(
        retry,
        CREDENTIAL,
        agent,
        "task",
        journal=journal,
        on_event=lambda t, d: events.append((t, d)),
    )

    assert output == "done"
    assert sent == [{"to": "x"}]  # not sent a second time
    retry.complete.assert_called_once()
    messages = retry.complete.call_args.kwargs["messages"]
    assert [m.role for m in messages] == ["system", "user", "assistant", "tool"]
    assert messages[0].content == "s" and messages[1].content == "task"
    assert messages[3].content == "sent" and messages[3].tool_call_id == "c1"
    assert events[0] == ("turn_resumed", {"round": 2, "pending_tool_calls": 0})
    assert events[1][1]["round"] == 2


def test_the_rest_of_a_rounds_tool_calls_run_after_a_resume():
    send, look, sent = _tools()
    agent = AgentSpec(name="a", model="m", system_prompt="s", tools=(send, look))
    calls = (_call("c1", "send", to="x"), _call("c2", "look"))
    saved = SavedTurn(
        round=1,
        messages=(
            LLMMessage(role="assistant", content="", tool_calls=calls),
            LLMMessage(role="tool", content="sent", tool_call_id="c1", name="send"),
        ),
    )
    journal = MemoryJournal(saved)
    provider = MagicMock()
    provider.complete.return_value = LLMResponse(content="done", model="m", raw={})

    assert run_agent_turn(provider, CREDENTIAL, agent, "task", journal=journal) == "done"

    assert sent == []  # c1 already ran on the first attempt
    messages = provider.complete.call_args.kwargs["messages"]
    assert [m.tool_call_id for m in messages if m.role == "tool"] == ["c1", "c2"]
    assert journal.log == []  # reading isn't journaled


def test_a_write_in_doubt_stops_the_turn_instead_of_sending_again():
    send, look, sent = _tools()
    agent = AgentSpec(name="a", model="m", system_prompt="s", tools=(send,))
    journal = MemoryJournal(SavedTurn(round=1, messages=(), in_doubt="send"))
    provider = MagicMock()

    with pytest.raises(WriteOutcomeUnknown) as raised:
        run_agent_turn(provider, CREDENTIAL, agent, "task", journal=journal)

    assert raised.value.tool == "send"
    assert sent == []
    provider.complete.assert_not_called()
    assert is_permanent_error(raised.value)


def test_a_failed_save_before_a_write_means_no_write():
    send, look, sent = _tools()
    agent = AgentSpec(name="a", model="m", system_prompt="s", tools=(send,))
    journal = MemoryJournal()
    journal.before_write = MagicMock(side_effect=OSError("database gone"))
    provider = MagicMock()
    provider.complete.return_value = LLMResponse(
        content="", model="m", raw={}, tool_calls=(_call("c1", "send"),)
    )

    with pytest.raises(OSError):
        run_agent_turn(provider, CREDENTIAL, agent, "task", journal=journal)
    assert sent == []


def test_unanswered_calls_are_those_of_the_last_assistant_message_without_a_result():
    calls = (_call("a", "x"), _call("b", "y"))
    messages = [
        LLMMessage(role="system", content="s"),
        LLMMessage(role="assistant", content="", tool_calls=calls),
        LLMMessage(role="tool", content="r", tool_call_id="a"),
    ]
    assert [c.id for c in unanswered_calls(messages)] == ["b"]
    assert unanswered_calls(messages[:1]) == ()


def test_messages_survive_the_round_trip_encrypted():
    messages = [
        LLMMessage(role="assistant", content="hi", tool_calls=(_call("c1", "send", to="x"),)),
        LLMMessage(role="tool", content="sent", tool_call_id="c1", name="send"),
    ]
    encrypted = encode_messages(messages)
    assert "sent" not in encrypted
    assert decode_messages(encrypted) == tuple(messages)


# --- in the activity, with the database ---------------------------------------


@pytest.fixture
def mail_tool():
    sent: list[dict] = []
    register_tool(
        ToolSpec(
            name="journal_test_send",
            description="sends",
            parameters={"type": "object", "properties": {}},
            handler=lambda args: sent.append(args) or "sent",
            permissions=WRITE,
        )
    )
    return "journal_test_send", sent


def _step_input(tool_name: str) -> RunAgentStepInput:
    return RunAgentStepInput(
        agent_name="mailer",
        model="m",
        system_prompt="the system prompt",
        context="Task: send it",
        credential_kind="api_key",
        api_key="k",
        tool_names=[tool_name],
        org_id="org-a",
        run_id="run-1",
        step=3,
    )


async def _checkpoints(factory) -> list[TurnCheckpoint]:
    async with factory() as session:
        return list((await session.scalars(select(TurnCheckpoint))).all())


@patch("app.durable.activities.get_provider")
async def test_activity_retry_after_a_send_doesnt_send_again(
    mock_get_provider, sqlite_session_factory, mail_tool
):
    tool_name, sent = mail_tool
    first = MagicMock()
    first.complete.side_effect = [
        LLMResponse(content="", model="m", raw={}, tool_calls=(_call("c1", tool_name, to="x"),)),
        RuntimeError("429 rate limited"),
    ]
    mock_get_provider.return_value = first

    with pytest.raises(RuntimeError):
        await ActivityEnvironment().run(run_agent_step, _step_input(tool_name))

    rows = await _checkpoints(sqlite_session_factory)
    assert [(r.run_id, r.step, r.org_id, r.round, r.in_doubt) for r in rows] == [
        ("run-1", 3, "org-a", 1, None)
    ]
    # Neither the system prompt nor the task is kept.
    assert "the system prompt" not in str(decode_messages(rows[0].encrypted_state))
    assert "send it" not in str(decode_messages(rows[0].encrypted_state))

    retry = MagicMock()
    retry.complete.return_value = LLMResponse(content="mailed", model="m", raw={})
    mock_get_provider.return_value = retry

    assert await ActivityEnvironment().run(run_agent_step, _step_input(tool_name)) == "mailed"
    assert sent == [{"to": "x"}]
    assert await _checkpoints(sqlite_session_factory) == []

    async with sqlite_session_factory() as session:
        types = [e.type for e in (await session.scalars(select(RunEvent))).all()]
    assert "turn_resumed" in types


@patch("app.durable.activities.get_provider")
async def test_activity_stops_without_retrying_when_a_send_is_in_doubt(
    mock_get_provider, sqlite_session_factory, mail_tool
):
    tool_name, sent = mail_tool
    async with sqlite_session_factory() as session:
        session.add(
            TurnCheckpoint(
                run_id="run-1",
                step=3,
                org_id="org-a",
                round=1,
                in_doubt=tool_name,
                encrypted_state=encode_messages([]),
                updated_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
    provider = MagicMock()
    mock_get_provider.return_value = provider

    with pytest.raises(ApplicationError) as raised:
        await ActivityEnvironment().run(run_agent_step, _step_input(tool_name))

    assert raised.value.non_retryable
    assert sent == []
    provider.complete.assert_not_called()
    async with sqlite_session_factory() as session:
        failed = (
            await session.scalars(select(RunEvent).where(RunEvent.type == "agent_failed"))
        ).one()
    data = run_events.decode_payload(failed.encrypted_payload)
    assert data["retryable"] is False
    assert "isn't known whether it finished" in data["error"]


@patch("app.durable.activities.get_provider")
async def test_activity_without_write_tools_keeps_no_journal(
    mock_get_provider, sqlite_session_factory
):
    register_tool(
        ToolSpec(
            name="journal_test_read",
            description="reads",
            parameters={"type": "object", "properties": {}},
            handler=lambda args: "seen",
        )
    )
    provider = MagicMock()
    provider.complete.side_effect = [
        LLMResponse(
            content="", model="m", raw={}, tool_calls=(_call("c1", "journal_test_read"),)
        ),
        RuntimeError("429 rate limited"),
    ]
    mock_get_provider.return_value = provider

    with pytest.raises(RuntimeError):
        await ActivityEnvironment().run(run_agent_step, _step_input("journal_test_read"))
    assert await _checkpoints(sqlite_session_factory) == []


async def test_a_closed_journal_refuses_to_save(sqlite_session_factory):
    journal = await DatabaseTurnJournal.load("run-1", "org-a", 1, "a", 1)
    assert journal is not None and journal.saved is None
    journal.close()
    with pytest.raises(JournalClosed):
        journal.before_write(1, [], _call("c1", "send"))


async def test_no_run_id_means_no_journal():
    assert await DatabaseTurnJournal.load(None, "org-a", 1, "a", 1) is None
