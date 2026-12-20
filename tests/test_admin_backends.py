"""Tests for app/admin/zitadel.py and app/admin/grafana.py against
in-memory fakes of the Zitadel and Grafana APIs they call."""

from __future__ import annotations

import json

import httpx
import pytest

from app.admin.common import AdminConflict, AdminNotConfigured, AdminNotFound, UpstreamError
from app.admin.grafana import CONTACT_POINT, GrafanaAdmin
from app.admin.zitadel import SYSTEM_PROJECT_NAME, MailSettings, ZitadelAdmin
from app.api.config import Settings

PLATFORM = "org-platform"


# --- a fake Zitadel ----------------------------------------------------------------


class FakeZitadel:
    def __init__(self) -> None:
        self.policy = {
            "allowUsernamePassword": True,
            "allowRegister": False,
            "allowExternalIdp": False,
            "forceMfa": False,
            "passwordlessType": "PASSWORDLESS_TYPE_NOT_ALLOWED",
            "passwordCheckLifetime": "864000s",
            "isDefault": True,
        }
        self.idps: dict[str, dict] = {}
        self.login_idps: set[str] = set()
        self.smtp: dict[str, dict] = {}
        self.passwords: dict[str, str] = {}
        self.test_status = 200
        self.projects = {"p-main": "SwarmForge Studio API", "p-sys": SYSTEM_PROJECT_NAME}
        # grant id -> grant
        self.grants: dict[str, dict] = {}
        self.users = {
            "u-root": ("root@example.com", PLATFORM),
            "u-new": ("new@example.com", PLATFORM),
            "u-other": ("other@example.com", "org-other"),
        }
        self.calls: list[tuple[str, str]] = []
        self._next = 0

    def grant(self, user_id: str, project_id: str, roles: list[str]) -> str:
        self._next += 1
        grant_id = f"g{self._next}"
        self.grants[grant_id] = {
            "id": grant_id,
            "userId": user_id,
            "projectId": project_id,
            "roleKeys": list(roles),
            "email": self.users[user_id][0],
            "state": "USER_GRANT_STATE_ACTIVE",
        }
        return grant_id

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        body = json.loads(request.content) if request.content else {}
        self.calls.append((method, path))
        if request.headers.get("Authorization") not in ("Bearer admin-pat", "Bearer members-pat"):
            return httpx.Response(401, json={"message": "unauthorized"})
        admin_only = path.startswith("/admin/")
        if admin_only and request.headers["Authorization"] != "Bearer admin-pat":
            return httpx.Response(403, json={"message": "no permission"})

        if path == "/admin/v1/policies/login" and method == "GET":
            return httpx.Response(200, json={"policy": dict(self.policy)})
        if path == "/admin/v1/policies/login" and method == "PUT":
            assert "isDefault" not in body
            self.policy.update(body)
            return httpx.Response(200, json={})
        if path == "/admin/v1/policies/login/idps/_search":
            return httpx.Response(
                200, json={"result": [{"idpId": i} for i in sorted(self.login_idps)]}
            )
        if path == "/admin/v1/policies/login/idps" and method == "POST":
            self.login_idps.add(body["idpId"])
            return httpx.Response(200, json={})
        if path.startswith("/admin/v1/policies/login/idps/") and method == "DELETE":
            self.login_idps.discard(path.rsplit("/", 1)[-1])
            return httpx.Response(200, json={})
        if path == "/admin/v1/idps/templates/_search":
            return httpx.Response(200, json={"result": list(self.idps.values())})
        if path in ("/admin/v1/idps/google", "/admin/v1/idps/azure"):
            idp_id = f"idp-{len(self.idps) + 1}"
            kind = "IDP_TYPE_GOOGLE" if path.endswith("google") else "IDP_TYPE_AZURE_AD"
            self.idps[idp_id] = {"id": idp_id, "name": body["name"], "type": kind}
            return httpx.Response(200, json={"id": idp_id})
        if path.startswith("/admin/v1/idps/") and method == "DELETE":
            self.idps.pop(path.rsplit("/", 1)[-1], None)
            return httpx.Response(200, json={})
        if path == "/admin/v1/policies/domain":
            return httpx.Response(200, json={"policy": {}})
        if path == "/admin/v1/email/_search":
            return httpx.Response(200, json={"result": list(self.smtp.values())})
        if path == "/admin/v1/email/smtp" and method == "POST":
            provider_id = f"smtp-{len(self.smtp) + 1}"
            assert "plain" in body or "none" in body
            if "plain" in body:
                self.passwords[provider_id] = body["plain"]["password"]
            self.smtp[provider_id] = {
                "id": provider_id,
                "description": body["description"],
                "state": "EMAIL_PROVIDER_INACTIVE",
                "smtp": {k: body[k] for k in ("host", "user", "senderAddress", "tls")},
            }
            return httpx.Response(200, json={"id": provider_id})
        if path.startswith("/admin/v1/email/smtp/") and path.endswith("/password"):
            self.passwords[path.split("/")[5]] = body["password"]
            return httpx.Response(200, json={})
        if path.startswith("/admin/v1/email/smtp/") and path.endswith("/_test"):
            return httpx.Response(self.test_status, json={"message": "not implemented"})
        if path.startswith("/admin/v1/email/smtp/") and method == "PUT":
            assert "plain" not in body and "password" not in body
            self.smtp[path.rsplit("/", 1)[-1]]["smtp"]["host"] = body["host"]
            return httpx.Response(200, json={})
        if path.endswith("/_activate"):
            self.smtp[path.split("/")[4]]["state"] = "EMAIL_PROVIDER_ACTIVE"
            return httpx.Response(200, json={})
        if path.endswith("/_deactivate"):
            self.smtp[path.split("/")[4]]["state"] = "EMAIL_PROVIDER_INACTIVE"
            return httpx.Response(200, json={})

        # management API, platform org only
        if path.startswith("/management/"):
            assert request.headers.get("x-zitadel-orgid") == PLATFORM
        if path == "/management/v1/projects/_search":
            name = body["queries"][0]["nameQuery"]["name"]
            found = [{"id": i, "name": n} for i, n in self.projects.items() if n == name]
            return httpx.Response(200, json={"result": found})
        if path == "/management/v1/users/grants/_search":
            project = body["queries"][0]["projectIdQuery"]["projectId"]
            found = [g for g in self.grants.values() if g["projectId"] == project]
            return httpx.Response(200, json={"result": found})
        if path.startswith("/management/v1/users/") and path.endswith("/grants"):
            user_id = path.split("/")[4]
            return httpx.Response(
                200, json={"userGrantId": self.grant(user_id, body["projectId"], body["roleKeys"])}
            )
        if "/grants/" in path and method == "PUT":
            self.grants[path.rsplit("/", 1)[-1]]["roleKeys"] = body["roleKeys"]
            return httpx.Response(200, json={})
        if "/grants/" in path and method == "DELETE":
            self.grants.pop(path.rsplit("/", 1)[-1], None)
            return httpx.Response(200, json={})
        if path == "/admin/v1/instances/me":
            return httpx.Response(
                200,
                json={
                    "instance": {
                        "version": "v4.22.0",
                        "domains": [
                            {"domain": "auth.test", "primary": True, "generated": False},
                            {"domain": "x-123.zitadel.cloud", "generated": True},
                        ],
                    }
                },
            )
        if path == "/admin/v1/orgs/_search":
            assert body["query"]["limit"] >= 1
            return httpx.Response(
                200,
                json={
                    "result": [
                        {
                            "id": PLATFORM,
                            "name": "SwarmForge Platform",
                            "state": "ORG_STATE_ACTIVE",
                            "details": {"creationDate": "2026-12-01T00:00:00Z"},
                        },
                        {
                            "id": "o2",
                            "name": "Acme",
                            "state": "ORG_STATE_INACTIVE",
                            "primaryDomain": "acme.example",
                        },
                    ]
                },
            )
        if path == "/v2/users" and "queries" not in body:
            assert request.headers["Authorization"] == "Bearer admin-pat"
            return httpx.Response(200, json={"details": {"totalResult": "17"}, "result": [{}]})
        if path == "/v2/users":
            email = body["queries"][0]["emailQuery"]["emailAddress"]
            found = [
                {"userId": uid, "details": {"resourceOwner": org}}
                for uid, (mail, org) in self.users.items()
                if mail == email
            ]
            return httpx.Response(200, json={"result": found})
        if path == "/auth/v1/users/me":
            return httpx.Response(200, json={"user": {}})
        raise AssertionError(f"unexpected call {method} {path}")


