from unittest.mock import MagicMock

import jwt
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import auth, db, ratelimit, secrets
from app.api.config import Settings, get_settings
from app.api.db import Base
from app.api.main import app

_RESOURCE_OWNER_CLAIM = "urn:zitadel:iam:user:resourceowner:id"
_PROJECT_ROLES_CLAIM = "urn:zitadel:iam:org:project:roles"

DEFAULT_TEST_ORG = "org-test"


@pytest.fixture(autouse=True)
def _configured_secrets_key(monkeypatch):
    """Every test gets a working SWARMFORGE_SECRETS_KEY by default, so
    app.api.secrets works out of the box wherever a test touches a
    connector credential — individual tests override `get_settings`
    further (e.g. for org/platform-key behavior) without needing to
    re-supply this. `_fernet()` is an argument-less lru_cache, so it's
    cleared before and after every test regardless of file, or a stale
    Fernet instance from one test's key would leak into the next.
    """
    monkeypatch.setattr(
        secrets, "get_settings", lambda: Settings(secrets_key=Fernet.generate_key().decode())
    )
    secrets._fernet.cache_clear()
    yield
    secrets._fernet.cache_clear()


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """The rate limiter is process-wide state; without a reset, requests
    from earlier tests would count toward later ones' limits.
    """
    ratelimit.limiter.reset()
    yield
    ratelimit.limiter.reset()


@pytest.fixture(autouse=True)
def _no_admin_integration_apps():
    """What a system admin set for the integration apps is kept per
    process; start each test without it."""
    from app.api import alert_mail
    from app.integrations.config import forget_integration_apps

    forget_integration_apps()
    alert_mail.forget()
    yield
    forget_integration_apps()
    alert_mail.forget()


@pytest_asyncio.fixture
async def sqlite_session_factory():
    """An isolated in-memory SQLite database per test, wired up as the
    API's session factory. Fast, no external service required — this is
    for the API layer's own logic (routing, validation, status mapping),
    not for exercising Postgres-specific behavior.
    """
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    db._session_factory = factory
    db._engine = engine
    try:
        yield factory
    finally:
        await engine.dispose()
        db._session_factory = None
        db._engine = None


@pytest.fixture(scope="session")
def _rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def make_token(_rsa_key, monkeypatch):
    """Mints a real, RS256-signed JWT with Zitadel's org/role claim
    shape, and makes `app.api.auth` verify it against this key instead of
    fetching a real JWKS — the same signature-verification and
    claims-parsing code path as a real Zitadel token, without a live
    Zitadel instance.
    """
    fake_client = MagicMock()
    fake_client.get_signing_key_from_jwt.return_value = MagicMock(key=_rsa_key.public_key())
    monkeypatch.setattr(auth, "_jwks_client_for", lambda jwks_url, host_header: fake_client)

    def _make(
        org_id: str = DEFAULT_TEST_ORG,
        roles: tuple[str, ...] = ("admin",),
        user_id: str = "user-test",
    ) -> str:
        claims = {
            "sub": user_id,
            "iss": get_settings().zitadel_issuer,
            _RESOURCE_OWNER_CLAIM: org_id,
            _PROJECT_ROLES_CLAIM: {role: {org_id: "Test Org"} for role in roles},
        }
        return jwt.encode(claims, _rsa_key, algorithm="RS256")

    return _make


@pytest_asyncio.fixture
async def api_client(sqlite_session_factory, make_token):
    """An httpx client for the API, pre-authenticated as an admin in
    `DEFAULT_TEST_ORG` by default — most tests care about routing/business
    logic, not auth itself (that's tests/test_api_auth.py's job). A test
    that does care passes its own `headers={"Authorization": ...}` on the
    individual request, which overrides this default.
    """
    transport = ASGITransport(app=app)
    default_token = make_token()
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": f"Bearer {default_token}"},
    ) as client:
        yield client
