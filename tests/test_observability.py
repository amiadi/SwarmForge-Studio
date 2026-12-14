"""Phase 6: structured logs, request ids, Loki shipping, traces and
metrics — and that none of them carries prompts, tool content, secrets or
webhook tokens."""

import io
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.agents.spec import AgentSpec
from app.agents.turn import MaxToolRoundsExceeded, run_agent_turn
from app.observability import logs, telemetry
from app.observability import metrics as m
from app.observability.http import RequestContextMiddleware
from app.observability.loki import LokiHandler
from app.providers import ApiKeyCredential, LLMResponse, ToolCall
from app.tools import ToolSpec

SECRET_TOKEN = "whk_SuperSecretTriggerToken123"
PROMPT = "PROMPT-TEXT-THAT-MUST-NOT-LEAK"
TOOL_ARG = "TOOL-ARGUMENT-THAT-MUST-NOT-LEAK"
TOOL_RESULT = "TOOL-RESULT-THAT-MUST-NOT-LEAK"


# -- logs -----------------------------------------------------------------
def _record(msg: str, **extra) -> logging.LogRecord:
    record = logging.getLogger("t").makeRecord("t", logging.INFO, "f.py", 1, msg, None, None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_formatter_writes_one_object_with_ids_and_extras():
    token = logs.request_id_var.set("req-1")
    try:
        line = logs.JsonFormatter("svc").format(_record("hello", run_count=3))
    finally:
        logs.request_id_var.reset(token)
    data = json.loads(line)
    assert data["message"] == "hello"
    assert data["service"] == "svc"
    assert data["level"] == "INFO"
    assert data["request_id"] == "req-1"
    assert data["run_count"] == 3
    assert data["time"].endswith("+00:00")


def test_json_formatter_redacts_string_extras_and_tracebacks():
    try:
        raise ValueError("api_key=sk-abcdefghijklmnopqrstuvwxyz")
    except ValueError:
        import sys

        record = logging.getLogger("t").makeRecord(
            "t", logging.ERROR, "f.py", 1, "boom", None, sys.exc_info()
        )
    record.header = "Bearer abcdefghijklmnop123456"
    data = json.loads(logs.JsonFormatter("svc").format(record))
    assert "abcdefghijklmnop123456" not in data["header"]
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in data["exception"]


def test_configure_logging_is_idempotent_and_quiets_uvicorn_access(monkeypatch):
    monkeypatch.setenv("SWARMFORGE_LOG_FORMAT", "json")
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        stream = io.StringIO()
        logs.configure_logging("svc", stream=stream)
        logs.configure_logging("svc", stream=stream)
        ours = [h for h in root.handlers if getattr(h, "_swarmforge_handler", False)]
        assert len(ours) == 1
        assert logging.getLogger("uvicorn.access").level == logging.WARNING
        logging.getLogger("x").warning("hi %s", "there")
        assert json.loads(stream.getvalue().strip().splitlines()[-1])["message"] == "hi there"
    finally:
        for handler in list(root.handlers):
            if handler not in before:
                root.removeHandler(handler)


def test_text_format(monkeypatch):
    monkeypatch.setenv("SWARMFORGE_LOG_FORMAT", "text")
    assert logs.log_format() == "text"
    monkeypatch.setenv("SWARMFORGE_LOG_FORMAT", "nonsense")
    assert logs.log_format() == "json"


# -- request ids and the access log ----------------------------------------
@pytest.fixture
def small_app():
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)

    @app.post("/v1/webhooks/trigger/{token}")
    async def trigger(token: str) -> dict:
        logging.getLogger("inner").info("handling")
        return {"ok": True}

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    return app


def test_request_id_is_returned_and_logged_with_the_route_template(small_app, caplog):
    client = TestClient(small_app)
    with caplog.at_level(logging.INFO):
        response = client.post(f"/v1/webhooks/trigger/{SECRET_TOKEN}")
    assert response.status_code == 200
    request_id = response.headers["x-request-id"]
    assert len(request_id) == 32
    access = [r for r in caplog.records if r.name == "swarmforge.access"]
    assert access and access[0].http_route == "/v1/webhooks/trigger/{token}"
    assert access[0].http_status == 200
    # The test client's own httpx log line names the URL; our records must not.
    ours = [r for r in caplog.records if r.name.startswith(("swarmforge", "inner"))]
    assert all(SECRET_TOKEN not in r.getMessage() for r in ours)


