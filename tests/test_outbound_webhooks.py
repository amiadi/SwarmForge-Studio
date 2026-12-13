"""Outbound-webhook delivery on run completion (Phase 4), against a real
local HTTP server (same pattern as tests/test_connectors.py) — proves an
org's configured webhook_outbound connection actually receives the run's
result over the wire, and that a broken callback doesn't affect the run.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from temporalio.client import WorkflowExecutionStatus

from app.durable.workflows import SwarmWorkflowResult


class _RecordingHandler(BaseHTTPRequestHandler):
    received: list[dict] = []
    status_code = 200

    def log_message(self, format, *args):  # noqa: A002
        pass

    def do_POST(self):  # noqa: N802
        content_length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(content_length)
        self.__class__.received.append(json.loads(raw_body))
        self.send_response(self.status_code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"{}")


@pytest.fixture
def fake_callback_server():
    _RecordingHandler.received = []
    _RecordingHandler.status_code = 200
    server = HTTPServer(("127.0.0.1", 0), _RecordingHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/callback"
    finally:
        server.shutdown()
        thread.join()


async def _create_swarm_run_and_outbound_connection(api_client, fake_callback_server):
    await api_client.post(
        "/v1/connections",
        json={
            "kind": "webhook_outbound",
            "name": "my callback",
            "config": {"callback_url": fake_callback_server},
        },
    )
    swarm_resp = await api_client.post(
        "/v1/swarms",
        json={
            "name": "outbound-swarm",
            "agents": [{"name": "planner", "model": "m", "system_prompt": "s"}],
        },
    )
    swarm_id = swarm_resp.json()["id"]

    with patch("app.api.service.Client") as mock_client_cls:
        mock_client = AsyncMock()
        mock_client.start_workflow = AsyncMock(return_value=MagicMock())
        mock_client_cls.connect = AsyncMock(return_value=mock_client)
        run_resp = await api_client.post(
            f"/v1/swarms/{swarm_id}/runs",
            json={"task": "x", "credential": {"kind": "api_key", "api_key": "sk-test"}},
        )
    return run_resp.json()["id"]


@patch("app.api.service.Client")
async def test_run_completion_delivers_to_outbound_webhook(
    mock_client_cls, api_client, fake_callback_server
):
    run_id = await _create_swarm_run_and_outbound_connection(api_client, fake_callback_server)

    handle = AsyncMock()
    handle.describe = AsyncMock(return_value=MagicMock(status=WorkflowExecutionStatus.COMPLETED))
    handle.result = AsyncMock(
        return_value=SwarmWorkflowResult(steps=[], result="done!", error=None)
    )
    mock_client = AsyncMock()
    mock_client.get_workflow_handle = MagicMock(return_value=handle)
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    get_resp = await api_client.get(f"/v1/runs/{run_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["status"] == "succeeded"

    [delivered] = _RecordingHandler.received
    assert delivered["run_id"] == run_id
    assert delivered["status"] == "succeeded"
    assert delivered["result"] == "done!"


@patch("app.api.service.Client")
async def test_broken_outbound_webhook_does_not_affect_run_status(
    mock_client_cls, api_client, fake_callback_server
):
    _RecordingHandler.status_code = 500
    run_id = await _create_swarm_run_and_outbound_connection(api_client, fake_callback_server)

    handle = AsyncMock()
    handle.describe = AsyncMock(return_value=MagicMock(status=WorkflowExecutionStatus.COMPLETED))
    handle.result = AsyncMock(
        return_value=SwarmWorkflowResult(steps=[], result="done!", error=None)
    )
    mock_client = AsyncMock()
    mock_client.get_workflow_handle = MagicMock(return_value=handle)
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    get_resp = await api_client.get(f"/v1/runs/{run_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["status"] == "succeeded"
