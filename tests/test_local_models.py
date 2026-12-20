"""Model names and addresses for a self-hosted server (app/providers/local_models.py).

These are the two failures seen against a real Ollama: a bare name
("LLM Provider NOT provided") and `ollama/<name>` with an address that
ends in /v1 (litellm then asks for /v1/api/..., a 404).
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import MagicMock, patch

import pytest

from app.providers import LLMMessage, LocalCredential, get_provider
from app.providers.local_models import native_base, openai_base, prefix_of, route, with_prefix


@pytest.mark.parametrize(
    ("model", "api_base", "expected"),
    [
        # A bare Ollama name, either address: the OpenAI-compatible API.
        (
            "llama3.2:latest",
            "http://ollama:11434",
            ("openai/llama3.2:latest", "http://ollama:11434/v1"),
        ),
        (
            "llama3.2:latest",
            "http://ollama:11434/v1",
            ("openai/llama3.2:latest", "http://ollama:11434/v1"),
        ),
        # Ollama's own API: the server's root, whichever was saved.
        ("ollama/llama3.2", "http://ollama:11434/v1", ("ollama/llama3.2", "http://ollama:11434")),
        (
            "ollama_chat/llama3.2",
            "http://ollama:11434/",
            ("ollama_chat/llama3.2", "http://ollama:11434"),
        ),
        # vLLM's served names can hold a slash of their own.
        (
            "meta-llama/Llama-3.1-8B",
            "http://vllm:8010/v1",
            ("openai/meta-llama/Llama-3.1-8B", "http://vllm:8010/v1"),
        ),
        ("hosted_vllm/Qwen3", "http://vllm:8010", ("hosted_vllm/Qwen3", "http://vllm:8010/v1")),
        # An address with a path of its own (a proxy) is left as it is.
        ("openai/m", "https://gw.example/llm", ("openai/m", "https://gw.example/llm")),
    ],
)
def test_route_fits_the_name_and_the_address(model, api_base, expected):
    assert route(model, api_base) == expected


def test_helpers():
    assert prefix_of("ollama/x") == "ollama"
    assert prefix_of("meta-llama/x") is None
    assert with_prefix(" qwen3:8b ") == "openai/qwen3:8b"
    assert with_prefix("openai/qwen3:8b") == "openai/qwen3:8b"
    assert openai_base("http://h:1/") == "http://h:1/v1"
    assert native_base("http://h:1/v1/") == "http://h:1"


@patch("litellm.completion")
def test_native_ollama_name_with_a_v1_address_calls_the_servers_root(mock_completion):
    message = MagicMock(content="ok", tool_calls=None)
    mock_completion.return_value = MagicMock(choices=[MagicMock(message=message)])
    credential = LocalCredential(api_base="http://ollama:11434/v1")
    result = get_provider(credential).complete(
        model="ollama/llama3.2:latest",
        messages=[LLMMessage(role="user", content="hi")],
        credential=credential,
    )
    _, kwargs = mock_completion.call_args
    assert (kwargs["model"], kwargs["api_base"]) == (
        "ollama/llama3.2:latest",
        "http://ollama:11434",
    )
    assert result.model == "ollama/llama3.2:latest"


class _OllamaLike(BaseHTTPRequestHandler):
    """Answers only Ollama's OpenAI-compatible chat path, as Ollama does."""

    paths: list[str] = []

    def log_message(self, format, *args):  # noqa: A002
        pass

    def do_POST(self):  # noqa: N802
        type(self).paths.append(self.path)
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path != "/v1/chat/completions":
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"404 page not found")
            return
        answer = {
            "id": "c",
            "object": "chat.completion",
            "model": body.get("model"),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": f"model={body.get('model')}"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(answer).encode())


@pytest.fixture
def ollama_like():
    _OllamaLike.paths = []
    server = HTTPServer(("127.0.0.1", 0), _OllamaLike)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()


@pytest.mark.parametrize("suffix", ["", "/v1"])
def test_a_bare_name_reaches_an_ollama_like_server_over_http(ollama_like, suffix):
    credential = LocalCredential(api_base=ollama_like + suffix)
    result = get_provider(credential).complete(
        model="llama3.2:latest",
        messages=[LLMMessage(role="user", content="hi")],
        credential=credential,
    )
    assert result.content == "model=llama3.2:latest"
    assert _OllamaLike.paths == ["/v1/chat/completions"]
