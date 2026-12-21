"""The installer's step for the system admin API (installer/adminapi.py):
its two service accounts (Zitadel, Grafana), what each target hands the
API, when the API is restarted, and that a failure doesn't stop the
install."""

from __future__ import annotations

import json
import stat
import subprocess

import yaml

from installer import adminapi, cli, render
from tests.test_installer_email import FakeWorkdir, QuietUI
from tests.test_installer_members import FakeRunner, make_compose_target
from tests.test_installer_render import CHART, COMPOSE, IMAGES, SECRETS, STATE, answers

ZITADEL_TOKEN = "zitadel-admin-api-token-abc"
GRAFANA_TOKEN = "glsa_grafana-token-xyz"
SEEDED = {"seed": {"project_id": "p1", "org_id": "o1"}}


def test_compose_mounts_the_token_directory_and_points_at_the_files():
    prod = yaml.safe_load((COMPOSE / "docker-compose.prod.yml").read_text())
    api = prod["services"]["api"]
    env = api["environment"]
    assert env["SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH"] == "/run/secrets/admin-api/zitadel-admin.pat"
    assert env["SWARMFORGE_SYSTEM_PROJECT_ID"] == "${SWARMFORGE_SYSTEM_PROJECT_ID:-}"
    assert {
        "type": "bind",
        "source": "${SWARMFORGE_WORKDIR:?}/admin-api",
        "target": "/run/secrets/admin-api",
        "read_only": True,
    } in api["volumes"]
    obs = yaml.safe_load((COMPOSE / "docker-compose.observability.yml").read_text())
    obs_env = obs["services"]["api"]["environment"]
    assert obs_env["SWARMFORGE_GRAFANA_API_URL"] == adminapi.GRAFANA_INTERNAL_URL
    assert obs_env["SWARMFORGE_GRAFANA_TOKEN_PATH"] == f"{adminapi.MOUNT}/{adminapi.GRAFANA_FILE}"


