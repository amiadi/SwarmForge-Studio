"""Logging inside Temporal's workflow sandbox.

On lab-station every swarm run stayed "running": each workflow task failed,
and the SDK's "Failed activation" log line, which carries the reason, came
out as "--- Logging error ---" instead. The JSON formatter imported
OpenTelemetry while formatting, and inside the sandbox that import reads
os.environ, which the sandbox refuses. These tests replay workflows with
the worker's own sandbox settings and check that log lines are written,
with the exception they carry.
"""

from __future__ import annotations

import io
import json
import logging

import pytest
from temporalio.client import WorkflowHistory
from temporalio.worker import Replayer
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

from app.durable.worker import workflow_runner
from app.observability import configure_logging
from tests.sandbox_log_workflows import FailsItsActivation, LogsInsideWorkflow


def _first_task_history(workflow_type: str) -> WorkflowHistory:
    started = {
        "workflowType": {"name": workflow_type},
        "taskQueue": {"name": "q"},
        "workflowTaskTimeout": "10s",
        "originalExecutionRunId": "run-1",
        "firstExecutionRunId": "run-1",
        "attempt": 1,
    }
    events = [
        {
            "eventId": "1",
            "eventTime": "2026-12-14T00:00:00Z",
            "eventType": "EVENT_TYPE_WORKFLOW_EXECUTION_STARTED",
            "workflowExecutionStartedEventAttributes": started,
        },
        {
            "eventId": "2",
            "eventTime": "2026-12-14T00:00:00Z",
            "eventType": "EVENT_TYPE_WORKFLOW_TASK_SCHEDULED",
            "workflowTaskScheduledEventAttributes": {
                "taskQueue": {"name": "q"},
                "startToCloseTimeout": "10s",
                "attempt": 1,
            },
        },
        {
            "eventId": "3",
            "eventTime": "2026-12-14T00:00:00Z",
            "eventType": "EVENT_TYPE_WORKFLOW_TASK_STARTED",
            "workflowTaskStartedEventAttributes": {"scheduledEventId": "2"},
        },
    ]
    return WorkflowHistory.from_json("wf-1", {"events": events})


@pytest.fixture
def json_logs(monkeypatch):
    """The worker's JSON logging, into a buffer, with formatting errors
    collected instead of printed."""
    monkeypatch.setenv("SWARMFORGE_LOG_FORMAT", "json")
    stream = io.StringIO()
    handler = configure_logging("swarmforge-worker", stream=stream)
    errors: list[BaseException | None] = []

    def handle_error(record: logging.LogRecord) -> None:
        import sys

        errors.append(sys.exc_info()[1])

    monkeypatch.setattr(handler, "handleError", handle_error)
    yield stream, errors
    logging.getLogger().removeHandler(handler)


def _lines(stream: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


@pytest.mark.parametrize(
    "runner",
    [workflow_runner(), SandboxedWorkflowRunner()],
    ids=["worker-sandbox", "default-sandbox"],
)
async def test_a_log_line_inside_a_workflow_is_written(json_logs, runner) -> None:
    stream, errors = json_logs
    replayer = Replayer(workflows=[LogsInsideWorkflow], workflow_runner=runner)
    result = await replayer.replay_workflow(
        _first_task_history("LogsInsideWorkflow"), raise_on_replay_failure=False
    )

    assert result.replay_failure is None
    assert errors == []
    messages = [line["message"] for line in _lines(stream)]
    assert any("logged from inside the workflow" in m for m in messages)


@pytest.mark.parametrize(
    "runner",
    [workflow_runner(), SandboxedWorkflowRunner()],
    ids=["worker-sandbox", "default-sandbox"],
)
async def test_a_failed_activation_is_logged_with_its_cause(json_logs, runner) -> None:
    stream, errors = json_logs
    replayer = Replayer(workflows=[FailsItsActivation], workflow_runner=runner)
    await replayer.replay_workflow(
        _first_task_history("FailsItsActivation"), raise_on_replay_failure=False
    )

    assert errors == []
    failed = [line for line in _lines(stream) if "Failed activation" in line["message"]]
    assert failed, _lines(stream)
    assert "the real cause of the failed activation" in failed[0]["exception"]


def test_the_worker_passes_opentelemetry_through_the_sandbox() -> None:
    assert "opentelemetry" in workflow_runner().restrictions.passthrough_modules
