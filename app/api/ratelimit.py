"""Per-org and per-webhook request rate limits for the API.

A token bucket per key: each key may burst up to its per-minute limit,
then refills at that rate. Two kinds of key:
- every authenticated `/v1/*` call is counted against the caller's
  **org** (`SWARMFORGE_API_RATE_LIMIT_PER_MINUTE`), so one busy org —
  including the one that runs on the platform's own provider keys —
  can't starve the others or run up the bill;
- every inbound webhook call (`/v1/webhooks/...`) is counted against the
  **endpoint** it hit (`SWARMFORGE_WEBHOOK_RATE_LIMIT_PER_MINUTE`): one
  trigger token or one GitHub/Slack connection. These callers aren't
  logged in, and a flood into one endpoint shouldn't start an unbounded
  number of runs.

A request over its limit gets `429 Too Many Requests` with a
`Retry-After` header (seconds). Setting a limit to 0 turns it off.

The buckets live in this process's memory: simple, no extra service,
and enough for a single API instance. With several replicas or uvicorn
workers each one counts on its own, so the effective limit is the
configured one times the number of processes; a shared store (Postgres
or Redis) is the step up if that ever matters.
"""

import hashlib
import math
import time
from collections.abc import Callable

from fastapi import Depends, HTTPException, Request

from app.api.auth import AuthContext, get_current_user
from app.api.config import get_settings
from app.observability.metrics import RATE_LIMITED

_MAX_TRACKED_KEYS = 10_000


class TokenBucketLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        # key -> (tokens left, when they were last topped up)
        self._buckets: dict[str, tuple[float, float]] = {}

    def check(self, key: str, per_minute: int) -> float | None:
        """Takes one token from `key`'s bucket. Returns None if the
        request may go ahead, or how many seconds to wait if it may not.
        """
        if per_minute <= 0:
            return None
        now = self._clock()
        rate = per_minute / 60.0
        tokens, last = self._buckets.get(key, (float(per_minute), now))
        tokens = min(float(per_minute), tokens + (now - last) * rate)
        if tokens < 1.0:
            self._buckets[key] = (tokens, now)
            return (1.0 - tokens) / rate
        self._buckets[key] = (tokens - 1.0, now)
        if len(self._buckets) > _MAX_TRACKED_KEYS:
            self._forget_idle(now, rate, per_minute)
        return None

    def _forget_idle(self, now: float, rate: float, per_minute: int) -> None:
        # A bucket that would be full again by now carries no state worth
        # keeping; dropping it bounds memory under many distinct keys.
        for key, (tokens, last) in list(self._buckets.items()):
            if tokens + (now - last) * rate >= per_minute:
                del self._buckets[key]

    def reset(self) -> None:
        self._buckets.clear()


limiter = TokenBucketLimiter()


def _enforce(key: str, per_minute: int) -> None:
    retry_after = limiter.check(key, per_minute)
    if retry_after is not None:
        RATE_LIMITED.add(1, {"limit": key.split(":", 1)[0]})
        raise HTTPException(
            status_code=429,
            detail="rate limit exceeded; slow down and retry later",
            headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
        )


async def limit_api_requests(user: AuthContext = Depends(get_current_user)) -> None:
    """Router-level dependency for every authenticated `/v1/*` route.
    `get_current_user` is cached per request by FastAPI, so this adds no
    second token check.
    """
    _enforce(f"org:{user.org_id}", get_settings().api_rate_limit_per_minute)


async def limit_webhook_requests(request: Request) -> None:
    """Router-level dependency for the inbound webhook routes. The key is
    a hash of the request path, so a raw trigger token (which is part of
    the path) is never kept in memory as-is.
    """
    path_hash = hashlib.sha256(request.url.path.encode()).hexdigest()
    _enforce(f"webhook:{path_hash}", get_settings().webhook_rate_limit_per_minute)
