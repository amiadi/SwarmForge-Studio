"""HTTP client factories for the integration providers.

Every outbound call a provider makes goes through these two functions,
so tests can swap in an `httpx.MockTransport` in one place instead of
patching each provider.
"""

import httpx

DEFAULT_TIMEOUT = 30.0


def async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)


def sync_client() -> httpx.Client:
    return httpx.Client(timeout=DEFAULT_TIMEOUT)
