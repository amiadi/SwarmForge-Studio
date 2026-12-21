"""deploy/ensure_system_access.py against an in-memory fake of the parts
of Zitadel's management API it calls."""

import json

import httpx
import pytest

from deploy import ensure_system_access as esa

ORG = "org-platform"
MAIN = "proj-main"


ZERO_ENUMS = {"OIDC_APP_TYPE_WEB", "OIDC_AUTH_METHOD_TYPE_BASIC", "OIDC_TOKEN_TYPE_BEARER"}


class FakeZitadel:
    def __init__(self) -> None:
        self.projects = {MAIN: {"id": MAIN, "name": "SwarmForge Studio API", "roles": set()}}
        self.apps: dict[str, dict] = {}
        self.grants: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.tokens = {"admin-pat": "admin", "members-pat": "members"}
        self._n = 0
        self.updates = 0

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}-{self._n}"

    def grant(self, user: str, project: str, roles: list[str]) -> None:
        gid = self._id("grant")
        self.grants[gid] = {
            "id": gid,
            "userId": user,
            "projectId": project,
            "roleKeys": list(roles),
            "state": "USER_GRANT_STATE_ACTIVE",
        }

    def roles_of(self, user: str, project: str) -> list[str]:
        return sorted(
            r
            for g in self.grants.values()
            if g["userId"] == user and g["projectId"] == project
            for r in g["roleKeys"]
        )

    def handler(self, method, url, headers=None, json=None, timeout=None):  # noqa: A002
        path = httpx.URL(url).path
        self.calls.append((method, path))
        who = self.tokens.get((headers or {}).get("Authorization", "").removeprefix("Bearer "))
        assert headers["x-zitadel-orgid"] == ORG
        if who is None:
            return httpx.Response(401, request=httpx.Request(method, url))
        body = json or {}

        def reply(status=200, data=None):
            return httpx.Response(status, json=data or {}, request=httpx.Request(method, url))

        if who == "members" and not path.startswith("/management/v1/users"):
            return reply(403)
        parts = path.strip("/").split("/")
        if path == "/management/v1/projects/_search":
            name = body["queries"][0]["nameQuery"]["name"]
            found = [{"id": p["id"]} for p in self.projects.values() if p["name"] == name]
            return reply(data={"result": found})
        if path == "/management/v1/projects" and method == "POST":
            pid = self._id("proj")
            self.projects[pid] = {**body, "id": pid, "roles": set()}
            return reply(data={"id": pid})
        if parts[:3] == ["management", "v1", "projects"] and len(parts) == 4:
            project = self.projects[parts[3]]
            if method == "GET":
                return reply(data={"project": {k: v for k, v in project.items() if k != "roles"}})
            project.update(body)
            return reply()
        if parts[4:] == ["roles"]:
            roles = self.projects[parts[3]]["roles"]
            if body["roleKey"] in roles:
                return reply(409)
            roles.add(body["roleKey"])
            return reply()
        if parts[4:] == ["apps", "_search"]:
            name = body["queries"][0]["nameQuery"]["name"]
            found = [
                {"id": a["id"]}
                for a in self.apps.values()
                if a["name"] == name and a["project"] == parts[3]
            ]
            return reply(data={"result": found})
        if parts[4:] == ["apps", "oidc"]:
            aid = self._id("app")
            self.apps[aid] = {
                "id": aid,
                "name": body["name"],
                "project": parts[3],
                "config": {k: v for k, v in body.items() if k != "name"} | {"clientId": aid + "@c"},
                "secret": "secret-" + aid,
            }
            created = {"appId": aid, "clientId": aid + "@c", "clientSecret": "secret-" + aid}
            if body.get("authMethodType") == "OIDC_AUTH_METHOD_TYPE_NONE":
                # A public client (PKCE) gets no secret.
                created.pop("clientSecret")
            return reply(data=created)
        if parts[4] == "apps" and len(parts) == 6:
            # Like Zitadel: zero-value enums and false booleans are left out.
            config = {
                k: v
                for k, v in self.apps[parts[5]]["config"].items()
                if v is not False and not (isinstance(v, str) and v in ZERO_ENUMS)
            }
            return reply(data={"app": {"oidcConfig": config}})
        if parts[-1] == "oidc_config":
            config = self.apps[parts[5]]["config"]
            if all(config.get(k) == v for k, v in body.items()):
                return reply(400, {"code": 9, "message": "No changes (COMMAND-1m88i)"})
            config.update(body)
            self.updates += 1
            return reply()
        if parts[-1] == "_generate_client_secret":
            self.apps[parts[5]]["secret"] = "new-secret"
            return reply(data={"clientSecret": "new-secret"})
        if path == "/management/v1/users/grants/_search":
            project = body["queries"][0]["projectIdQuery"]["projectId"]
            found = [g for g in self.grants.values() if g["projectId"] == project]
            return reply(data={"result": found})
        if parts[:3] == ["management", "v1", "users"] and parts[4] == "grants":
            if method == "POST":
                self.grant(parts[3], body["projectId"], body["roleKeys"])
                return reply()
            if method == "PUT":
                self.grants[parts[5]]["roleKeys"] = body["roleKeys"]
                return reply()
            if method == "DELETE":
                self.grants.pop(parts[5], None)
                return reply()
        return reply(404, {"message": f"unexpected {method} {path}"})


