"""Sorting activity failures into "retry it" and "don't bother".

Temporal retries a failed activity according to its `RetryPolicy` (see
`app/durable/workflows.py`). That's the right call for a transient
failure — a provider's 429, a 5xx, a timeout, a dropped connection — but
a waste of time (and, on a paid key, money) for one that will fail the
same way every time: an invalid or revoked API key, a model name the
provider doesn't know, a request the provider rejects as malformed, a
missing credential field, or a tool/router name nobody registered. Also a
write to another service that an earlier attempt started and never
confirmed (`WriteOutcomeUnknown`): retrying it could send it twice. And a
turn that used up its swarm's time (`TurnTimedOut`): it would again.

`classify_activity_error` turns the second kind into a non-retryable
`ApplicationError`, so the workflow sees the failure on the first attempt
instead of after the whole retry budget. Anything it doesn't recognize
is left alone and retried as before — an unknown failure is treated as
possibly transient, never silently given up on.
"""

from temporalio.exceptions import ApplicationError

from app.agents.turn import MaxToolRoundsExceeded, TurnTimedOut, WriteOutcomeUnknown
from app.security.tool_policy import ToolPolicyViolation

PERMANENT_ERROR_TYPE = "PermanentActivityError"

# HTTP statuses that mean "this exact request will never succeed":
# bad request, unauthorized, forbidden, not found, unprocessable. 408
# (timeout), 409, 429 (rate limited) and every 5xx are transient.
PERMANENT_HTTP_STATUSES = frozenset({400, 401, 403, 404, 422})


def _http_status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def is_permanent_error(exc: BaseException) -> bool:
    if isinstance(exc, ApplicationError):
        return exc.non_retryable
    if isinstance(
        exc, MaxToolRoundsExceeded | ToolPolicyViolation | TurnTimedOut | WriteOutcomeUnknown
    ):
        return True
    status = _http_status(exc)
    if status is not None:
        return status in PERMANENT_HTTP_STATUSES
    # Raised by our own code for bad input/configuration: a missing
    # credential field, the wrong credential type for a provider, an
    # unregistered tool or router name. None of these change on retry.
    return isinstance(exc, ValueError | TypeError | LookupError)


def classify_activity_error(exc: Exception) -> Exception:
    """Returns the exception an activity should raise for `exc`: a
    non-retryable `ApplicationError` wrapping it if it's permanent,
    otherwise `exc` itself, unchanged, for Temporal to retry.
    """
    if isinstance(exc, ApplicationError) or not is_permanent_error(exc):
        return exc
    return ApplicationError(
        f"{type(exc).__name__}: {exc}", type=PERMANENT_ERROR_TYPE, non_retryable=True
    )
