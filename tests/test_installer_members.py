"""The installer's member-management step (installer/members.py): what
it hands the API on each target, when the API is restarted, and that a
failure doesn't stop the install."""

from __future__ import annotations

import json
import re
import stat
import subprocess
import time

import yaml

from installer import cli, members, render
from installer.state import Workdir
from tests.test_installer_email import FakeWorkdir, QuietUI
from tests.test_installer_render import CHART, COMPOSE, IMAGES, REPO, SECRETS, STATE, answers

TOKEN = "members-token-abcdef"


def test_compose_mounts_the_token_directory_into_the_api():
    prod = yaml.safe_load((COMPOSE / "docker-compose.prod.yml").read_text())
    api = prod["services"]["api"]
    path = api["environment"]["SWARMFORGE_ZITADEL_API_TOKEN_PATH"]
    assert path == "/run/secrets/zitadel-members/" + members.FILE_NAME
    assert api["environment"]["SWARMFORGE_ZITADEL_API_URL"] == "http://zitadel:8080"
    mounts = [v for v in api["volumes"] if isinstance(v, dict) and v.get("type") == "bind"]
    assert {
        "type": "bind",
        "source": "${SWARMFORGE_WORKDIR:?}/zitadel-members",
        "target": "/run/secrets/zitadel-members",
        "read_only": True,
    } in mounts


def make_compose_target(tmp_path, secrets):
    from installer.targets.base import Context
    from installer.targets.docker import ComposeTarget

    ctx = Context(
        ui=None,
        runner=None,
        workdir=Workdir(tmp_path),
        answers=answers(),
        secrets=secrets,
        state=STATE,
        host=None,
        repo=REPO,
        images=IMAGES,
    )
    return ComposeTarget(ctx)


def test_compose_target_writes_the_token_for_the_api_only(tmp_path):
    tmp_path.chmod(0o700)
    secrets = dict(SECRETS)
    target = make_compose_target(tmp_path, secrets)
    target.write_files()
    directory = tmp_path / "zitadel-members"
    assert directory.is_dir() and not (directory / members.FILE_NAME).exists()
    secrets[members.SECRET_KEY] = TOKEN
    target.write_files()
    path = directory / members.FILE_NAME
    assert path.read_text().strip() == TOKEN
    # The container's own user reads it; the work directory around it stays private.
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o700
    assert TOKEN not in (tmp_path / "swarmforge.env").read_text()
    del secrets[members.SECRET_KEY]
    target.write_files()
    assert not path.exists()


def test_kubernetes_gets_the_token_in_the_secret_and_its_id_in_the_values():
    a = answers(target="k3s")
    assert "zitadel-members-token" not in render.kubernetes_secret(a, SECRETS, "ns")["stringData"]
    secret = render.kubernetes_secret(a, dict(SECRETS, **{members.SECRET_KEY: TOKEN}), "ns")
    assert secret["stringData"]["zitadel-members-token"] == TOKEN
    values = render.helm_values(a, dict(STATE, members={"token_id": "pat-7"}), IMAGES)
    assert values["members"] == {"configure": False, "tokenRevision": "pat-7"}
    assert TOKEN not in json.dumps(values)
    assert render.helm_values(a, STATE, IMAGES)["members"]["tokenRevision"] == ""


def test_the_chart_mounts_the_key_the_installer_writes():
    app = (CHART / "templates" / "app.yaml").read_text()
    assert "key: zitadel-members-token" in app
    assert "mountPath: /run/secrets/zitadel-members" in app
    assert "value: /run/secrets/zitadel-members/members.pat" in app
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert values["members"]["configure"] is False
    job = (CHART / "templates" / "members.yaml").read_text()
    assert "deploy.ensure_members_account" in job and "--if-needed" in job
    # The Job may touch its own Secret and the api Deployment, nothing else.
    assert re.search(r"resourceNames: \[\{\{ \.Values\.members\.secretName \| quote \}\}\]", job)
    assert 'resourceNames: ["api"]' in job


