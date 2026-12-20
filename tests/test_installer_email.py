"""The installer's email step (installer/mailserver.py and the
`email` answers): what it asks Zitadel for, when it runs, and which
invitation mode the API gets on each target."""

from __future__ import annotations

import pytest

from installer import cli, config, mailserver, render
from installer.targets.base import DeployError
from tests.test_installer_render import IMAGES, SECRETS, STATE, answers

GMAIL = {"email": {"mode": "gmail", "address": "me@gmail.com", "test_to": "t@example.com"}}


def test_email_is_off_by_default_and_invitations_are_links(tmp_path):
    a = answers()
    assert a["email"]["mode"] == "none"
    assert config.validate(a) == []
    assert not mailserver.wanted(a)
    env = render.compose_env(a, SECRETS, STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_MEMBER_INVITES"] == "link"
    values = render.helm_values(answers(target="k3s"), STATE, IMAGES)
    assert values["api"]["memberInvites"] == "link"
    assert "smtp-password" not in render.kubernetes_secret(a, SECRETS, "ns")["stringData"]


def test_gmail_answers_give_the_setup_arguments():
    a = answers(**GMAIL)
    assert config.validate(a) == []
    assert mailserver.setup_args(a) == [
        "--gmail",
        "me@gmail.com",
        "--sender-name",
        "SwarmForge Studio",
        "--test-to",
        "t@example.com",
    ]


def test_other_server_arguments():
    a = answers(
        email={
            "mode": "smtp",
            "host": "mail.example.com:587",
            "user": "mailer",
            "sender": "no-reply@example.com",
            "reply_to": "help@example.com",
        }
    )
    assert config.validate(a) == []
    assert mailserver.setup_args(a) == [
        "--host",
        "mail.example.com:587",
        "--user",
        "mailer",
        "--sender",
        "no-reply@example.com",
        "--sender-name",
        "SwarmForge Studio",
        "--reply-to",
        "help@example.com",
    ]


@pytest.mark.parametrize(
    "email, problem",
    [
        ({"mode": "fax"}, "email.mode"),
        ({"mode": "gmail", "address": "nope"}, "email.address"),
        ({"mode": "smtp", "host": "mail.example.com", "sender": "a@b.co"}, "email.host"),
        ({"mode": "smtp", "host": "m:25", "sender": "x"}, "email.sender"),
        ({"mode": "gmail", "address": "a@b.co", "test_to": "x"}, "email.test_to"),
    ],
)
def test_email_answers_are_checked(email, problem):
    assert any(problem in e for e in config.validate(answers(email=email)))


def test_applies_once_and_again_only_when_something_changed():
    a = answers(**GMAIL)
    secrets = dict(SECRETS, smtp_password="abcd efgh ijkl mnop")
    state: dict = {}
    assert mailserver.needs_apply(a, secrets, state) == "enable"
    mailserver.mark_applied(a, secrets, state, "enable")
    assert mailserver.member_invites(state) == "email"
    assert mailserver.needs_apply(a, secrets, state) is None
    # A different test address alone doesn't re-run it.
    retest = answers(email=dict(GMAIL["email"], test_to="x@y.co"))
    assert mailserver.needs_apply(retest, secrets, state) is None
    # A new password or sender does. Only secrets holds the password;
    # state has nothing derived from it.
    assert mailserver.needs_apply(a, dict(secrets, smtp_password="other"), state) == "enable"
    assert secrets["smtp_password_applied"] == "abcd efgh ijkl mnop"
    assert state["email"]["fingerprint"] == mailserver.fingerprint(a)
    other_sender = answers(email=dict(GMAIL["email"], address="other@gmail.com"))
    assert mailserver.needs_apply(other_sender, secrets, state) == "enable"
    # Turned off in the answers: disable once.
    off = answers()
    assert mailserver.needs_apply(off, secrets, state) == "disable"
    mailserver.mark_applied(off, secrets, state, "disable")
    assert mailserver.member_invites(state) == "link"
    assert mailserver.needs_apply(off, secrets, state) is None
    assert "smtp_password_applied" not in secrets


def test_the_password_reaches_the_kubernetes_secret_only_when_given():
    secrets = dict(SECRETS, smtp_password="pw-123456")
    data = render.kubernetes_secret(answers(target="k3s"), secrets, "ns")["stringData"]
    assert data["smtp-password"] == "pw-123456"


class FakeTarget:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[list[str], str]] = []
        self.fail = fail

    def configure_email(self, args, password):
        self.calls.append((args, password))
        if self.fail:
            raise DeployError("the email setup step failed (see above)")


class FakeWorkdir:
    def __init__(self) -> None:
        self.saved: list[dict] = []
        self.saved_secrets: list[dict] = []

    def save_state(self, state):
        self.saved.append(dict(state))

    def save_secrets(self, secrets):
        self.saved_secrets.append(dict(secrets))


class QuietUI:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __getattr__(self, name):
        return lambda text="": self.lines.append(f"{name}: {text}")


