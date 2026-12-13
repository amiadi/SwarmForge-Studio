"""Tests for inbound webhook receivers (Phase 4): the generic trigger
(token-hash auth), GitHub (real HMAC signature verification), and Slack
(real HMAC signature verification + the deferred run-and-post flow).
"""

import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

from temporalio.client import WorkflowExecutionStatus

from app.api.routers.webhooks import _run_and_post_to_slack
from app.durable.workflows import SwarmWorkflowResult


async def _create_swarm(api_client, name="webhook-swarm"):
    resp = await api_client.post(
        "/v1/swarms",
        json={"name": name, "agents": [{"name": "planner", "model": "m", "system_prompt": "s"}]},
    )
    return resp.json()["id"]


# --- generic trigger webhook -------------------------------------------------


@patch("app.api.service.Client")
async def test_trigger_webhook_starts_a_run_with_stored_credential(mock_client_cls, api_client):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    swarm_id = await _create_swarm(api_client)
    create_resp = await api_client.post(
        "/v1/connections",
        json={
            "kind": "webhook_inbound",
            "name": "ci trigger",
            "config": {"swarm_id": swarm_id},
            "secret": {"run_credential": {"kind": "api_key", "api_key": "sk-stored"}},
        },
    )
    token = create_resp.json()["webhook_token"]

    trigger_resp = await api_client.post(
        f"/v1/webhooks/trigger/{token}", json={"task": "do the thing"}
    )
    assert trigger_resp.status_code == 202
    assert trigger_resp.json()["status"] == "running"

    workflow_input = mock_client.start_workflow.call_args.args[1]
    assert workflow_input.task == "do the thing"
    assert workflow_input.api_key == "sk-stored"


async def test_trigger_webhook_rejects_unknown_token(api_client):
    resp = await api_client.post("/v1/webhooks/trigger/not-a-real-token", json={"task": "x"})
    assert resp.status_code == 404


async def test_trigger_webhook_requires_task(api_client):
    create_resp = await api_client.post(
        "/v1/connections",
        json={
            "kind": "webhook_inbound",
            "name": "ci trigger",
            "config": {"swarm_id": "whatever"},
            "secret": {"run_credential": {"kind": "api_key", "api_key": "sk-stored"}},
        },
    )
    token = create_resp.json()["webhook_token"]

    resp = await api_client.post(f"/v1/webhooks/trigger/{token}", json={})
    assert resp.status_code == 400


@patch("app.api.service.Client")
async def test_trigger_webhook_without_stored_credential_needs_one_in_the_body(
    mock_client_cls, api_client
):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    swarm_id = await _create_swarm(api_client)
    create_resp = await api_client.post(
        "/v1/connections",
        json={"kind": "webhook_inbound", "name": "ci trigger", "config": {"swarm_id": swarm_id}},
    )
    token = create_resp.json()["webhook_token"]

    no_cred_resp = await api_client.post(f"/v1/webhooks/trigger/{token}", json={"task": "x"})
    assert no_cred_resp.status_code == 400

    with_cred_resp = await api_client.post(
        f"/v1/webhooks/trigger/{token}",
        json={"task": "x", "credential": {"kind": "api_key", "api_key": "sk-from-body"}},
    )
    assert with_cred_resp.status_code == 202
    workflow_input = mock_client.start_workflow.call_args.args[1]
    assert workflow_input.api_key == "sk-from-body"


# --- GitHub webhook -----------------------------------------------------------


