import httpx
import litellm
import pytest
from temporalio.exceptions import ApplicationError

from app.agents.turn import MaxToolRoundsExceeded
from app.durable.errors import (
    PERMANENT_ERROR_TYPE,
    classify_activity_error,
    is_permanent_error,
)


def _litellm_error(cls, status: int):
    response = httpx.Response(status, request=httpx.Request("POST", "https://example.test"))
    return cls(message="boom", llm_provider="openai", model="gpt-x", response=response)


def _http_status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError("boom", request=request, response=response)


@pytest.mark.parametrize(
    "exc",
    [
        _litellm_error(litellm.AuthenticationError, 401),
        _litellm_error(litellm.PermissionDeniedError, 403),
        _litellm_error(litellm.NotFoundError, 404),
        _litellm_error(litellm.BadRequestError, 400),
        _http_status_error(401),
        _http_status_error(400),
        ValueError("api_key is required"),
        TypeError("wrong credential type"),
        KeyError("no-such-tool"),
        MaxToolRoundsExceeded("too many rounds"),
    ],
)
def test_permanent_errors(exc):
    assert is_permanent_error(exc)
    classified = classify_activity_error(exc)
    assert isinstance(classified, ApplicationError)
    assert classified.non_retryable is True
    assert classified.type == PERMANENT_ERROR_TYPE


@pytest.mark.parametrize(
    "exc",
    [
        _litellm_error(litellm.RateLimitError, 429),
        _litellm_error(litellm.InternalServerError, 500),
        litellm.Timeout(message="timed out", model="gpt-x", llm_provider="openai"),
        _http_status_error(429),
        _http_status_error(503),
        httpx.ConnectError("connection refused"),
        RuntimeError("ChatGPT plan-usage stream ended without response.completed"),
    ],
)
def test_transient_errors_are_left_to_retry(exc):
    assert not is_permanent_error(exc)
    assert classify_activity_error(exc) is exc


def test_existing_application_error_passes_through_unchanged():
    exc = ApplicationError("already decided", non_retryable=False)
    assert classify_activity_error(exc) is exc
