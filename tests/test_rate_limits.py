import pytest

from app.api import ratelimit
from app.api.config import Settings
from app.api.ratelimit import TokenBucketLimiter


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_bucket_allows_a_burst_up_to_the_limit_then_refills():
    clock = _FakeClock()
    limiter = TokenBucketLimiter(clock=clock)

    assert all(limiter.check("k", per_minute=3) is None for _ in range(3))
    retry_after = limiter.check("k", per_minute=3)
    assert retry_after == pytest.approx(20.0)  # one token every 20s at 3/min

    clock.now += 20
    assert limiter.check("k", per_minute=3) is None
    assert limiter.check("k", per_minute=3) is not None


def test_keys_are_counted_separately():
    limiter = TokenBucketLimiter(clock=_FakeClock())
    assert limiter.check("a", per_minute=1) is None
    assert limiter.check("a", per_minute=1) is not None
    assert limiter.check("b", per_minute=1) is None


def test_zero_limit_means_unlimited():
    limiter = TokenBucketLimiter(clock=_FakeClock())
    assert all(limiter.check("k", per_minute=0) is None for _ in range(1000))


def test_idle_buckets_are_forgotten_once_many_keys_are_tracked(monkeypatch):
    clock = _FakeClock()
    limiter = TokenBucketLimiter(clock=clock)
    monkeypatch.setattr(ratelimit, "_MAX_TRACKED_KEYS", 3)
    for key in ("a", "b", "c"):
        limiter.check(key, per_minute=60)
    clock.now += 60  # every bucket has refilled
    limiter.check("d", per_minute=60)
    assert set(limiter._buckets) == {"d"}


@pytest.fixture
def small_limits(monkeypatch):
    monkeypatch.setattr(
        ratelimit,
        "get_settings",
        lambda: Settings(api_rate_limit_per_minute=2, webhook_rate_limit_per_minute=2),
    )


async def test_api_requests_are_limited_per_org(api_client, make_token, small_limits):
    assert (await api_client.get("/v1/me")).status_code == 200
    assert (await api_client.get("/v1/swarms")).status_code == 200

    limited = await api_client.get("/v1/me")
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1

    other_org = {"Authorization": f"Bearer {make_token(org_id='org-other')}"}
    assert (await api_client.get("/v1/me", headers=other_org)).status_code == 200


async def test_unauthenticated_requests_still_get_401_not_429(api_client, small_limits):
    for _ in range(3):
        resp = await api_client.get("/v1/swarms", headers={"Authorization": ""})
        assert resp.status_code == 401


async def test_webhook_requests_are_limited_per_endpoint(api_client, small_limits):
    for _ in range(2):
        resp = await api_client.post("/v1/webhooks/trigger/not-a-real-token", json={"task": "x"})
        assert resp.status_code == 404

    limited = await api_client.post("/v1/webhooks/trigger/not-a-real-token", json={"task": "x"})
    assert limited.status_code == 429

    other = await api_client.post("/v1/webhooks/trigger/another-token", json={"task": "x"})
    assert other.status_code == 404


async def test_healthz_is_never_rate_limited(api_client, small_limits):
    for _ in range(5):
        assert (await api_client.get("/healthz")).status_code == 200