def _github_signature(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def _create_github_connection(api_client, swarm_id, webhook_secret="gh-webhook-secret"):
    resp = await api_client.post(
        "/v1/connections",
        json={
            "kind": "github",
            "name": "acme/widgets",
            "config": {"swarm_id": swarm_id, "repo": "acme/widgets"},
            "secret": {
                "token": "ghp_x",
                "webhook_secret": webhook_secret,
                "run_credential": {"kind": "api_key", "api_key": "sk-stored"},
            },
        },
    )
    return resp.json()["id"]


@patch("app.api.service.Client")
async def test_github_webhook_triggers_run_on_pull_request_opened(mock_client_cls, api_client):
    mock_client = AsyncMock()
    mock_client.start_workflow = AsyncMock(return_value=MagicMock())
    mock_client_cls.connect = AsyncMock(return_value=mock_client)

    swarm_id = await _create_swarm(api_client)
    connection_id = await _create_github_connection(api_client, swarm_id)

    body = json.dumps(
        {
            "action": "opened",
            "pull_request": {"number": 7, "title": "Fix the bug", "body": "details here"},
        }
    ).encode()
    resp = await api_client.post(
        f"/v1/webhooks/github/{connection_id}",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": _github_signature(body, "gh-webhook-secret"),
        },
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "triggered"

    workflow_input = mock_client.start_workflow.call_args.args[1]
    assert "Fix the bug" in workflow_input.task
    assert workflow_input.api_key == "sk-stored"


async def test_github_webhook_unknown_connection_is_404(api_client):
    resp = await api_client.post(
        "/v1/webhooks/github/does-not-exist",
        content=b"{}",
        headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": "sha256=whatever"},
    )
    assert resp.status_code == 404


async def test_github_webhook_rejects_bad_signature(api_client):
    swarm_id = await _create_swarm(api_client)
    connection_id = await _create_github_connection(api_client, swarm_id)

    body = json.dumps({"action": "opened", "pull_request": {"number": 1, "title": "x"}}).encode()
    resp = await api_client.post(
        f"/v1/webhooks/github/{connection_id}",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": _github_signature(body, "wrong-secret"),
        },
    )
    assert resp.status_code == 401


async def test_github_webhook_ignores_non_pull_request_events(api_client):
    swarm_id = await _create_swarm(api_client)
    connection_id = await _create_github_connection(api_client, swarm_id)

    body = json.dumps({"zen": "Keep it logically awesome."}).encode()
    resp = await api_client.post(
        f"/v1/webhooks/github/{connection_id}",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "ping",
            "X-Hub-Signature-256": _github_signature(body, "gh-webhook-secret"),
        },
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "ignored"


# --- Slack webhook ------------------------------------------------------------


def _slack_signature(body: bytes, secret: str, timestamp: str) -> str:
    basestring = f"v0:{timestamp}:".encode() + body
    return "v0=" + hmac.new(secret.encode(), basestring, hashlib.sha256).hexdigest()


async def _create_slack_connection(api_client, signing_secret="slack-signing-secret"):
    resp = await api_client.post(
        "/v1/connections",
        json={
            "kind": "slack",
            "name": "acme workspace",
            "secret": {"bot_token": "xoxb-test", "signing_secret": signing_secret},
        },
    )
    return resp.json()["id"]


async def test_slack_webhook_acks_immediately_on_valid_signature(api_client):
    connection_id = await _create_slack_connection(api_client)
    body = b"text=do+the+thing&channel_id=C123"
    timestamp = str(int(time.time()))

    resp = await api_client.post(
        f"/v1/webhooks/slack/{connection_id}",
        content=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": _slack_signature(body, "slack-signing-secret", timestamp),
        },
    )
    assert resp.status_code == 202
    assert "do the thing" in resp.json()["text"]


async def test_slack_webhook_rejects_bad_signature(api_client):
    connection_id = await _create_slack_connection(api_client)
    body = b"text=do+the+thing&channel_id=C123"
    timestamp = str(int(time.time()))

    resp = await api_client.post(
        f"/v1/webhooks/slack/{connection_id}",
        content=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": _slack_signature(body, "wrong-secret", timestamp),
        },
    )
    assert resp.status_code == 401


async def test_slack_webhook_unknown_connection_is_404(api_client):
    body = b"text=x&channel_id=C123"
    timestamp = str(int(time.time()))
    resp = await api_client.post(
        "/v1/webhooks/slack/does-not-exist",
        content=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": _slack_signature(body, "whatever", timestamp),
        },
    )
    assert resp.status_code == 404