@pytest.fixture
def zitadel(tmp_path):
    fake = FakeZitadel()
    admin_file = tmp_path / "admin.pat"
    admin_file.write_text("admin-pat\n")
    members_file = tmp_path / "members.pat"
    members_file.write_text("members-pat\n")
    settings = Settings(
        zitadel_issuer="http://auth.test",
        zitadel_admin_token_path=str(admin_file),
        zitadel_api_token_path=str(members_file),
        platform_org_id=PLATFORM,
    )
    return fake, ZitadelAdmin(settings, transport=httpx.MockTransport(fake.handler))


@pytest.mark.asyncio
async def test_login_policy_changes_only_what_was_asked(zitadel):
    fake, admin = zitadel

    result = await admin.update_login_policy({"mfa_required": True, "passkeys": True})

    assert result["mfa_required"] is True and result["passkeys"] is True
    assert result["password_login"] is True
    assert fake.policy["passwordCheckLifetime"] == "864000s"  # sent back unchanged


@pytest.mark.asyncio
async def test_password_login_cant_be_turned_off_with_no_other_way_in(zitadel):
    _, admin = zitadel

    with pytest.raises(AdminConflict):
        await admin.update_login_policy({"password_login": False})


@pytest.mark.asyncio
async def test_adding_google_puts_it_on_the_login_page_and_allows_external_sign_in(zitadel):
    fake, admin = zitadel

    idp_id = await admin.add_identity_provider("google", "Google", "client", "secret")

    assert idp_id in fake.login_idps
    assert fake.policy["allowExternalIdp"] is True
    providers = await admin.identity_providers()
    assert providers == [
        {"id": idp_id, "name": "Google", "kind": "google", "state": "active", "on_login_page": True}
    ]
    # Now password sign-in may go: there is another way in.
    result = await admin.update_login_policy({"password_login": False})
    assert result["password_login"] is False
    # ...but then the last provider can't be removed.
    with pytest.raises(AdminConflict):
        await admin.remove_identity_provider(idp_id)