def test_caller_request_id_is_kept_only_if_plain(small_app):
    client = TestClient(small_app)
    assert client.get("/healthz", headers={"X-Request-ID": "abc-123"}).headers["x-request-id"] == (
        "abc-123"
    )
    odd = client.get("/healthz", headers={"X-Request-ID": "bad id\nwith spaces"})
    assert odd.headers["x-request-id"] != "bad id\nwith spaces"


def test_successful_probes_are_not_access_logged(small_app, caplog):
    with caplog.at_level(logging.INFO):
        TestClient(small_app).get("/healthz")
    assert not [r for r in caplog.records if r.name == "swarmforge.access"]


# -- Loki --------------------------------------------------------------------
class _LokiStub(BaseHTTPRequestHandler):
    bodies: list = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers["Content-Length"])
        type(self).bodies.append((self.path, json.loads(self.rfile.read(length))))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):  # quiet
        pass


def test_loki_handler_ships_json_lines_with_low_cardinality_labels():
    _LokiStub.bodies = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LokiStub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        handler = LokiHandler(
            f"http://127.0.0.1:{server.server_port}", "swarmforge-test", flush_interval=0.1
        )
        handler.emit(_record("first"))
        handler.emit(_record("second api_key=sk-abcdefghijklmnopqrstuv"))
        handler.close()
    finally:
        server.shutdown()
    assert _LokiStub.bodies, "nothing reached the Loki stub"
    path, body = _LokiStub.bodies[0]
    assert path == "/loki/api/v1/push"
    stream = body["streams"][0]
    assert stream["stream"] == {"service_name": "swarmforge-test", "level": "info"}
    lines = [json.loads(value[1]) for value in stream["values"]]
    assert [line["message"] for line in lines][0] == "first"


def test_loki_handler_never_blocks_when_loki_is_down():
    handler = LokiHandler(
        "http://127.0.0.1:9", "svc", flush_interval=0.05, max_queue=2, timeout=0.2
    )
    for _ in range(10):
        handler.emit(_record("x"))  # must return at once
    handler.close()
    assert handler.dropped >= 8


# -- traces and metrics -------------------------------------------------------
@pytest.fixture(scope="module")
def otel():
    spans = InMemorySpanExporter()
    reader = InMemoryMetricReader()
    telemetry.reset_for_tests()
    assert telemetry.setup_telemetry("swarmforge-test", span_exporter=spans, metric_reader=reader)
    yield spans, reader
    telemetry.reset_for_tests()


def _metric_points(reader, name):
    data = reader.get_metrics_data()
    points = []
    for rm in data.resource_metrics if data else []:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                if metric.name == name:
                    points.extend(metric.data.data_points)
    return points


def _all_attribute_text(spans) -> str:
    return json.dumps([dict(s.attributes or {}) for s in spans]) + " ".join(s.name for s in spans)


def test_agent_turn_spans_and_metrics_hold_no_content(otel):
    spans, reader = otel
    spans.clear()
    tool = ToolSpec(
        name="lookup",
        description="d",
        parameters={"type": "object", "properties": {}},
        handler=lambda args: TOOL_RESULT,
    )
    provider = MagicMock()
    provider.complete.side_effect = [
        LLMResponse(
            content="",
            model="openai/gpt-x",
            raw={"usage": {"prompt_tokens": 11, "completion_tokens": 4}},
            tool_calls=(ToolCall(id="c1", name="lookup", arguments={"q": TOOL_ARG}),),
        ),
        LLMResponse(
            content="done",
            model="openai/gpt-x",
            raw={"usage": {"input_tokens": 20, "output_tokens": 6}},
        ),
    ]
    agent = AgentSpec(name="writer", model="openai/gpt-x", system_prompt=PROMPT, tools=(tool,))
    assert run_agent_turn(provider, ApiKeyCredential(api_key="sk-x"), agent, PROMPT) == "done"

    finished = spans.get_finished_spans()
    names = [s.name for s in finished]
    assert names.count("chat openai/gpt-x") == 2
    assert "tool lookup" in names
    turn = next(s for s in finished if s.name == "agent.turn writer")
    assert turn.attributes["swarmforge.agent.rounds"] == 2
    chat = next(s for s in finished if s.name == "chat openai/gpt-x")
    assert chat.parent.span_id == turn.context.span_id
    assert chat.attributes["gen_ai.usage.input_tokens"] == 11
    text = _all_attribute_text(finished)
    for secret in (PROMPT, TOOL_ARG, TOOL_RESULT, "sk-x"):
        assert secret not in text

    tokens = {
        (p.attributes["model"], p.attributes["type"]): p.value
        for p in _metric_points(reader, "swarmforge.llm.tokens")
    }
    assert tokens[("openai/gpt-x", "input")] >= 31
    assert tokens[("openai/gpt-x", "output")] >= 10
    tool_points = _metric_points(reader, "swarmforge.tool.call.duration")
    assert any(
        p.attributes == {"tool": "lookup", "outcome": "ok"} and p.count >= 1 for p in tool_points
    )


