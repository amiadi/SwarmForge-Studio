"""Unit tests for `submit_swarm_run`, mocking Temporal's Client entirely
so this needs no real server/network access (same spirit as the
ActivityEnvironment-based activity tests).
"""

from unittest.mock import ANY, AsyncMock, patch

import pytest

from app.durable.client import submit_swarm_run
from app.durable.worker import TASK_QUEUE
from app.durable.workflows import SwarmAgentConfig, SwarmWorkflowInput, SwarmWorkflowResult


@pytest.mark.asyncio
@patch("app.durable.client.Client")
async def test_submit_swarm_run_starts_workflow_and_awaits_result(mock_client_cls):
    expected = SwarmWorkflowResult(result="done")
    mock_handle = AsyncMock()
    mock_handle.result.return_value = expected
    mock_client = AsyncMock()
    mock_client.start_workflow.return_value = mock_handle
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    workflow_input = SwarmWorkflowInput(
        task="ship it",
        agents=[SwarmAgentConfig(name="a", model="m", system_prompt="s")],
        credential_kind="api_key",
        api_key="k",
    )

    result = await submit_swarm_run(workflow_input, address="temporal.example:7233")

    mock_client_cls.connect.assert_awaited_once_with(
        "temporal.example:7233", interceptors=[], data_converter=ANY
    )
    args, kwargs = mock_client.start_workflow.call_args
    assert args[1] is workflow_input
    assert kwargs["task_queue"] == TASK_QUEUE
    assert kwargs["id"].startswith("swarmforge-swarm-")
    mock_handle.result.assert_awaited_once()
    assert result is expected


@pytest.mark.asyncio
@patch("app.durable.client.Client")
async def test_submit_swarm_run_uses_caller_supplied_workflow_id(mock_client_cls):
    mock_handle = AsyncMock()
    mock_handle.result.return_value = SwarmWorkflowResult()
    mock_client = AsyncMock()
    mock_client.start_workflow.return_value = mock_handle
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    workflow_input = SwarmWorkflowInput(
        task="t",
        agents=[SwarmAgentConfig(name="a", model="m", system_prompt="s")],
        credential_kind="api_key",
        api_key="k",
    )

    await submit_swarm_run(workflow_input, workflow_id="my-run-id")

    _, kwargs = mock_client.start_workflow.call_args
    assert kwargs["id"] == "my-run-id"


@pytest.mark.asyncio
@patch.dict("os.environ", {"TEMPORAL_ADDRESS": "env-host:7233"})
@patch("app.durable.client.Client")
async def test_submit_swarm_run_falls_back_to_env_address(mock_client_cls):
    mock_handle = AsyncMock()
    mock_handle.result.return_value = SwarmWorkflowResult()
    mock_client = AsyncMock()
    mock_client.start_workflow.return_value = mock_handle
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    workflow_input = SwarmWorkflowInput(
        task="t",
        agents=[SwarmAgentConfig(name="a", model="m", system_prompt="s")],
        credential_kind="api_key",
        api_key="k",
    )

    await submit_swarm_run(workflow_input)

    mock_client_cls.connect.assert_awaited_once_with(
        "env-host:7233", interceptors=[], data_converter=ANY
    )