@pytest.mark.asyncio
async def test_microsoft_and_a_duplicate_name(zitadel):
    fake, admin = zitadel
    await admin.add_identity_provider("microsoft", "Work", "c", "s", tenant="common")
    with pytest.raises(AdminConflict):
        await admin.add_identity_provider("google", "Work", "c", "s")
    assert [i["type"] for i in fake.idps.values()] == ["IDP_TYPE_AZURE_AD"]


@pytest.mark.asyncio
async def test_mail_is_added_then_updated_with_the_password_on_its_own_call(zitadel):
    fake, admin = zitadel
    settings = MailSettings(
        host="smtp.example.com:587", user="mailer", password="pw1", sender_address="a@example.com"
    )

    added = await admin.set_mail(settings)
    assert added["active"] is True and added["host"] == "smtp.example.com:587"
    assert fake.passwords[added["id"]] == "pw1"

    settings.host = "smtp2.example.com:587"
    settings.password = None  # keep the saved one
    updated = await admin.set_mail(settings)
    assert updated["host"] == "smtp2.example.com:587"
    assert fake.passwords[added["id"]] == "pw1"

    settings.password = "pw2"
    await admin.set_mail(settings)
    assert fake.passwords[added["id"]] == "pw2"


@pytest.mark.asyncio
async def test_new_mail_server_with_a_user_needs_a_password(zitadel):
    _, admin = zitadel
    with pytest.raises(ValueError):
        await admin.set_mail(
            MailSettings(host="smtp.example.com:587", user="mailer", sender_address="a@b.co")
        )