def test_compose_env_carries_the_system_project(tmp_path):
    state = dict(STATE, sso={"system_project_id": "sys-1"})
    env = render.compose_env(answers(), SECRETS, state, tmp_path, IMAGES)
    assert env["SWARMFORGE_SYSTEM_PROJECT_ID"] == "sys-1"
    env = render.compose_env(answers(), SECRETS, STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_SYSTEM_PROJECT_ID"] == ""


def test_compose_target_writes_both_tokens_for_the_api_only(tmp_path):
    tmp_path.chmod(0o700)
    secrets = dict(SECRETS)
    target = make_compose_target(tmp_path, secrets)
    target.write_files()
    directory = tmp_path / adminapi.DIRECTORY
    assert directory.is_dir() and not any(directory.iterdir())
    secrets[adminapi.ZITADEL_SECRET_KEY] = ZITADEL_TOKEN
    secrets[adminapi.GRAFANA_SECRET_KEY] = GRAFANA_TOKEN
    target.write_files()
    for name, token in (
        (adminapi.ZITADEL_FILE, ZITADEL_TOKEN),
        (adminapi.GRAFANA_FILE, GRAFANA_TOKEN),
    ):
        path = directory / name
        assert path.read_text().strip() == token
        assert stat.S_IMODE(path.stat().st_mode) == 0o644
        assert token not in (tmp_path / "swarmforge.env").read_text()
    assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o700
    del secrets[adminapi.GRAFANA_SECRET_KEY]
    target.write_files()
    assert not (directory / adminapi.GRAFANA_FILE).exists()
    assert (directory / adminapi.ZITADEL_FILE).exists()


def test_kubernetes_gets_the_tokens_in_the_secret_and_their_ids_in_the_values():
    a = answers(target="k3s")
    data = render.kubernetes_secret(a, SECRETS, "ns")["stringData"]
    assert "zitadel-admin-api-token" not in data and "grafana-api-token" not in data
    secrets = dict(
        SECRETS,
        **{adminapi.ZITADEL_SECRET_KEY: ZITADEL_TOKEN, adminapi.GRAFANA_SECRET_KEY: GRAFANA_TOKEN},
    )
    data = render.kubernetes_secret(a, secrets, "ns")["stringData"]
    assert data["zitadel-admin-api-token"] == ZITADEL_TOKEN
    assert data["grafana-api-token"] == GRAFANA_TOKEN
    state = dict(
        STATE,
        admin_api={"zitadel": {"token_id": "z1"}, "grafana": {"token_id": "g1"}},
        sso={"system_project_id": "sys-1"},
    )
    values = render.helm_values(a, state, IMAGES)
    assert values["adminApi"] == {
        "configure": False,
        "tokenRevision": "z1-g1",
        "systemProjectId": "sys-1",
    }
    assert ZITADEL_TOKEN not in json.dumps(values) and GRAFANA_TOKEN not in json.dumps(values)


def test_the_chart_mounts_the_keys_the_installer_writes():
    app = (CHART / "templates" / "app.yaml").read_text()
    assert "key: zitadel-admin-api-token" in app and "key: grafana-api-token" in app
    assert "value: /run/secrets/admin-api/zitadel/token" in app
    assert "value: /run/secrets/admin-api/grafana/token" in app
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert values["adminApi"]["configure"] is False
    job = (CHART / "templates" / "admin-api.yaml").read_text()
    assert "deploy.ensure_members_account" in job and "deploy.ensure_grafana_access" in job
    assert "--if-needed" in job and 'resourceNames: ["api"]' in job


def test_the_shells_read_their_inputs_from_stdin():
    for kind, module in (
        ("zitadel", "deploy.ensure_members_account --account admin"),
        ("grafana", "deploy.ensure_grafana_access"),
    ):
        shell = adminapi.shell(kind)
        out = subprocess.run(
            ["sh", "-c", shell.replace("exec python -m", "echo"), "admin-api", "--json"],
            input="first-x\nsecond-y\n",
            capture_output=True,
            text=True,
            check=True,
        )
        assert out.stdout.strip() == f"{module} --json"
        assert "first-x" not in shell
    assert "GRAFANA_URL=http://grafana:3000" in adminapi.GRAFANA_SHELL


def test_record_keeps_new_tokens_and_a_revision():
    secrets: dict = {}
    state: dict = {}
    assert adminapi.record(
        "zitadel", {"changed": True, "token": "t", "token_id": "z1"}, secrets, state
    )
    assert not adminapi.record("grafana", {"changed": False}, secrets, state)
    assert secrets == {adminapi.ZITADEL_SECRET_KEY: "t"}
    assert adminapi.token_revision(state) == "z1"
    adminapi.record("grafana", {"changed": True, "token": "g", "token_id": 7}, secrets, state)
    assert adminapi.token_revision(state) == "z1-7"
    assert "t" not in json.dumps(state["admin_api"]["zitadel"].get("token_id"))


class FakeTarget:
    def __init__(self, results: dict, admin: str = "admin-1", codes: dict | None = None) -> None:
        self.results = results
        self.codes = codes or {}
        self.admin = admin
        self.run = FakeRunner()
        self.calls: list[tuple[str, list[str], str]] = []

    def optional_admin_token(self):
        return self.admin

    def run_admin_api_setup(self, kind, args, input_text):
        self.calls.append((kind, args, input_text))
        result = self.results.get(kind)
        stdout = json.dumps(result) + "\n" if result else ""
        return subprocess.CompletedProcess(args, self.codes.get(kind, 0), stdout, "progress\n")


def test_both_accounts_are_set_up_and_the_api_restarted():
    target = FakeTarget(
        {
            "zitadel": {"changed": True, "token": ZITADEL_TOKEN, "token_id": "z1"},
            "grafana": {"changed": True, "token": GRAFANA_TOKEN, "token_id": "g1"},
        }
    )
    secrets = dict(SECRETS)
    state = dict(SEEDED)
    ui = QuietUI()
    assert cli.ensure_admin_api(ui, target, answers(), secrets, state, FakeWorkdir()) is True
    assert [c[0] for c in target.calls] == ["zitadel", "grafana"]
    assert target.calls[0][2] == "admin-1\n\n"
    assert target.calls[1][2] == SECRETS["grafana_admin_password"] + "\n\n"
    assert secrets[adminapi.ZITADEL_SECRET_KEY] == ZITADEL_TOKEN
    assert secrets[adminapi.GRAFANA_SECRET_KEY] == GRAFANA_TOKEN
    assert ZITADEL_TOKEN in target.run.secrets and GRAFANA_TOKEN in target.run.secrets
    assert not any(ZITADEL_TOKEN in line or GRAFANA_TOKEN in line for line in ui.lines)


def test_valid_tokens_change_nothing_and_renew_without_an_admin_token():
    secrets = dict(
        SECRETS,
        **{adminapi.ZITADEL_SECRET_KEY: ZITADEL_TOKEN, adminapi.GRAFANA_SECRET_KEY: GRAFANA_TOKEN},
    )
    target = FakeTarget({"zitadel": {"changed": False}, "grafana": {"changed": False}}, admin="")
    assert (
        cli.ensure_admin_api(QuietUI(), target, answers(), secrets, dict(SEEDED), FakeWorkdir())
        is False
    )
    assert target.calls[0][2] == f"\n{ZITADEL_TOKEN}\n"
    assert target.calls[1][2].endswith(f"\n{GRAFANA_TOKEN}\n")


def test_no_admin_token_and_no_account_yet_warns_and_still_does_grafana():
    ui = QuietUI()
    target = FakeTarget(
        {"grafana": {"changed": True, "token": GRAFANA_TOKEN, "token_id": "g1"}}, admin=""
    )
    assert cli.ensure_admin_api(ui, target, answers(), dict(SECRETS), dict(SEEDED), FakeWorkdir())
    assert [c[0] for c in target.calls] == ["grafana"]
    assert any("ZITADEL_SEED_PAT" in line for line in ui.lines)


def test_without_monitoring_only_zitadel_and_a_failure_does_not_stop_the_install():
    a = answers()
    a["observability"] = {"enabled": False}
    ui = QuietUI()
    state = dict(SEEDED)
    target = FakeTarget({}, codes={"zitadel": 1})
    assert cli.ensure_admin_api(ui, target, a, dict(SECRETS), state, FakeWorkdir()) is False
    assert [c[0] for c in target.calls] == ["zitadel"]
    assert "admin_api" not in state
    assert any("501" in line for line in ui.lines)


def test_nothing_before_the_seed():
    target = FakeTarget({})
    assert (
        cli.ensure_admin_api(QuietUI(), target, answers(), dict(SECRETS), {}, FakeWorkdir())
        is False
    )
    assert target.calls == []


# -- the instance admin token, once Zitadel's one-time token has expired ------

EXPIRED = {"seed_pat_expires": "2020-01-01T00:00:00Z"}
ACCOUNT = {"admin_api": {"zitadel": {"expires": "2099-01-01T00:00:00Z"}}}


def admin_target(tmp_path, monkeypatch, secrets, state, one_time="one-time-token"):
    from installer.targets.base import DeployError

    target = make_compose_target(tmp_path, secrets)
    target.ctx.state = state
    target.run = FakeRunner()

    def read_admin_pat():
        if one_time is None:
            raise DeployError("not there")
        return one_time

    monkeypatch.setattr(target, "read_admin_pat", read_admin_pat)
    monkeypatch.delenv("ZITADEL_SEED_PAT", raising=False)
    return target


def test_stored_token_only_while_it_lasts():
    secrets = {adminapi.ZITADEL_SECRET_KEY: ZITADEL_TOKEN}
    assert adminapi.stored_zitadel_token(secrets, ACCOUNT) == ZITADEL_TOKEN
    old = {"admin_api": {"zitadel": {"expires": "2020-01-01T00:00:00Z"}}}
    assert adminapi.stored_zitadel_token(secrets, old) == ""
    assert adminapi.stored_zitadel_token(secrets, {}) == ""
    assert adminapi.stored_zitadel_token({}, ACCOUNT) == ""


def test_the_one_time_token_comes_first_while_valid(tmp_path, monkeypatch):
    secrets = dict(SECRETS, **{adminapi.ZITADEL_SECRET_KEY: ZITADEL_TOKEN})
    state = {"seed_pat_expires": "2099-01-01T00:00:00Z", **ACCOUNT}
    target = admin_target(tmp_path, monkeypatch, secrets, state)
    assert target.admin_token() == "one-time-token"


def test_expired_one_time_token_falls_back_to_the_admin_api_account(tmp_path, monkeypatch):
    secrets = dict(SECRETS, **{adminapi.ZITADEL_SECRET_KEY: ZITADEL_TOKEN})
    target = admin_target(tmp_path, monkeypatch, secrets, {**EXPIRED, **ACCOUNT})
    assert target.admin_token() == ZITADEL_TOKEN
    assert target.optional_admin_token() == ZITADEL_TOKEN
    assert ZITADEL_TOKEN in target.run.secrets  # redacted from the log


def test_zitadel_seed_pat_wins(tmp_path, monkeypatch):
    secrets = dict(SECRETS, **{adminapi.ZITADEL_SECRET_KEY: ZITADEL_TOKEN})
    target = admin_target(tmp_path, monkeypatch, secrets, {**EXPIRED, **ACCOUNT})
    monkeypatch.setenv("ZITADEL_SEED_PAT", "from-env")
    assert target.admin_token() == "from-env"


def test_no_admin_token_at_all_is_a_clear_error(tmp_path, monkeypatch):
    import pytest

    from installer.targets.base import DeployError

    target = admin_target(tmp_path, monkeypatch, dict(SECRETS), dict(EXPIRED))
    assert target.optional_admin_token() == ""
    with pytest.raises(DeployError, match="ZITADEL_SEED_PAT"):
        target.admin_token()


# -- what the install asked for but didn't get --------------------------------


def done_secrets():
    from installer import members

    return dict(
        SECRETS,
        **{
            members.SECRET_KEY: "members-token",
            adminapi.ZITADEL_SECRET_KEY: ZITADEL_TOKEN,
            adminapi.GRAFANA_SECRET_KEY: GRAFANA_TOKEN,
        },
    )


def test_unfinished_steps_lists_email_that_did_not_get_set_up(monkeypatch):
    from installer import sso

    monkeypatch.setattr(sso, "web_client_id", lambda a, s: "web-1")
    a = answers()
    a["email"] = {"mode": "gmail", "address": "x@gmail.com"}
    state = dict(SEEDED)
    assert any("email" in step for step in cli.unfinished_steps(a, done_secrets(), state))
    state["email"] = {"active": True}
    assert not any("email" in step for step in cli.unfinished_steps(a, done_secrets(), state))


def test_unfinished_steps_nothing_before_the_seed_or_when_all_done(monkeypatch):
    from installer import sso

    assert cli.unfinished_steps(answers(), {}, {}) == []
    monkeypatch.setattr(sso, "web_client_id", lambda a, s: "web-1")
    a = answers()
    a["email"] = {"mode": "none"}
    a["system_tools"] = {"single_sign_on": False}
    assert cli.unfinished_steps(a, done_secrets(), dict(SEEDED)) == []
    missing = cli.unfinished_steps(a, dict(SECRETS), dict(SEEDED))
    assert any("member management" in step for step in missing)
    assert any("Zitadel account" in step for step in missing)
