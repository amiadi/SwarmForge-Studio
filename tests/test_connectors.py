"""Tests app/connectors/ against real HTTP servers standing in for
GitHub/Slack (same pattern as tests/test_local_credential_http.py) —
proves the request shape and auth headers are right, and exercises the
real HMAC signature-verification code real services' webhooks use.
"""

import hashlib
import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.connectors import (
    GitHubConnector,
    SlackConnector,
    deliver_webhook,
    generate_webhook_token,
    hash_webhook_token,
    verify_github_signature,
    verify_slack_signature,
)

# --- signature verification (real crypto, no server needed) ----------------


def test_verify_github_signature_accepts_correct_signature():
    secret = "gh-secret"
    body = b'{"action": "opened"}'
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_github_signature(body, signature, secret) is True


def test_verify_github_signature_rejects_wrong_secret():
    body = b'{"action": "opened"}'
    signature = "sha256=" + hmac.new(b"wrong", body, hashlib.sha256).hexdigest()
    assert verify_github_signature(body, signature, "gh-secret") is False


def test_verify_github_signature_rejects_missing_header():
    assert verify_github_signature(b"{}", None, "gh-secret") is False


def test_verify_github_signature_rejects_tampered_body():
    secret = "gh-secret"
    body = b'{"action": "opened"}'
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_github_signature(b'{"action": "closed"}', signature, secret) is False


def test_verify_slack_signature_accepts_correct_signature():
    secret = "slack-secret"
    body = b"text=hello"
    timestamp = str(int(time.time()))
    basestring = f"v0:{timestamp}:".encode() + body
    signature = "v0=" + hmac.new(secret.encode(), basestring, hashlib.sha256).hexdigest()
    assert verify_slack_signature(body, timestamp, signature, secret) is True


def test_verify_slack_signature_rejects_stale_timestamp():
    secret = "slack-secret"
    body = b"text=hello"
    old_timestamp = str(int(time.time()) - 10_000)
    basestring = f"v0:{old_timestamp}:".encode() + body
    signature = "v0=" + hmac.new(secret.encode(), basestring, hashlib.sha256).hexdigest()
    assert verify_slack_signature(body, old_timestamp, signature, secret) is False


def test_verify_slack_signature_rejects_wrong_secret():
    body = b"text=hello"
    timestamp = str(int(time.time()))
    basestring = f"v0:{timestamp}:".encode() + body
    signature = "v0=" + hmac.new(b"wrong", basestring, hashlib.sha256).hexdigest()
    assert verify_slack_signature(body, timestamp, signature, "slack-secret") is False


# --- webhook token generation ------------------------------------------------


def test_generate_webhook_token_is_url_safe_and_unique():
    a, b = generate_webhook_token(), generate_webhook_token()
    assert a != b
    assert all(c.isalnum() or c in "-_" for c in a)


def test_hash_webhook_token_is_deterministic_and_one_way():
    token = generate_webhook_token()
    assert hash_webhook_token(token) == hash_webhook_token(token)
    assert hash_webhook_token(token) != token


# --- real HTTP servers standing in for GitHub/Slack/a generic callback -----


class _RecordingHandler(BaseHTTPRequestHandler):
    received: list[dict] = []
    response_body: dict = {"ok": True}
    status_code = 200

    def log_message(self, format, *args):  # noqa: A002
        pass

    def do_POST(self):  # noqa: N802
        content_length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(content_length)
        self.__class__.received.append(
            {
                "path": self.path,
                "headers": dict(self.headers),
                "body": json.loads(raw_body) if raw_body else None,
            }
        )
        self.send_response(self.status_code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(self.response_body).encode())

    do_GET = do_POST


@pytest.fixture
def fake_server():
    _RecordingHandler.received = []
    _RecordingHandler.response_body = {"ok": True}
    _RecordingHandler.status_code = 200
    server = HTTPServer(("127.0.0.1", 0), _RecordingHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()


async def test_github_create_issue_sends_bearer_token_and_body(fake_server):
    _RecordingHandler.response_body = {"number": 42, "title": "bug"}
    connector = GitHubConnector(token="gh-token-123", api_base=fake_server)

    result = await connector.create_issue("acme/repo", "bug", "something broke")

    assert result == {"number": 42, "title": "bug"}
    [request] = _RecordingHandler.received
    assert request["path"] == "/repos/acme/repo/issues"
    assert request["headers"]["Authorization"] == "Bearer gh-token-123"
    assert request["body"] == {"title": "bug", "body": "something broke"}


async def test_github_get_file_contents_decodes_base64(fake_server):
    import base64

    _RecordingHandler.response_body = {
        "content": base64.b64encode(b"print('hello')\n").decode()
    }
    connector = GitHubConnector(token="gh-token-123", api_base=fake_server)

    contents = await connector.get_file_contents("acme/repo", "app/main.py", ref="main")

    assert contents == "print('hello')\n"
    [request] = _RecordingHandler.received
    assert request["path"] == "/repos/acme/repo/contents/app/main.py?ref=main"


async def test_github_create_issue_comment(fake_server):
    _RecordingHandler.response_body = {"id": 1}
    connector = GitHubConnector(token="gh-token-123", api_base=fake_server)

    await connector.create_issue_comment("acme/repo", 7, "looks good")

    [request] = _RecordingHandler.received
    assert request["path"] == "/repos/acme/repo/issues/7/comments"
    assert request["body"] == {"body": "looks good"}


async def test_slack_post_message_sends_bot_token_and_body(fake_server):
    _RecordingHandler.response_body = {"ok": True, "ts": "123.456"}
    connector = SlackConnector(bot_token="xoxb-test", api_base=fake_server)

    result = await connector.post_message("#general", "hello")

    assert result["ts"] == "123.456"
    [request] = _RecordingHandler.received
    assert request["path"] == "/chat.postMessage"
    assert request["headers"]["Authorization"] == "Bearer xoxb-test"
    assert request["body"] == {"channel": "#general", "text": "hello"}


async def test_slack_post_message_raises_on_slack_api_error(fake_server):
    _RecordingHandler.response_body = {"ok": False, "error": "channel_not_found"}
    connector = SlackConnector(bot_token="xoxb-test", api_base=fake_server)

    with pytest.raises(RuntimeError, match="channel_not_found"):
        await connector.post_message("#nope", "hello")


async def test_deliver_webhook_posts_json_payload(fake_server):
    await deliver_webhook(f"{fake_server}/callback", {"run_id": "abc", "status": "succeeded"})

    [request] = _RecordingHandler.received
    assert request["path"] == "/callback"
    assert request["body"] == {"run_id": "abc", "status": "succeeded"}


async def test_deliver_webhook_raises_on_http_error(fake_server):
    import httpx

    _RecordingHandler.status_code = 500

    with pytest.raises(httpx.HTTPStatusError):
        await deliver_webhook(f"{fake_server}/callback", {"run_id": "abc"})