@pytest.mark.asyncio
async def test_test_mail_reports_a_zitadel_that_cant_send_one(zitadel):
    fake, admin = zitadel
    with pytest.raises(AdminNotFound):
        await admin.test_mail("x@example.com")
    await admin.set_mail(MailSettings(host="relay:25", sender_address="a@example.com"))
    assert await admin.test_mail("x@example.com") is True
    fake.test_status = 501
    assert await admin.test_mail("x@example.com") is False
    assert await admin.disable_mail() is True
    assert (await admin.mail())["active"] is False


@pytest.mark.asyncio
async def test_settings_need_the_admin_token(zitadel, tmp_path):
    _, admin = zitadel
    admin.settings = admin.settings.model_copy(update={"zitadel_admin_token_path": None})
    with pytest.raises(AdminNotConfigured):
        await admin.login_policy()
    # Who is a system admin still works: it uses the members token.
    assert await admin.system_admins() == []


@pytest.mark.asyncio
async def test_a_refusing_zitadel_is_an_upstream_error(zitadel, tmp_path):
    _, admin = zitadel
    (tmp_path / "admin.pat").write_text("wrong")
    with pytest.raises(UpstreamError) as raised:
        await admin.login_policy()
    assert raised.value.status == 401


@pytest.mark.asyncio
async def test_granting_system_admin_covers_both_projects_and_keeps_org_roles(zitadel):
    fake, admin = zitadel
    fake.grant("u-root", "p-main", ["admin", "system_admin"])
    fake.grant("u-root", "p-sys", ["system_admin"])
    fake.grant("u-new", "p-main", ["editor"])

    user_id, changed = await admin.grant_system_admin(email="new@example.com")

    assert (user_id, changed) == ("u-new", True)
    roles = {(g["userId"], g["projectId"]): g["roleKeys"] for g in fake.grants.values()}
    assert roles[("u-new", "p-main")] == ["editor", "system_admin"]
    assert roles[("u-new", "p-sys")] == ["system_admin"]
    admins = await admin.system_admins()
    assert [(a.user_id, a.tools_access) for a in admins] == [
        ("u-new", True),
        ("u-root", True),
    ]
    # Again: nothing to do.
    assert (await admin.grant_system_admin(user_id="u-new"))[1] is False


@pytest.mark.asyncio
async def test_only_platform_org_users_can_be_system_admins(zitadel):
    _, admin = zitadel
    with pytest.raises(AdminConflict):
        await admin.grant_system_admin(email="other@example.com")
    with pytest.raises(AdminNotFound):
        await admin.grant_system_admin(email="nobody@example.com")


@pytest.mark.asyncio
async def test_revoking_keeps_org_roles_and_the_last_system_admin(zitadel):
    fake, admin = zitadel
    fake.grant("u-root", "p-main", ["admin", "system_admin"])
    fake.grant("u-new", "p-main", ["editor", "system_admin"])
    fake.grant("u-new", "p-sys", ["system_admin"])

    await admin.revoke_system_admin("u-new")

    roles = {(g["userId"], g["projectId"]): g["roleKeys"] for g in fake.grants.values()}
    assert roles[("u-new", "p-main")] == ["editor"]
    assert ("u-new", "p-sys") not in roles
    with pytest.raises(AdminConflict):
        await admin.revoke_system_admin("u-root")
    with pytest.raises(AdminNotFound):
        await admin.revoke_system_admin("u-new")


@pytest.mark.asyncio
async def test_sync_follows_grants_made_elsewhere(zitadel):
    fake, admin = zitadel
    fake.grant("u-root", "p-main", ["admin", "system_admin"])  # made in the console
    fake.grant("u-new", "p-sys", ["system_admin"])  # no longer a system admin

    result = await admin.sync_system_admins()

    assert (result.added, result.removed) == (["u-root"], ["u-new"])
    assert {g["userId"] for g in fake.grants.values() if g["projectId"] == "p-sys"} == {"u-root"}
    again = await admin.sync_system_admins()
    assert (again.added, again.removed) == ([], [])