def test_the_shell_reads_both_tokens_from_stdin():
    out = subprocess.run(
        ["sh", "-c", members.MEMBERS_SHELL.replace("exec python -m", "echo"), "members", "--json"],
        input="admin-x\ncurrent-y\n",
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "deploy.ensure_members_account --json"
    # Neither token is on the command line.
    assert "admin-x" not in members.MEMBERS_SHELL


def test_script_args(monkeypatch):
    monkeypatch.delenv("SWARMFORGE_MEMBERS_RENEW_DAYS", raising=False)
    assert members.script_args() == ["--json", "--if-needed", "--revoke-others"]
    monkeypatch.setenv("SWARMFORGE_MEMBERS_RENEW_DAYS", "400")
    assert members.script_args(force=True)[-3:] == ["--renew-days", "400", "--force"]


def test_admin_token_usable_only_within_its_day():
    now = time.time()
    soon = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 3600))
    past = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 60))
    assert members.admin_token_usable({"seed_pat_expires": soon}, now)
    assert not members.admin_token_usable({"seed_pat_expires": past}, now)
    assert not members.admin_token_usable({}, now)


class FakeRunner:
    def __init__(self) -> None:
        self.secrets: list[str] = []

    def add_secrets(self, values):
        self.secrets.extend(values)

    def redact(self, text):
        for value in self.secrets:
            text = text.replace(value, "***")
        return text


class FakeTarget:
    def __init__(self, result: dict | None, code: int = 0, admin: str = "admin-1") -> None:
        self.result = result
        self.code = code
        self.admin = admin
        self.run = FakeRunner()
        self.inputs: list[tuple[list[str], str]] = []

    def optional_admin_token(self):
        return self.admin

    def run_members_setup(self, args, input_text):
        self.inputs.append((args, input_text))
        stdout = json.dumps(self.result) + "\n" if self.result else ""
        return subprocess.CompletedProcess(args, self.code, stdout, "Found service account\n")


def test_a_new_token_is_kept_and_the_api_restarted():
    result = {
        "changed": True,
        "user_id": "u1",
        "token_id": "pat1",
        "expires": "2027-12-01T00:00:00Z",
        "token": TOKEN,
        "renewed_by": "admin",
    }
    target, secrets, state, workdir = FakeTarget(result), dict(SECRETS), {}, FakeWorkdir()
    ui = QuietUI()
    assert cli.ensure_members(ui, target, secrets, state, workdir) is True
    assert secrets[members.SECRET_KEY] == TOKEN
    assert state["members"]["token_id"] == "pat1" and TOKEN not in json.dumps(state)
    assert workdir.saved_secrets[-1][members.SECRET_KEY] == TOKEN
    assert target.inputs[0][1] == "admin-1\n\n"
    assert TOKEN in target.run.secrets  # never reaches the log
    assert not any(TOKEN in line for line in ui.lines)


def test_a_valid_token_changes_nothing():
    secrets = dict(SECRETS, **{members.SECRET_KEY: TOKEN})
    state = {"members": {"token_id": "pat1", "user_id": "u1"}}
    target = FakeTarget({"changed": False, "user_id": "u1", "expires": "2027-12-01T00:00:00Z"})
    assert cli.ensure_members(QuietUI(), target, secrets, state, FakeWorkdir()) is False
    assert target.inputs[0][1] == f"admin-1\n{TOKEN}\n"
    assert secrets[members.SECRET_KEY] == TOKEN and state["members"]["token_id"] == "pat1"
    assert members.token_revision(state) == "pat1"


def test_a_failure_warns_and_does_not_stop_the_install():
    ui = QuietUI()
    state: dict = {}
    target = FakeTarget(None, code=1, admin="")
    assert cli.ensure_members(ui, target, dict(SECRETS), state, FakeWorkdir()) is False
    assert "members" not in state
    assert any("ZITADEL_SEED_PAT" in line for line in ui.lines)


def test_rotate_flag_forces_a_new_token():
    target = FakeTarget({"changed": False, "user_id": "u1"})
    cli.ensure_members(QuietUI(), target, dict(SECRETS), {}, FakeWorkdir(), force=True)
    assert "--force" in target.inputs[0][0]
    assert cli.parse_args(["install", "--rotate-members-token"]).rotate_members_token
