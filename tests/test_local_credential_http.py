"""Tests LocalCredential against a real HTTP server speaking vLLM's shape:
an OpenAI-compatible endpoint started with `--api-key`, which rejects any
request whose `Authorization: Bearer <key>` header doesn't match.

tests/test_providers.py already covers that `api_key` is forwarded to
litellm's `completion()` call (mocked). This goes one step further and
proves the key actually arrives on the wire as the Bearer header such a
server checks — not just that litellm's Python API received it — by
driving a real HTTP request through `LiteLLMProvider` end to end.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.providers import LLMMessage, LocalCredential, get_provider

EXPECTED_API_KEY = "sk-vllm-test-key"


class _FakeVLLMHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - matches BaseHTTPRequestHandler
        pass  # keep test output quiet

    def do_POST(self):  # noqa: N802 - required method name
        auth = self.headers.get("Authorization", "")
        if auth != f"Bearer {EXPECTED_API_KEY}":
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": {"message": "invalid api key"}}).encode())
            return

        content_length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(content_length)  # drain the request body

        body = {
            "id": "chatcmpl-fake",
            "object": "chat.completion",
            "model": "fake-vllm-model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "authenticated ok"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())


@pytest.fixture
def fake_vllm_server():
    server = HTTPServer(("127.0.0.1", 0), _FakeVLLMHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        thread.join()


def test_local_credential_sends_bearer_token_a_vllm_server_accepts(fake_vllm_server):
    credential = LocalCredential(api_base=fake_vllm_server, api_key=EXPECTED_API_KEY)
    provider = get_provider(credential)

    result = provider.complete(
        model="openai/fake-vllm-model",
        messages=[LLMMessage(role="user", content="hi")],
        credential=credential,
    )

    assert result.content == "authenticated ok"


def test_local_credential_wrong_api_key_is_rejected_by_the_server(fake_vllm_server):
    credential = LocalCredential(api_base=fake_vllm_server, api_key="wrong-key")
    provider = get_provider(credential)

    with pytest.raises(Exception, match="invalid api key|401|AuthenticationError"):
        provider.complete(
            model="openai/fake-vllm-model",
            messages=[LLMMessage(role="user", content="hi")],
            credential=credential,
        )