# --- a fake Grafana --------------------------------------------------------------------


class FakeGrafana:
    def __init__(self) -> None:
        self.points: dict[str, dict] = {
            "default": {
                "uid": "default",
                "name": "email receiver",
                "type": "email",
                "settings": {"addresses": "<example@email.com>"},
            },
        }
        self.policy = {"receiver": "email receiver", "group_by": ["grafana_folder", "alertname"]}
        self.rules = [
            {
                "uid": "swarmforge-api-errors",
                "title": "API: more than 5% of requests fail",
                "labels": {"severity": "critical"},
                "isPaused": False,
            },
            {
                "uid": "swarmforge-worker-silent",
                "title": "Worker: no metrics arriving",
                "labels": {"severity": "critical"},
                "isPaused": False,
            },
        ]
        self.firing = ["Worker: no metrics arriving"]

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else None
        if path == "/api/health":
            return httpx.Response(200, json={"database": "ok", "version": "13.3.3"})
        assert request.headers["Authorization"] == "Bearer grafana-token"
        if path.startswith("/api/datasources/uid/") and path.endswith("/health"):
            uid = path.split("/")[4]
            if uid == "tempo":
                return httpx.Response(400, json={"status": "ERROR", "message": "no tempo"})
            return httpx.Response(200, json={"status": "OK", "message": "fine"})
        if path == "/api/v1/provisioning/alert-rules":
            return httpx.Response(200, json=self.rules)
        if path.startswith("/api/v1/provisioning/alert-rules/"):
            uid = path.rsplit("/", 1)[-1]
            rule = next((r for r in self.rules if r["uid"] == uid), None)
            if rule is None:
                return httpx.Response(404, json={"message": "not found"})
            if method == "PUT":
                rule.update(body)
            return httpx.Response(200, json=dict(rule))
        if path == "/api/alertmanager/grafana/api/v2/alerts":
            return httpx.Response(
                200,
                json=[
                    {
                        "labels": {"alertname": t},
                        "status": {"state": "active"},
                        "startsAt": "2026-12-15T10:00:00Z",
                    }
                    for t in self.firing
                ],
            )
        if path == "/api/alertmanager/grafana/config/api/v1/receivers":
            return httpx.Response(200, json=[])
        if path == "/api/v1/provisioning/contact-points" and method == "GET":
            return httpx.Response(200, json=list(self.points.values()))
        if path == "/api/v1/provisioning/contact-points" and method == "POST":
            assert request.headers["X-Disable-Provenance"] == "true"
            uid = f"cp{len(self.points)}"
            self.points[uid] = {**body, "uid": uid}
            return httpx.Response(202, json=self.points[uid])
        if path.startswith("/api/v1/provisioning/contact-points/"):
            uid = path.rsplit("/", 1)[-1]
            if method == "PUT":
                self.points[uid] = {**body, "uid": uid}
            else:
                self.points.pop(uid)
            return httpx.Response(202, json={})
        if path == "/api/v1/provisioning/policies":
            if method == "PUT":
                self.policy = body
                return httpx.Response(202, json={})
            return httpx.Response(200, json=self.policy)
        if path == "/api/datasources/proxy/uid/prometheus/api/v1/query_range":
            assert "swarmforge_runs_started_total" in request.url.params["query"]
            return httpx.Response(
                200,
                json={"data": {"result": [{"values": [[1, "2.5"], [2, "NaN"], [3, "1"]]}]}},
            )
        raise AssertionError(f"unexpected call {method} {path}")


@pytest.fixture
def grafana(tmp_path):
    fake = FakeGrafana()
    token = tmp_path / "grafana.token"
    token.write_text("grafana-token")
    settings = Settings(
        grafana_api_url="http://grafana:3000",
        grafana_token_path=str(token),
        grafana_email_enabled=True,
    )
    return fake, GrafanaAdmin(settings, transport=httpx.MockTransport(fake.handler))