@pytest.fixture
def zitadel(monkeypatch):
    fake = FakeZitadel()
    monkeypatch.setattr(esa.httpx, "request", fake.handler)
    return fake


def _run(capsys, *argv: str, admin: str = "admin-pat", members: str = "") -> dict:
    import io
    import sys

    sys.stdin = io.StringIO(f"{admin}\n{members}\n")
    try:
        esa.main(["--stdin", "--json", "--org-id", ORG, "--main-project-id", MAIN, *argv])
    finally:
        sys.stdin = sys.__stdin__
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


URLS = (
    "--grafana-url",
    "https://grafana.example.com",
    "--temporal-url",
    "https://temporal.example.com",
)


def test_first_run_sets_up_the_role_project_apps_and_grants(zitadel, capsys):
    zitadel.grant("u-seed", MAIN, ["admin"])
    result = _run(capsys, "--grant", "u-seed", *URLS)

    assert result["changed"] is True
    assert "system_admin" in zitadel.projects[MAIN]["roles"]
    assert zitadel.roles_of("u-seed", MAIN) == ["admin", "system_admin"]
    system = zitadel.projects[result["system_project_id"]]
    assert system["name"] == "SwarmForge System"
    assert system["projectRoleCheck"] is True and system["projectRoleAssertion"] is True
    assert system["roles"] == {"system_admin"}
    assert zitadel.roles_of("u-seed", system["id"]) == ["system_admin"]
    assert result["system_admins"] == ["u-seed"]

    grafana = result["grafana"]
    assert grafana["client_secret"].startswith("secret-")
    app = zitadel.apps[grafana["client_id"].removesuffix("@c")]
    assert app["config"]["redirectUris"] == ["https://grafana.example.com/login/generic_oauth"]
    assert app["config"]["appType"] == "OIDC_APP_TYPE_WEB"
    assert app["config"]["devMode"] is False
    temporal = zitadel.apps[result["temporal"]["client_id"].removesuffix("@c")]
    assert temporal["config"]["redirectUris"] == ["https://temporal.example.com/oauth2/callback"]


def test_a_second_run_changes_nothing_and_prints_no_secrets(zitadel, capsys):
    zitadel.grant("u-seed", MAIN, ["admin"])
    _run(capsys, "--grant", "u-seed", *URLS)
    before = len(zitadel.grants), len(zitadel.apps)
    result = _run(capsys, "--grant", "u-seed", *URLS)
    assert result["changed"] is False
    assert "client_secret" not in result["grafana"]
    assert "client_secret" not in result["temporal"]
    assert (len(zitadel.grants), len(zitadel.apps)) == before
    # Zitadel leaves zero enums and false flags out of its answer; that is no change.
    assert zitadel.updates == 0


def test_a_new_address_updates_the_redirect_and_new_secret_makes_one(zitadel, capsys):
    _run(capsys, *URLS)
    result = _run(
        capsys,
        "--grafana-url",
        "https://grafana.example.com:8443",
        "--new-secret",
        "temporal",
        "--temporal-url",
        "https://temporal.example.com",
    )
    assert result["changed"] is True
    app = zitadel.apps[result["grafana"]["client_id"].removesuffix("@c")]
    assert app["config"]["redirectUris"] == ["https://grafana.example.com:8443/login/generic_oauth"]
    assert result["temporal"]["client_secret"] == "new-secret"
    assert "client_secret" not in result["grafana"]


