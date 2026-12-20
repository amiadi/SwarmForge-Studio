"""Tests for app/api/routers/admin_system.py: the system area's
statistics, organizations, versions and addresses."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.admin.common import UpstreamError
from app.api.models import Run, RunStatus, RunUsage, Schedule, SwarmDefinition
from app.api.routers import admin as admin_router
from app.api.routers import admin_system
from app.api.routers import web as web_router
from tests.conftest import DEFAULT_TEST_ORG


@pytest.fixture(autouse=True)
def _as_system_admin(api_client, make_token):
    api_client.headers["Authorization"] = (
        f"Bearer {make_token(roles=('admin', 'system_admin'), user_id='u-root')}"
    )


class FakeZitadel:
    def __init__(self) -> None:
        self.broken = False

    async def organizations(self, limit=1000):
        if self.broken:
            raise UpstreamError("Zitadel", 0, "can't be reached: ConnectError")
        return [
            {
                "id": "quiet",
                "name": "Quiet Co",
                "state": "active",
                "domain": None,
                "created_at": "2026-12-01T00:00:00Z",
            },
            {
                "id": DEFAULT_TEST_ORG,
                "name": "Acme",
                "state": "active",
                "domain": "acme.example",
                "created_at": "2026-12-02T00:00:00Z",
            },
            {
                "id": "idle",
                "name": "Idle Ltd",
                "state": "inactive",
                "domain": None,
                "created_at": "2026-12-03T00:00:00Z",
            },
        ]

    async def user_count(self):
        return 42

    async def instance(self):
        return {
            "version": "v4.22.0",
            "domains": [{"domain": "auth.sf.internal", "primary": True, "generated": False}],
        }


class FakeTemporal:
    async def server_version(self):
        return "1.29.7"


class FakeGrafana:
    async def health(self):
        return {"grafana": "ok", "version": "13.3.2", "datasources": {}}


@pytest.fixture
def tools(monkeypatch):
    zitadel = FakeZitadel()
    monkeypatch.setattr(admin_router, "zitadel_admin", lambda: zitadel)
    monkeypatch.setattr(admin_router, "grafana_admin", lambda: FakeGrafana())

    async def connect():
        return FakeTemporal()

    monkeypatch.setattr(admin_router, "temporal_admin", connect)
    monkeypatch.setenv("SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH", "/run/secrets/admin.pat")
    monkeypatch.setenv("SWARMFORGE_PLATFORM_ORG_ID", DEFAULT_TEST_ORG)
    monkeypatch.setenv("SWARMFORGE_GRAFANA_API_URL", "http://grafana:3000")
    monkeypatch.setenv("SWARMFORGE_GRAFANA_TOKEN_PATH", "/run/secrets/grafana.token")
    return zitadel


async def _seed(factory):
    now = datetime.now(timezone.utc)
    async with factory() as session:
        swarm = SwarmDefinition(
            org_id=DEFAULT_TEST_ORG, name="s", agents=[], created_at=now, updated_at=now
        )
        mine = SwarmDefinition(
            org_id="personal:u-9", name="p", agents=[], created_at=now, updated_at=now
        )
        session.add_all([swarm, mine])
        await session.flush()
        session.add(
            Schedule(
                org_id=DEFAULT_TEST_ORG,
                swarm_id=swarm.id,
                name="daily",
                task="t",
                spec={},
                timezone="UTC",
                enabled=True,
                created_at=now,
                updated_at=now,
            )
        )
        runs = [
            ("r1", DEFAULT_TEST_ORG, RunStatus.succeeded, now),
            ("r2", DEFAULT_TEST_ORG, RunStatus.failed, now),
            ("r3", DEFAULT_TEST_ORG, RunStatus.running, now),
            ("r4", "personal:u-9", RunStatus.succeeded, now - timedelta(days=1)),
            ("old", DEFAULT_TEST_ORG, RunStatus.failed, now - timedelta(days=40)),
        ]
        for run_id, org, status, at in runs:
            session.add(
                Run(
                    id=run_id,
                    org_id=org,
                    swarm_id=swarm.id if org == DEFAULT_TEST_ORG else mine.id,
                    task="t",
                    status=status,
                    created_at=at,
                    updated_at=at,
                )
            )
        await session.flush()
        for run_id, org, model, tokens_in, tokens_out, cost in (
            ("r1", DEFAULT_TEST_ORG, "gpt-x", 100, 50, 0.01),
            ("r2", DEFAULT_TEST_ORG, "gpt-x", 10, 5, 0.001),
            ("r4", "personal:u-9", "ollama/llama3.2", 1000, 200, 0.0),
        ):
            session.add(
                RunUsage(
                    run_id=run_id,
                    org_id=org,
                    agent="a",
                    step=1,
                    attempt=1,
                    model=model,
                    input_tokens=tokens_in,
                    output_tokens=tokens_out,
                    cost_usd=cost,
                    created_at=now,
                )
            )
        await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", ["/v1/admin/stats", "/v1/admin/orgs", "/v1/admin/versions", "/v1/admin/deployment"]
)
async def test_an_org_admin_is_refused(api_client, make_token, path):
    token = make_token(roles=("admin",))
    resp = await api_client.get(path, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_stats_count_the_whole_deployment(api_client, tools, sqlite_session_factory):
    await _seed(sqlite_session_factory)

    resp = await api_client.get("/v1/admin/stats?days=7")
    assert resp.status_code == 200
    body = resp.json()

    assert body["totals"] == {
        "organizations": 3,
        "users": 42,
        "personal_spaces": 1,
        "swarms": 2,
        "schedules_enabled": 1,
        "runs_active": 1,
    }
    window = body["window"]
    # The 40-day-old run is outside the window.
    assert (window["runs"], window["succeeded"], window["failed"]) == (4, 2, 1)
    assert window["active_spaces"] == 2
    assert window["model_calls"] == 3
    assert window["input_tokens"] == 1110 and window["output_tokens"] == 255
    assert window["cost_usd"] == pytest.approx(0.011)
    assert len(body["daily"]) == 7
    assert sum(d["runs"] for d in body["daily"]) == 4
    assert body["daily"][-1]["runs"] == 3

    acme = next(s for s in body["top_spaces"] if s["org_id"] == DEFAULT_TEST_ORG)
    assert acme == {
        "org_id": DEFAULT_TEST_ORG,
        "name": "Acme",
        "personal": False,
        "runs": 3,
        "failed": 1,
        "tokens": 165,
        "cost_usd": pytest.approx(0.011),
    }
    assert body["top_models"][0]["model"] == "ollama/llama3.2"
    assert body["identity_note"] is None


@pytest.mark.asyncio
async def test_stats_work_without_zitadel(api_client, sqlite_session_factory):
    await _seed(sqlite_session_factory)
    body = (await api_client.get("/v1/admin/stats")).json()
    assert body["totals"]["organizations"] is None
    assert body["totals"]["users"] is None
    assert "settings account" in body["identity_note"]
    assert body["window"]["runs"] == 4


@pytest.mark.asyncio
async def test_stats_say_why_zitadel_is_missing(api_client, tools, sqlite_session_factory):
    tools.broken = True
    body = (await api_client.get("/v1/admin/stats")).json()
    assert body["totals"]["organizations"] is None
    assert "can't be reached" in body["identity_note"]


@pytest.mark.asyncio
async def test_stats_refuse_an_unknown_time_zone(api_client):
    resp = await api_client.get("/v1/admin/stats?tz=Mars/Base")
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_orgs_join_zitadel_with_use(api_client, tools, sqlite_session_factory):
    await _seed(sqlite_session_factory)
    body = (await api_client.get("/v1/admin/orgs")).json()
    assert body["names_available"] is True
    orgs = body["organizations"]
    # The platform org first, then by use; personal spaces aren't orgs.
    assert [o["id"] for o in orgs] == [DEFAULT_TEST_ORG, "idle", "quiet"]
    assert orgs[0]["platform"] is True
    acme = orgs[0]
    assert acme["name"] == "Acme" and acme["domain"] == "acme.example"
    assert (acme["swarms"], acme["schedules_enabled"]) == (1, 1)
    assert (acme["runs_30d"], acme["failed_30d"], acme["tokens_30d"]) == (3, 1, 165)
    assert acme["last_run_at"] is not None
    assert orgs[1]["state"] == "inactive" and orgs[1]["runs_30d"] == 0


@pytest.mark.asyncio
async def test_orgs_without_zitadel_still_list_what_has_data(api_client, sqlite_session_factory):
    await _seed(sqlite_session_factory)
    body = (await api_client.get("/v1/admin/orgs")).json()
    assert body["names_available"] is False
    assert [o["id"] for o in body["organizations"]] == [DEFAULT_TEST_ORG]
    assert body["organizations"][0]["name"] is None


@pytest.mark.asyncio
async def test_versions_compare_with_this_release(api_client, tools):
    body = (await api_client.get("/v1/admin/versions")).json()
    parts = {c["name"]: c for c in body["components"]}
    assert set(parts) == {"swarmforge", "postgres", "temporal", "zitadel", "grafana"}
    assert parts["temporal"] == {
        "name": "temporal",
        "installed": "1.29.7",
        "pinned": "1.29.7",
        "matches": True,
        "detail": None,
    }
    assert parts["zitadel"]["matches"] is True
    assert parts["grafana"]["installed"] == "13.3.2"
    assert parts["grafana"]["matches"] is False
    assert parts["postgres"]["installed"].startswith("sqlite ")
    assert parts["swarmforge"]["installed"]


@pytest.mark.asyncio
async def test_versions_say_what_is_missing(api_client):
    body = (await api_client.get("/v1/admin/versions")).json()
    parts = {c["name"]: c for c in body["components"]}
    assert parts["zitadel"]["installed"] is None
    assert "settings account" in parts["zitadel"]["detail"]
    assert parts["grafana"]["matches"] is None


def test_pins_come_from_the_chart():
    pins = admin_system.pinned_versions()
    assert pins["zitadel"].startswith("v")
    assert set(pins) == {"postgres", "temporal", "zitadel", "grafana"}


def test_pins_match_the_compose_files():
    root = Path(admin_system.__file__).resolve().parents[3]
    pins = admin_system.pinned_versions()
    prod = (root / "deploy/compose/docker-compose.prod.yml").read_text()
    assert f"zitadel:{pins['zitadel']}" in prod
    assert f"temporalio/server:{pins['temporal']}" in prod
    observability = (root / "deploy/compose/docker-compose.observability.yml").read_text()
    assert f"grafana/grafana:{pins['grafana']}" in observability


def test_same_version():
    assert admin_system._same("15.20 (Debian 15.20-1.pgdg120+1)", "15.20")
    assert admin_system._same("v4.22.0", "v4.22.0")
    assert admin_system._same("1.29.7", "1.29.8") is False
    assert admin_system._same(None, "1") is None


@pytest.mark.asyncio
async def test_deployment_lists_addresses_and_consoles(api_client, tools):
    body = (await api_client.get("/v1/admin/deployment")).json()
    assert body["zitadel_domains"] == [
        {"domain": "auth.sf.internal", "primary": True, "generated": False}
    ]
    assert body["trusted_issuers"]
    assert body["consoles"]["zitadel"].endswith("/ui/console")
    assert body["can_add_domain_live"] is False


@pytest.mark.asyncio
async def test_old_deployment_page_sends_the_browser_to_the_system_area(
    api_client, monkeypatch, tmp_path
):
    monkeypatch.setattr(web_router, "_dist", lambda: tmp_path)
    resp = await api_client.get("/admin/deployment")
    assert resp.status_code == 307
    assert resp.headers["location"] == "/app/system/deployment"

    classic = await api_client.get("/admin/deployment?classic=1")
    assert classic.status_code == 200
    assert "/v1/deployment/settings" in classic.text


@pytest.mark.asyncio
async def test_stats_on_postgres_count_days_in_the_asked_time_zone(api_client, monkeypatch):
    """The day buckets use Postgres's own time zone conversion, which
    SQLite doesn't have; CI runs this against its Postgres service."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.api import db
    from app.api.db import Base
    from tests.test_api_postgres_integration import DATABASE_URL, _postgres_reachable

    if not await _postgres_reachable():
        pytest.skip(f"no Postgres reachable at {DATABASE_URL}")
    engine = create_async_engine(DATABASE_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    previous = (db._session_factory, db._engine)
    db._session_factory, db._engine = factory, engine
    try:
        await _seed(factory)
        body = (await api_client.get("/v1/admin/stats?days=3&tz=Asia/Jerusalem")).json()
        assert body["timezone"] == "Asia/Jerusalem"
        assert len(body["daily"]) == 3
        assert body["window"]["runs"] == 4
        assert sum(d["runs"] for d in body["daily"]) == 4
        assert sum(d["tokens"] for d in body["daily"]) == 1365
        versions = (await api_client.get("/v1/admin/versions")).json()
        postgres = next(c for c in versions["components"] if c["name"] == "postgres")
        assert postgres["installed"][0].isdigit()
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()
        db._session_factory, db._engine = previous

    # The old page's own sign-in comes back here with a code: it stays.
    callback = await api_client.get("/admin/deployment?code=abc&state=x")
    assert callback.status_code == 200


class FakeSmtp:
    def __init__(self, fail_send: bool = False) -> None:
        self.sent: list = []
        self.fail_send = fail_send
        self.quit_called = False

    def send_message(self, message, from_addr, to_addrs):
        if self.fail_send:
            import smtplib

            raise smtplib.SMTPRecipientsRefused({to_addrs[0]: (550, b"no")})
        self.sent.append((message["Subject"], from_addr, to_addrs))

    def quit(self):
        self.quit_called = True


@pytest.mark.asyncio
async def test_mail_check_signs_in_and_sends_a_test(
    api_client, monkeypatch, sqlite_session_factory
):
    from sqlalchemy import select

    from app.api.routers.admin_system import mail_tools
    from app.security.models import AuditEvent

    seen = {}
    smtp = FakeSmtp()

    def connect(settings):
        seen["settings"] = settings
        return smtp

    monkeypatch.setattr(mail_tools, "smtp_connect", connect)
    resp = await api_client.post(
        "/v1/admin/mail/check",
        json={"gmail": "bot@gmail.com", "password": "abcd efgh ijkl mnop", "send_to": "me@x.co"},
    )
    assert resp.json() == {"ok": True, "sent": True, "error": None}
    settings = seen["settings"]
    assert (settings.smtp_host, settings.smtp_port, settings.smtp_security) == (
        "smtp.gmail.com",
        465,
        "tls",
    )
    assert settings.password == "abcdefghijklmnop"
    assert smtp.sent == [("SwarmForge Studio: test email", "bot@gmail.com", ["me@x.co"])]
    assert smtp.quit_called

    async with sqlite_session_factory() as session:
        (event,) = (
            await session.scalars(select(AuditEvent).where(AuditEvent.action == "admin.mail.check"))
        ).all()
    assert "abcd" not in str(event.details)

    # Without send_to: sign in only.
    smtp.sent.clear()
    resp = await api_client.post(
        "/v1/admin/mail/check",
        json={
            "host": "smtp.office365.com:587",
            "user": "a@b.co",
            "password": "p",
            "sender_address": "a@b.co",
        },
    )
    assert resp.json() == {"ok": True, "sent": False, "error": None}
    assert seen["settings"].smtp_security == "starttls"
    assert smtp.sent == []


@pytest.mark.asyncio
async def test_mail_check_says_what_failed(api_client, monkeypatch):
    import smtplib

    from app.api.routers.admin_system import mail_tools

    def refuse(settings):
        raise smtplib.SMTPAuthenticationError(535, b"bad")

    monkeypatch.setattr(mail_tools, "smtp_connect", refuse)
    resp = await api_client.post(
        "/v1/admin/mail/check", json={"gmail": "bot@gmail.com", "password": "nope"}
    )
    assert resp.json() == {
        "ok": False,
        "sent": False,
        "error": "the server refused the user name or password",
    }

    monkeypatch.setattr(mail_tools, "smtp_connect", lambda s: FakeSmtp(fail_send=True))
    resp = await api_client.post(
        "/v1/admin/mail/check",
        json={"gmail": "bot@gmail.com", "password": "x", "send_to": "me@x.co"},
    )
    assert resp.json()["ok"] is False and resp.json()["sent"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"host": "db.internal:5432", "sender_address": "a@b.co"},
        {"host": "smtp.x.co:587", "user": "a@b.co", "sender_address": "a@b.co"},
    ],
)
async def test_mail_check_refuses_other_ports_and_a_missing_password(api_client, body):
    resp = await api_client.post("/v1/admin/mail/check", json=body)
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_mail_check_is_for_system_admins(api_client, make_token):
    token = make_token(roles=("admin",))
    resp = await api_client.post(
        "/v1/admin/mail/check",
        json={"gmail": "bot@gmail.com", "password": "x"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403