@pytest.mark.asyncio
async def test_grafana_health_reports_each_datasource(grafana):
    _, admin = grafana
    health = await admin.health()
    assert health["grafana"] == "ok"
    assert health["datasources"]["prometheus"]["status"] == "ok"
    assert health["datasources"]["tempo"] == {"status": "error", "message": "no tempo"}


@pytest.mark.asyncio
async def test_alerts_show_which_are_firing_first(grafana):
    _, admin = grafana
    alerts = await admin.alerts()
    assert [(a["uid"], a["firing"]) for a in alerts] == [
        ("swarmforge-worker-silent", True),
        ("swarmforge-api-errors", False),
    ]
    paused = await admin.pause_alert("swarmforge-api-errors", True)
    assert paused["paused"] is True
    with pytest.raises(AdminNotFound):
        await admin.pause_alert("nope", True)


@pytest.mark.asyncio
async def test_recipients_get_their_own_contact_point_and_the_default_policy(grafana):
    fake, admin = grafana

    result = await admin.set_recipients(
        ["ops@example.com", "me@example.com"], "https://hooks.slack.com/services/x", None
    )

    assert result["emails"] == ["ops@example.com", "me@example.com"]
    assert result["slack_webhook_set"] is True and result["webhook_set"] is False
    assert result["in_use"] is True
    assert fake.policy["receiver"] == CONTACT_POINT
    assert fake.policy["group_by"] == ["grafana_folder", "alertname"]
    assert "default" in fake.points  # Grafana's own is left alone

    # Keep Slack (its address isn't shown back), drop the emails.
    result = await admin.set_recipients([], None, "https://hooks.example.com/a", keep_slack=True)
    assert result["emails"] == []
    assert result["slack_webhook_set"] is True and result["webhook_set"] is True


@pytest.mark.asyncio
async def test_email_recipients_need_grafana_mail(grafana):
    _, admin = grafana
    admin.settings = admin.settings.model_copy(update={"grafana_email_enabled": False})
    with pytest.raises(ValueError):
        await admin.set_recipients(["ops@example.com"], None, None)
    with pytest.raises(ValueError):
        await admin.set_recipients([], None, None)


@pytest.mark.asyncio
async def test_swarmforge_emails_with_grafana_mail_as_the_backup(grafana):
    from app.admin.grafana import API_DOWN_ALERT, BACKUP_POINT, Relay

    fake, admin = grafana
    relay = Relay(url="http://api:8000/v1/alerts/grafana", token="tok")
    result = await admin.set_recipients(
        ["ops@example.com"], "https://hooks.slack.com/services/x", None, relay=relay
    )
    mine = [p for p in fake.points.values() if p["name"] == CONTACT_POINT]
    assert sorted(p["type"] for p in mine) == ["slack", "webhook"]  # no Grafana email here
    hook = next(p for p in mine if p["type"] == "webhook")
    assert hook["settings"]["url"] == relay.url
    assert hook["settings"]["authorization_credentials"] == "tok"
    assert result["relay_uid"] == hook["uid"]
    assert result["via_swarmforge"] is True and result["webhook_set"] is False
    assert result["backup"] is True
    backup = [p for p in fake.points.values() if p["name"] == BACKUP_POINT]
    assert backup[0]["type"] == "email"
    assert backup[0]["settings"]["addresses"] == "ops@example.com"
    # The API-down alert goes both ways; everything else the usual way.
    match = [["alertname", "=", API_DOWN_ALERT]]
    assert fake.policy["routes"][:2] == [
        {"receiver": BACKUP_POINT, "object_matchers": match, "continue": True},
        {"receiver": CONTACT_POINT, "object_matchers": match},
    ]

    # Again: nothing doubles up.
    await admin.set_recipients(
        ["ops@example.com"], None, None, keep_slack=True, relay=Relay(relay.url, "tok", hook["uid"])
    )
    assert len([p for p in fake.points.values() if p["name"] == BACKUP_POINT]) == 1
    assert len(fake.policy["routes"]) == 2

    # Emails off: the relay, the backup and its routes go; Slack stays.
    result = await admin.set_recipients([], None, None, keep_slack=True)
    assert [p["type"] for p in fake.points.values() if p["name"] == CONTACT_POINT] == ["slack"]
    assert not [p for p in fake.points.values() if p["name"] == BACKUP_POINT]
    assert fake.policy["routes"] == []
    assert result["via_swarmforge"] is False and result["backup"] is False