def test_the_system_project_follows_the_main_project(zitadel, capsys):
    first = _run(capsys, *URLS)
    system = first["system_project_id"]
    # Someone was made a system admin on the main project; someone else
    # lost it but still holds the system project's grant.
    zitadel.grant("u-new", MAIN, ["viewer", "system_admin"])
    zitadel.grant("u-old", MAIN, ["admin"])
    zitadel.grant("u-old", system, ["system_admin"])
    result = _run(capsys, *URLS)
    assert zitadel.roles_of("u-new", system) == ["system_admin"]
    assert zitadel.roles_of("u-old", system) == []
    assert zitadel.roles_of("u-old", MAIN) == ["admin"]
    assert result["system_admins"] == ["u-new"]


def test_sync_only_works_with_the_member_management_token(zitadel, capsys):
    system = _run(capsys, *URLS)["system_project_id"]
    zitadel.grant("u-new", MAIN, ["system_admin"])
    result = _run(
        capsys, "--sync-only", "--system-project-id", system, admin="", members="members-pat"
    )
    assert result["changed"] is True
    assert zitadel.roles_of("u-new", system) == ["system_admin"]
    assert result["system_admins"] == ["u-new"]


def test_without_an_admin_token_setup_stops_with_a_clear_message(zitadel, capsys):
    with pytest.raises(SystemExit) as stopped:
        _run(capsys, *URLS, admin="", members="members-pat")
    assert "ZITADEL_SEED_PAT" in str(stopped.value)


def test_a_refused_token_exits_without_printing_it(zitadel, capsys):
    with pytest.raises(SystemExit):
        _run(capsys, *URLS, admin="wrong-token")
    out = capsys.readouterr()
    assert "wrong-token" not in out.out + out.err


def test_web_url_sets_up_a_public_sign_in_app_in_the_main_project(zitadel, capsys):
    result = _run(capsys, "--web-url", "https://api.example.com/", *URLS)

    web = result["web"]
    assert web == {"client_id": web["client_id"], "url": "https://api.example.com"}
    app = zitadel.apps[web["client_id"].removesuffix("@c")]
    assert app["project"] == MAIN and app["name"] == "SwarmForge Web"
    config = app["config"]
    assert config["redirectUris"] == ["https://api.example.com/app/callback"]
    assert config["postLogoutRedirectUris"] == ["https://api.example.com/app/"]
    assert config["appType"] == "OIDC_APP_TYPE_USER_AGENT"
    assert config["authMethodType"] == "OIDC_AUTH_METHOD_TYPE_NONE"
    assert config["accessTokenType"] == "OIDC_TOKEN_TYPE_JWT"
    assert config["devMode"] is False

    again = _run(capsys, "--web-url", "https://api.example.com", *URLS)
    assert again["changed"] is False
    assert again["web"]["client_id"] == web["client_id"]


def test_web_only_sets_up_nothing_else(zitadel, capsys):
    result = _run(capsys, "--web-only", "--web-url", "http://10.0.0.5:8000")

    assert set(result) == {"changed", "web"}
    assert result["changed"] is True
    assert not [p for p in zitadel.projects.values() if p["name"] == "SwarmForge System"]
    app = zitadel.apps[result["web"]["client_id"].removesuffix("@c")]
    assert app["config"]["devMode"] is True
    assert app["config"]["redirectUris"] == ["http://10.0.0.5:8000/app/callback"]


def test_a_new_web_address_updates_its_redirect(zitadel, capsys):
    first = _run(capsys, "--web-only", "--web-url", "https://old.example.com")
    result = _run(capsys, "--web-only", "--web-url", "https://new.example.com")
    assert result["changed"] is True
    app = zitadel.apps[first["web"]["client_id"].removesuffix("@c")]
    assert app["config"]["redirectUris"] == ["https://new.example.com/app/callback"]


def test_web_only_needs_web_url(capsys):
    with pytest.raises(SystemExit):
        esa.main(["--web-only", "--org-id", ORG, "--main-project-id", MAIN])