def test_apply_email_sets_it_up_and_asks_for_an_api_restart():
    a = answers(**GMAIL)
    secrets = dict(SECRETS, smtp_password="app-password-1")
    state: dict = {}
    target, workdir = FakeTarget(), FakeWorkdir()
    assert cli.apply_email(QuietUI(), target, a, secrets, state, workdir) is True
    assert target.calls == [(mailserver.setup_args(a), "app-password-1")]
    assert state["email"]["active"] is True
    assert workdir.saved
    assert workdir.saved_secrets[-1]["smtp_password_applied"] == "app-password-1"
    # Nothing changed: no call, no restart.
    assert cli.apply_email(QuietUI(), target, a, secrets, state, workdir) is False
    assert len(target.calls) == 1


def test_a_failed_email_setup_keeps_links_and_does_not_stop_the_install():
    a = answers(**GMAIL)
    state: dict = {}
    ui = QuietUI()
    target = FakeTarget(fail=True)
    secrets = dict(SECRETS, smtp_password="x" * 16)
    assert cli.apply_email(ui, target, a, secrets, state, FakeWorkdir()) is False
    assert "email" not in state
    assert mailserver.member_invites(state) == "link"
    assert any("ZITADEL_SEED_PAT" in line for line in ui.lines)


def test_turning_it_off_runs_disable_without_a_password():
    state = {"email": {"active": True, "fingerprint": "x"}}
    target = FakeTarget()
    assert cli.apply_email(QuietUI(), target, answers(), SECRETS, state, FakeWorkdir()) is True
    assert target.calls == [(["--disable"], "")]
    assert state["email"] == {"active": False}


def test_noninteractive_gmail_needs_the_password(monkeypatch):
    from installer import questions
    from installer.ui import UI, MissingAnswer

    monkeypatch.delenv("SWARMFORGE_SMTP_PASSWORD", raising=False)
    ui = UI(interactive=False)
    a = answers(**GMAIL)
    with pytest.raises(MissingAnswer):
        questions.ask_email(ui, a, {})
    provided: dict = {}
    monkeypatch.setenv("SWARMFORGE_SMTP_PASSWORD", "abcd efgh ijkl mnop")
    questions.ask_email(ui, a, provided)
    assert provided["smtp_password"] == "abcd efgh ijkl mnop"
    # A password kept from an earlier run is enough.
    monkeypatch.delenv("SWARMFORGE_SMTP_PASSWORD")
    provided = {}
    questions.ask_email(ui, a, provided, {"smtp_password": "kept"})
    assert provided == {}


# -- Grafana's own mail server: the backup path for alert email -------------------


def test_grafana_gets_the_gmail_server_so_it_can_email_alerts(tmp_path):
    a = answers(**GMAIL)
    secrets = {**SECRETS, "smtp_password": "abcd efgh ijkl mnop"}
    env = render.compose_env(a, secrets, STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_GRAFANA_SMTP_ENABLED"] == "true"
    assert env["SWARMFORGE_GRAFANA_SMTP_HOST"] == "smtp.gmail.com:465"
    assert env["SWARMFORGE_GRAFANA_SMTP_USER"] == "me@gmail.com"
    assert env["SWARMFORGE_GRAFANA_SMTP_PASSWORD"] == "abcd efgh ijkl mnop"
    assert env["SWARMFORGE_GRAFANA_SMTP_FROM"] == "me@gmail.com"
    render.env_file_text(env)  # a Gmail app password's spaces are fine

    values = render.helm_values(answers(target="k3s", **GMAIL), STATE, IMAGES, secrets=secrets)
    mail = values["observability"]["grafana"]["mail"]
    assert mail == {
        "enabled": True,
        "host": "smtp.gmail.com:465",
        "user": "me@gmail.com",
        "from": "me@gmail.com",
        "fromName": "SwarmForge Studio",
    }
    assert "password" not in str(mail)  # only in the Secret


def test_a_relay_without_a_login_needs_no_password():
    a = answers(email={"mode": "smtp", "host": "relay.internal:25", "sender": "alerts@example.com"})
    smtp = mailserver.grafana_smtp(a, {})
    assert smtp is not None
    assert (smtp["host"], smtp["user"], smtp["password"]) == ("relay.internal:25", "", "")


def test_no_mail_server_or_no_password_leaves_grafana_without_mail(tmp_path):
    assert mailserver.grafana_smtp(answers(), SECRETS) is None
    assert mailserver.grafana_smtp(answers(**GMAIL), {}) is None
    env = render.compose_env(answers(), SECRETS, STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_GRAFANA_SMTP_ENABLED"] == "false"
    # A password an env file can't hold leaves Grafana without mail rather
    # than stopping the install.
    quoted = {**SECRETS, "smtp_password": "it's"}
    env = render.compose_env(answers(**GMAIL), quoted, STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_GRAFANA_SMTP_ENABLED"] == "false"
    assert "SWARMFORGE_GRAFANA_SMTP_PASSWORD" not in env