@pytest.mark.asyncio
async def test_swarmforge_emails_alone_without_grafana_mail(grafana):
    from app.admin.grafana import BACKUP_POINT, Relay

    fake, admin = grafana
    admin.settings = admin.settings.model_copy(update={"grafana_email_enabled": False})
    result = await admin.set_recipients(
        ["ops@example.com"], None, None, relay=Relay("http://api:8000/v1/alerts/grafana", "t")
    )
    assert result["via_swarmforge"] is True and result["backup"] is False
    assert not [p for p in fake.points.values() if p["name"] == BACKUP_POINT]
    assert not fake.policy.get("routes")


@pytest.mark.asyncio
async def test_series_drops_points_that_arent_numbers(grafana):
    _, admin = grafana
    series = await admin.series("runs_started", minutes=10, step_seconds=15)
    assert series["points"] == [(1, 2.5), (3, 1.0)]
    with pytest.raises(AdminNotFound):
        await admin.series("anything; drop table")


@pytest.mark.asyncio
async def test_grafana_not_connected():
    admin = GrafanaAdmin(Settings())
    with pytest.raises(AdminNotConfigured):
        await admin.alerts()


# --- Temporal -------------------------------------------------------------------


async def test_temporal_overview_reads_health_namespace_workers_and_counts():
    from datetime import timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from temporalio.api.enums.v1 import NamespaceState
    from temporalio.api.taskqueue.v1 import PollerInfo
    from temporalio.api.workflowservice.v1 import (
        DescribeNamespaceResponse,
        DescribeTaskQueueResponse,
    )

    from app.admin.temporal import TemporalAdmin

    namespace = DescribeNamespaceResponse()
    namespace.namespace_info.state = NamespaceState.NAMESPACE_STATE_REGISTERED
    namespace.config.workflow_execution_retention_ttl.FromTimedelta(timedelta(days=3))
    queue = DescribeTaskQueueResponse(pollers=[PollerInfo(identity="worker-1@host")])
    workflow_service = SimpleNamespace(
        describe_namespace=AsyncMock(return_value=namespace),
        describe_task_queue=AsyncMock(return_value=queue),
    )
    client = SimpleNamespace(
        workflow_service=workflow_service,
        service_client=SimpleNamespace(check_health=AsyncMock(return_value=True)),
        count_workflows=AsyncMock(
            side_effect=[SimpleNamespace(count=n) for n in (2, 1, 7, 0, 3, 0)]
        ),
    )
    info = await TemporalAdmin(Settings(), client).overview("swarmforge-swarm")
    assert info["healthy"] is True
    assert info["namespace_state"] == "registered"
    assert info["retention_days"] == 3
    assert info["workers"]["workflow"][0]["identity"] == "worker-1@host"
    assert (info["running_workflows"], info["failed_last_day"]) == (2, 1)
    assert info["closed_last_day"] == {
        "failed": 1,
        "completed": 7,
        "canceled": 0,
        "terminated": 3,
        "timed_out": 0,
    }
    assert info["server_version"] is None  # this fake has no GetSystemInfo
    client.service_client.check_health.assert_awaited_once()


@pytest.mark.asyncio
async def test_the_whole_instance_for_the_system_area(zitadel):
    _, admin = zitadel
    instance = await admin.instance()
    assert instance["version"] == "v4.22.0"
    assert instance["domains"][0] == {"domain": "auth.test", "primary": True, "generated": False}
    assert instance["domains"][1]["generated"] is True

    orgs = await admin.organizations()
    assert [(o["id"], o["state"]) for o in orgs] == [(PLATFORM, "active"), ("o2", "inactive")]
    assert orgs[1]["domain"] == "acme.example"
    assert orgs[0]["created_at"] == "2026-12-01T00:00:00Z"

    assert await admin.user_count() == 17


