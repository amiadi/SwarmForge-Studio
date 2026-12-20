"""Tests for app/api/routers/admin.py (`/v1/admin/*`)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.admin.common import AdminConflict, AdminNotConfigured, UpstreamError
from app.admin.zitadel import SyncResult, SystemAdmin
from app.api.models import Run, RunStatus, SwarmDefinition
from app.api.routers import admin as admin_router
from app.security.models import AuditEvent
from tests.conftest import DEFAULT_TEST_ORG


@pytest.fixture(autouse=True)
def _as_system_admin(api_client, make_token):
    api_client.headers["Authorization"] = (
        f"Bearer {make_token(roles=('admin', 'system_admin'), user_id='u-root')}"
    )


class FakeZitadelAdmin:
    def __init__(self) -> None:
        self.login = {
            "password_login": True,
            "self_registration": False,
            "external_login": False,
            "mfa_required": False,
            "hide_password_reset": False,
            "passkeys": False,
        }
        self.admins = [
            SystemAdmin("u-root", "root@example.com", None, None, "active", True),
        ]
        self.mail_set = None

    async def login_policy(self):
        return dict(self.login)

    async def update_login_policy(self, changes):
        if changes.get("password_login") is False:
            raise AdminConflict("would leave no way to sign in")
        self.login.update(changes)
        return dict(self.login)

    async def identity_providers(self):
        return []

    async def add_identity_provider(self, kind, name, client_id, client_secret, **kw):
        self.added = (kind, name, client_id, client_secret, kw)
        return "idp-1"

    async def system_admins(self):
        return list(self.admins)

    async def grant_system_admin(self, *, user_id=None, email=None):
        return "u-new", True

    async def revoke_system_admin(self, user_id):
        return self.admins[0]

    async def sync_system_admins(self):
        return SyncResult(added=["u-x"], removed=[])

    async def mail(self):
        return None

    async def set_mail(self, mail):
        self.mail_set = mail
        return {
            "id": "smtp-1",
            "active": True,
            "host": mail.host,
            "user": mail.user,
            "sender_address": mail.sender_address,
            "sender_name": mail.sender_name,
            "reply_to": mail.reply_to,
            "tls": mail.tls,
        }

    async def test_mail(self, to):
        return False

    async def ready(self):
        return True

    async def token_works(self, kind):
        return None if kind == "admin" else True


class FakeTemporalAdmin:
    namespace = "default"

    def __init__(self) -> None:
        self.terminated: list[tuple[str, str]] = []
        self.listed: list[dict] = []
        self.resets: list[tuple[str, int, str]] = []
        self.activity_calls: list[tuple[str, str, str]] = []
        self.triggered: list[str] = []

    async def overview(self, task_queue):
        return {
            "healthy": True,
            "namespace": "default",
            "namespace_state": "registered",
            "retention_days": 3.0,
            "task_queue": task_queue,
            "workers": {"workflow": [], "activity": []},
            "running_workflows": 1,
            "failed_last_day": 0,
        }

    async def list_workflows(self, status, limit, page_token, **filters):
        self.listed.append({"status": status, **filters})
        return [
            {
                "workflow_id": "swarmforge-run-r1-abc",
                "run_id": "t1",
                "type": "SwarmWorkflow",
                "status": "running",
                "task_queue": "swarmforge-swarm",
                "started_at": None,
                "closed_at": None,
                "history_length": 5,
            },
            {
                "workflow_id": "someone-elses",
                "run_id": "t2",
                "type": "Other",
                "status": "completed",
                "task_queue": "q",
                "started_at": None,
                "closed_at": None,
                "history_length": 2,
            },
        ], "next"

    async def terminate(self, workflow_id, reason):
        self.terminated.append((workflow_id, reason))

    async def reset_points(self, workflow_id):
        return [
            {"number": 2, "event_id": 14, "time": None, "steps": ["call_model"]},
            {"number": 1, "event_id": 4, "time": None, "steps": []},
        ]

    async def reset(self, workflow_id, event_id, reason):
        if event_id not in (4, 14):
            raise ValueError("that isn't one of this workflow's reset points")
        self.resets.append((workflow_id, event_id, reason))
        return "new-run"

    async def activity(self, workflow_id, activity_id, action):
        if activity_id == "old":
            raise UpstreamError("Temporal", 501, "this Temporal server doesn't allow it")
        self.activity_calls.append((workflow_id, activity_id, action))

    async def schedules(self):
        return [
            {
                "schedule_id": "swarmforge-schedule-sch1",
                "workflow_type": "ScheduledRunWorkflow",
                "paused": False,
                "note": None,
                "next_runs": ["2026-12-21T07:00:00+00:00"],
                "last_run_at": None,
            },
            {
                "schedule_id": "someone-elses",
                "workflow_type": None,
                "paused": True,
                "note": "off",
                "next_runs": [],
                "last_run_at": None,
            },
        ]

    async def trigger_schedule(self, schedule_id):
        self.triggered.append(schedule_id)


@pytest.fixture
def zitadel(monkeypatch):
    fake = FakeZitadelAdmin()
    monkeypatch.setattr(admin_router, "zitadel_admin", lambda: fake)
    monkeypatch.setenv("SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH", "/run/secrets/admin.pat")
    return fake


@pytest.fixture
def temporal(monkeypatch):
    fake = FakeTemporalAdmin()

    async def connect():
        return fake

    monkeypatch.setattr(admin_router, "temporal_admin", connect)
    return fake


async def _audit(factory, action):
    async with factory() as session:
        rows = await session.scalars(select(AuditEvent).where(AuditEvent.action == action))
        return rows.all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/v1/admin/overview"),
        ("get", "/v1/admin/identity"),
        ("get", "/v1/admin/system-admins"),
        ("get", "/v1/admin/mail"),
        ("get", "/v1/admin/monitoring"),
        ("get", "/v1/admin/workflows"),
        ("post", "/v1/admin/system-admins/sync"),
    ],
)
async def test_an_org_admin_is_refused(api_client, make_token, method, path):
    token = make_token(roles=("admin",))
    resp = await getattr(api_client, method)(path, headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_identity_says_when_the_settings_account_is_missing(api_client):
    resp = await api_client.get("/v1/admin/identity")
    assert resp.status_code == 200
    assert resp.json() == {"settings_configured": False, "login": None, "providers": None}


@pytest.mark.asyncio
async def test_system_admins_need_the_members_token(api_client, monkeypatch):
    monkeypatch.setenv("SWARMFORGE_PLATFORM_ORG_ID", DEFAULT_TEST_ORG)
    resp = await api_client.get("/v1/admin/system-admins")
    assert resp.status_code == 501
    assert "SWARMFORGE_ZITADEL_API_TOKEN_PATH" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_login_settings_change_is_audited(api_client, zitadel, sqlite_session_factory):
    resp = await api_client.patch("/v1/admin/identity/login", json={"mfa_required": True})
    assert resp.status_code == 200
    assert resp.json()["mfa_required"] is True

    refused = await api_client.patch("/v1/admin/identity/login", json={"password_login": False})
    assert refused.status_code == 409

    events = await _audit(sqlite_session_factory, "admin.identity.login_update")
    assert sorted(e.outcome for e in events) == ["denied", "success"]

    assert (await api_client.patch("/v1/admin/identity/login", json={})).status_code == 422
    unknown = await api_client.patch("/v1/admin/identity/login", json={"x": True})
    assert unknown.status_code == 422


@pytest.mark.asyncio
async def test_adding_a_provider_never_logs_its_secret(api_client, zitadel, sqlite_session_factory):
    resp = await api_client.post(
        "/v1/admin/identity/providers",
        json={"kind": "google", "client_id": "cid", "client_secret": "very-secret"},
    )
    assert resp.status_code == 201
    assert resp.json()["name"] == "Google"
    assert zitadel.added[3] == "very-secret"
    (event,) = await _audit(sqlite_session_factory, "admin.identity.provider_add")
    assert "very-secret" not in str(event.details)


@pytest.mark.asyncio
async def test_system_admins_grant_and_revoke(api_client, zitadel, sqlite_session_factory):
    listed = await api_client.get("/v1/admin/system-admins")
    assert listed.status_code == 200
    assert listed.json()[0]["tools_access"] is True

    granted = await api_client.post("/v1/admin/system-admins", json={"email": "new@example.com"})
    assert granted.status_code == 201
    assert granted.json() == {"user_id": "u-new", "changed": True}

    both = await api_client.post(
        "/v1/admin/system-admins", json={"email": "a@b.co", "user_id": "u-1"}
    )
    assert both.status_code == 422

    assert (await api_client.delete("/v1/admin/system-admins/u-new")).status_code == 204
    # Not yourself.
    myself = await api_client.delete("/v1/admin/system-admins/u-root")
    assert myself.status_code == 409
    events = await _audit(sqlite_session_factory, "admin.system_admin.revoke")
    assert sorted(e.outcome for e in events) == ["denied", "success"]

    synced = await api_client.post("/v1/admin/system-admins/sync")
    assert synced.json() == {"added": ["u-x"], "removed": []}


@pytest.mark.asyncio
async def test_gmail_mail_settings(api_client, zitadel, sqlite_session_factory):
    resp = await api_client.put(
        "/v1/admin/mail", json={"gmail": "team@gmail.com", "password": "abcd efgh ijkl mnop"}
    )
    assert resp.status_code == 200
    assert resp.json()["host"] == "smtp.gmail.com:465"
    assert zitadel.mail_set.password == "abcdefghijklmnop"
    assert zitadel.mail_set.user == zitadel.mail_set.sender_address == "team@gmail.com"
    (event,) = await _audit(sqlite_session_factory, "admin.mail.update")
    assert "abcd" not in str(event.details)

    bad = await api_client.put(
        "/v1/admin/mail", json={"host": "smtp.example.com", "sender_address": "a@b.co"}
    )
    assert bad.status_code == 422  # no port

    tested = await api_client.post("/v1/admin/mail/test", json={"to": "x@example.com"})
    assert tested.json()["sent"] is False


@pytest.mark.asyncio
async def test_monitoring_not_connected(api_client):
    resp = await api_client.get("/v1/admin/monitoring")
    assert resp.json() == {"configured": False, "health": None, "alerts": None, "recipients": None}


@pytest.mark.asyncio
async def test_recipients_validation(api_client):
    resp = await api_client.put(
        "/v1/admin/monitoring/recipients", json={"slack_webhook_url": "https://evil.example.com/"}
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_upstream_failures_are_502_and_audited(
    api_client, monkeypatch, sqlite_session_factory
):
    class Broken:
        async def set_recipients(self, *a, **kw):
            raise UpstreamError("Grafana", 0, "can't be reached: ConnectError")

    monkeypatch.setattr(admin_router, "grafana_admin", lambda: Broken())
    resp = await api_client.put(
        "/v1/admin/monitoring/recipients", json={"webhook_url": "https://hooks.example.com/x"}
    )
    assert resp.status_code == 502
    assert "Grafana" in resp.json()["detail"]
    (event,) = await _audit(sqlite_session_factory, "admin.monitoring.recipients_update")
    assert event.outcome == "failure"
    assert "hooks.example.com" not in str(event.details)


@pytest.mark.asyncio
async def test_workflows_show_the_org_of_each_run(api_client, temporal, sqlite_session_factory):
    now = datetime.now(timezone.utc)
    async with sqlite_session_factory() as session:
        swarm = SwarmDefinition(
            org_id=DEFAULT_TEST_ORG, name="s", agents=[], created_at=now, updated_at=now
        )
        session.add(swarm)
        await session.flush()
        session.add(
            Run(
                id="r1",
                org_id=DEFAULT_TEST_ORG,
                swarm_id=swarm.id,
                task="t",
                status=RunStatus.running,
                temporal_workflow_id="swarmforge-run-r1-abc",
                created_at=now,
                updated_at=now,
            )
        )
        await session.commit()

    resp = await api_client.get("/v1/admin/workflows?status=running")

    assert resp.status_code == 200
    body = resp.json()
    assert body["next_page_token"] == "next"
    assert body["items"][0]["org_id"] == DEFAULT_TEST_ORG
    assert body["items"][0]["swarmforge_run_id"] == "r1"
    assert body["items"][1]["org_id"] is None


@pytest.mark.asyncio
async def test_workflow_list_passes_its_filters(api_client, temporal, sqlite_session_factory):
    resp = await api_client.get(
        "/v1/admin/workflows",
        params={"status": "failed", "type": "SwarmWorkflow", "id_prefix": "swarmforge-run-"},
    )
    assert resp.status_code == 200
    assert temporal.listed[-1] == {
        "status": "failed",
        "workflow_type": "SwarmWorkflow",
        "id_prefix": "swarmforge-run-",
        "query": None,
    }


@pytest.mark.asyncio
async def test_reset_to_a_point_is_audited(api_client, temporal, sqlite_session_factory):
    points = await api_client.get("/v1/admin/workflows/w1/reset-points")
    assert points.status_code == 200
    assert [p["number"] for p in points.json()] == [2, 1]

    resp = await api_client.post(
        "/v1/admin/workflows/w1/reset", json={"event_id": 14, "reason": "model was down"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"workflow_id": "w1", "new_run_id": "new-run"}
    assert temporal.resets == [("w1", 14, "reset by system admin: model was down")]
    (event,) = await _audit(sqlite_session_factory, "admin.workflow.reset")
    assert event.details["event_id"] == 14

    bad = await api_client.post("/v1/admin/workflows/w1/reset", json={"event_id": 9, "reason": "x"})
    assert bad.status_code == 422
    assert (
        await api_client.post("/v1/admin/workflows/w1/reset", json={"event_id": 4})
    ).status_code == 422


@pytest.mark.asyncio
async def test_step_pause_unpause_reset(api_client, temporal, sqlite_session_factory):
    for action in ("pause", "unpause", "reset"):
        resp = await api_client.post("/v1/admin/workflows/w1/activities/7", json={"action": action})
        assert resp.status_code == 202
    assert [c[2] for c in temporal.activity_calls] == ["pause", "unpause", "reset"]
    assert await _audit(sqlite_session_factory, "admin.workflow.activity_pause")
    bad = await api_client.post("/v1/admin/workflows/w1/activities/7", json={"action": "drop"})
    assert bad.status_code == 422
    old = await api_client.post("/v1/admin/workflows/w1/activities/old", json={"action": "pause"})
    assert old.status_code == 501


@pytest.mark.asyncio
async def test_schedules_name_the_swarm_they_belong_to(
    api_client, temporal, sqlite_session_factory
):
    from app.api.models import Schedule

    now = datetime.now(timezone.utc)
    async with sqlite_session_factory() as session:
        swarm = SwarmDefinition(
            org_id=DEFAULT_TEST_ORG, name="Daily digest", agents=[], created_at=now, updated_at=now
        )
        session.add(swarm)
        await session.flush()
        session.add(
            Schedule(
                id="sch1",
                org_id=DEFAULT_TEST_ORG,
                swarm_id=swarm.id,
                name="mornings",
                task="t",
                spec={"kind": "daily", "time": "09:00"},
                timezone="Asia/Jerusalem",
                created_at=now,
                updated_at=now,
            )
        )
        await session.commit()

    resp = await api_client.get("/v1/admin/temporal/schedules")
    assert resp.status_code == 200
    ours, other = resp.json()
    assert ours["swarm_name"] == "Daily digest" and ours["name"] == "mornings"
    assert ours["org_id"] == DEFAULT_TEST_ORG and ours["swarmforge_schedule_id"] == "sch1"
    assert other["swarm_name"] is None and other["paused"] is True

    resp = await api_client.post("/v1/admin/temporal/schedules/someone-elses/trigger")
    assert resp.status_code == 202
    assert temporal.triggered == ["someone-elses"]
    assert await _audit(sqlite_session_factory, "admin.temporal.schedule_trigger")


@pytest.mark.asyncio
async def test_terminate_needs_a_reason(api_client, temporal, sqlite_session_factory):
    assert (await api_client.post("/v1/admin/workflows/w1/terminate", json={})).status_code == 422
    resp = await api_client.post("/v1/admin/workflows/w1/terminate", json={"reason": "stuck"})
    assert resp.status_code == 202
    assert temporal.terminated == [("w1", "terminated by system admin: stuck")]
    (event,) = await _audit(sqlite_session_factory, "admin.workflow.terminate")
    assert event.details["reason"] == "stuck"


@pytest.mark.asyncio
async def test_overview_lists_every_service_and_what_needs_attention(api_client, zitadel, temporal):
    resp = await api_client.get("/v1/admin/overview")

    assert resp.status_code == 200
    body = resp.json()
    services = {s["name"]: s["status"] for s in body["services"]}
    assert services["api"] == "ok"
    assert services["postgres"] == "ok"
    assert services["temporal"] == "degraded"  # no workers in the fake
    assert services["grafana"] == "not_configured"
    assert services["mail"] == "not_configured"
    codes = {a["code"] for a in body["attention"]}
    assert {"no_workers", "zitadel_admin_token_missing", "no_mail"} <= codes
    assert body["consoles"]["zitadel"].endswith("/ui/console")


@pytest.mark.asyncio
async def test_sync_loop_runs_and_survives_errors(monkeypatch):
    calls = []

    class Fake:
        def __init__(self, settings):
            pass

        async def sync_system_admins(self):
            calls.append(1)
            if len(calls) == 1:
                raise AdminNotConfigured("not yet")
            if len(calls) == 3:
                raise SystemExit  # stop the loop in the test
            return SyncResult(added=["u"], removed=[])

    monkeypatch.setattr(admin_router, "ZitadelAdmin", Fake)
    monkeypatch.setenv("SWARMFORGE_ZITADEL_API_TOKEN_PATH", "/x")
    monkeypatch.setenv("SWARMFORGE_PLATFORM_ORG_ID", "org-p")
    with pytest.raises(SystemExit):
        await admin_router.system_admin_sync_loop(0)
    assert len(calls) == 3