def test_failed_turns_are_measured_by_outcome(otel):
    spans, reader = otel
    provider = MagicMock()
    provider.complete.return_value = LLMResponse(
        content="",
        model="m",
        raw={},
        tool_calls=(ToolCall(id="c", name="missing", arguments={}),),
    )
    agent = AgentSpec(name="looper", model="m", system_prompt="s", max_tool_rounds=1)
    with pytest.raises(MaxToolRoundsExceeded):
        run_agent_turn(provider, ApiKeyCredential(api_key="k"), agent, "c")
    outcomes = {
        p.attributes["outcome"] for p in _metric_points(reader, "swarmforge.agent.turn.duration")
    }
    assert "max_tool_rounds" in outcomes
    tool_outcomes = {
        p.attributes["outcome"] for p in _metric_points(reader, "swarmforge.tool.call.duration")
    }
    assert "unknown_tool" in tool_outcomes


def test_fastapi_spans_never_hold_a_webhook_token_or_query(otel):
    spans, reader = otel
    spans.clear()
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)

    @app.post("/v1/webhooks/trigger/{token}")
    async def trigger(token: str) -> dict:
        return {"ok": True}

    telemetry.instrument_fastapi(app)
    response = TestClient(app).post(f"/v1/webhooks/trigger/{SECRET_TOKEN}?code=abc123secret")
    assert response.status_code == 200
    finished = spans.get_finished_spans()
    assert finished
    text = _all_attribute_text(finished)
    assert SECRET_TOKEN not in text
    assert "abc123secret" not in text
    server = next(s for s in finished if s.attributes.get("http.route"))
    assert server.attributes["swarmforge.request_id"] == response.headers["x-request-id"]
    durations = _metric_points(reader, "http.server.request.duration")
    assert any(p.attributes.get("http.route") == "/v1/webhooks/trigger/{token}" for p in durations)


def test_temporal_interceptor_only_with_tracing(otel):
    interceptors = telemetry.temporal_interceptors()
    assert len(interceptors) == 1


def test_nothing_is_on_without_an_endpoint(monkeypatch):
    for name in (
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
        "SWARMFORGE_TEMPORAL_METRICS_BIND",
    ):
        monkeypatch.delenv(name, raising=False)
    assert not telemetry.telemetry_enabled()
    assert telemetry.temporal_runtime() is None
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://tempo:4318/v1/traces")
    assert telemetry.signal_enabled("traces")
    assert not telemetry.signal_enabled("metrics")
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    assert not telemetry.telemetry_enabled()


def test_scrub_path():
    assert telemetry.scrub_path(f"/v1/webhooks/trigger/{SECRET_TOKEN}") == (
        "/v1/webhooks/trigger/{token}"
    )
    assert telemetry.scrub_path("/v1/runs/123") == "/v1/runs/123"


def test_bounded_labels_cap_user_chosen_values():
    kind = "test-kind"
    values = {m.bounded(kind, f"model-{i}") for i in range(150)}
    assert "other" in values
    assert len(values) == 101
    assert m.bounded(kind, "model-1") == "model-1"
    assert m.provider_label("anthropic/claude") == "anthropic"
    assert m.provider_label("gpt") == "default"