async def test_run_and_post_to_slack_posts_success_message(sqlite_session_factory):
    from app.api import service
    from app.api.models import ConnectionKind
    from app.api.schemas import SwarmDefinitionCreate

    async with sqlite_session_factory() as session:
        swarm = await service.create_swarm(
            session,
            "org-test",
            SwarmDefinitionCreate(
                name="slack-swarm", agents=[{"name": "a", "model": "m", "system_prompt": "s"}]
            ),
        )
        connection, _ = await service.create_connection(
            session,
            "org-test",
            service.ConnectionCreate(
                kind=ConnectionKind.slack,
                name="acme",
                secret={
                    "bot_token": "xoxb-test",
                    "signing_secret": "secret",
                    "run_credential": {"kind": "api_key", "api_key": "sk-stored"},
                },
            ),
        )
        connection.config = {"swarm_id": swarm.id}
        await session.commit()

    with (
        patch("app.api.service.Client") as mock_client_cls,
        patch("app.connectors.slack.SlackConnector.post_message", new_callable=AsyncMock) as post,
    ):
        mock_client = AsyncMock()
        mock_client.start_workflow = AsyncMock(return_value=MagicMock())
        handle = AsyncMock()
        handle.describe = AsyncMock(
            return_value=MagicMock(status=WorkflowExecutionStatus.COMPLETED)
        )
        handle.result = AsyncMock(
            return_value=SwarmWorkflowResult(steps=[], result="all done", error=None)
        )
        mock_client.get_workflow_handle = MagicMock(return_value=handle)
        mock_client_cls.connect = AsyncMock(return_value=mock_client)

        await _run_and_post_to_slack(
            sqlite_session_factory,
            connection.id,
            "do the thing",
            "C123",
            {"bot_token": "xoxb-test", "signing_secret": "secret"},
        )

    post.assert_awaited_once()
    args, _ = post.call_args
    assert args[0] == "C123"
    assert "all done" in args[1]


async def test_run_and_post_to_slack_posts_failure_message(sqlite_session_factory):
    from app.api import service
    from app.api.models import ConnectionKind
    from app.api.schemas import SwarmDefinitionCreate

    async with sqlite_session_factory() as session:
        swarm = await service.create_swarm(
            session,
            "org-test",
            SwarmDefinitionCreate(
                name="slack-swarm-2", agents=[{"name": "a", "model": "m", "system_prompt": "s"}]
            ),
        )
        connection, _ = await service.create_connection(
            session,
            "org-test",
            service.ConnectionCreate(
                kind=ConnectionKind.slack,
                name="acme",
                secret={
                    "bot_token": "xoxb-test",
                    "signing_secret": "secret",
                    "run_credential": {"kind": "api_key", "api_key": "sk-stored"},
                },
            ),
        )
        connection.config = {"swarm_id": swarm.id}
        await session.commit()

    with (
        patch("app.api.service.Client") as mock_client_cls,
        patch("app.connectors.slack.SlackConnector.post_message", new_callable=AsyncMock) as post,
    ):
        mock_client = AsyncMock()
        mock_client.start_workflow = AsyncMock(return_value=MagicMock())
        handle = AsyncMock()
        handle.describe = AsyncMock(
            return_value=MagicMock(status=WorkflowExecutionStatus.TERMINATED)
        )
        mock_client.get_workflow_handle = MagicMock(return_value=handle)
        mock_client_cls.connect = AsyncMock(return_value=mock_client)

        await _run_and_post_to_slack(
            sqlite_session_factory,
            connection.id,
            "do the thing",
            "C123",
            {"bot_token": "xoxb-test", "signing_secret": "secret"},
        )

    post.assert_awaited_once()
    args, _ = post.call_args
    assert args[0] == "C123"
    assert "Run failed" in args[1]