def test_workflow_list_query_is_built_from_checked_parts():
    from app.admin.temporal import build_query

    assert build_query(None) is None
    assert build_query("running") == "ExecutionStatus='Running'"
    assert (
        build_query("failed", "SwarmWorkflow", "swarmforge-run-", "StartTime > '2026-12-01'")
        == "ExecutionStatus='Failed' AND WorkflowType='SwarmWorkflow' AND "
        "WorkflowId STARTS_WITH 'swarmforge-run-' AND (StartTime > '2026-12-01')"
    )
    assert build_query(None, query="  WorkflowType='X'  ") == "WorkflowType='X'"
    for bad in (
        {"workflow_type": "X' OR 1=1"},
        {"id_prefix": "a'b"},
        {"query": "x" * 501},
    ):
        with pytest.raises(ValueError):
            build_query(None, **bad)
    with pytest.raises(ValueError):
        build_query("sleeping")


def _history_events():
    from temporalio.api.enums.v1 import EventType
    from temporalio.api.history.v1 import HistoryEvent

    events = []
    for event_id, kind, step in (
        (1, EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED, None),
        (4, EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED, None),
        (5, EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED, "plan"),
        (10, EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED, None),
        (11, EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED, "call_model"),
        (12, EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED, "send_email"),
    ):
        event = HistoryEvent(event_id=event_id, event_type=kind)
        if step:
            event.activity_task_scheduled_event_attributes.activity_type.name = step
        events.append(event)
    return events


def _temporal_with(**service):
    from types import SimpleNamespace

    from app.admin.temporal import TemporalAdmin

    events = _history_events()

    async def history():
        for event in events:
            yield event

    handle = SimpleNamespace(fetch_history_events=lambda: history())
    client = SimpleNamespace(
        get_workflow_handle=lambda workflow_id: handle,
        workflow_service=SimpleNamespace(**service),
    )
    return TemporalAdmin(Settings(), client)


@pytest.mark.asyncio
async def test_reset_points_name_the_steps_after_each_point():
    admin = _temporal_with()
    points = await admin.reset_points("w1")
    assert [(p["number"], p["event_id"], p["steps"]) for p in points] == [
        (2, 10, ["call_model", "send_email"]),
        (1, 4, ["plan"]),
    ]


@pytest.mark.asyncio
async def test_reset_only_to_a_listed_point():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    reset = AsyncMock(return_value=SimpleNamespace(run_id="r2"))
    admin = _temporal_with(reset_workflow_execution=reset)
    with pytest.raises(ValueError):
        await admin.reset("w1", 5, "why")
    assert await admin.reset("w1", 10, "why") == "r2"
    request = reset.await_args.args[0]
    assert request.workflow_task_finish_event_id == 10
    assert request.workflow_execution.workflow_id == "w1"
    assert request.reason == "why" and request.request_id


@pytest.mark.asyncio
async def test_step_operations_send_the_right_request():
    from unittest.mock import AsyncMock

    from temporalio.service import RPCError, RPCStatusCode

    from app.admin.common import UpstreamError

    pause, unpause, reset = AsyncMock(), AsyncMock(), AsyncMock()
    admin = _temporal_with(pause_activity=pause, unpause_activity=unpause, reset_activity=reset)
    await admin.activity("w1", "7", "pause")
    await admin.activity("w1", "7", "unpause")
    await admin.activity("w1", "7", "reset")
    assert pause.await_args.args[0].id == "7"
    assert unpause.await_args.args[0].reset_attempts is True
    assert reset.await_args.args[0].execution.workflow_id == "w1"
    with pytest.raises(ValueError):
        await admin.activity("w1", "7", "drop")

    old = _temporal_with(
        pause_activity=AsyncMock(
            side_effect=RPCError("unknown method", RPCStatusCode.UNIMPLEMENTED, b"")
        )
    )
    with pytest.raises(UpstreamError) as caught:
        await old.activity("w1", "7", "pause")
    assert caught.value.status == 501
