"""deploy/ensure_smtp.py against a fake of the parts of Zitadel's admin
API it calls (email providers and the domain policy). Pins the request
shapes (Zitadel v4 `/admin/v1/email/...`), that a re-run updates the
same provider instead of adding a second, that a failed test email
leaves the provider inactive, and that the password never appears in
output.
"""

from __future__ import annotations

import json

import httpx
import pytest

from deploy import ensure_smtp

SECRET = "abcd efgh ijkl mnop"


class FakeZitadel:
    def __init__(
        self,
        *,
        sender_must_match: bool = False,
        test_fails: bool = False,
        test_unimplemented: bool = False,
        test_by_id_unimplemented: bool = False,
    ) -> None:
        self.providers: dict[str, dict] = {}
        self.calls: list[tuple[str, str, dict | None]] = []
        self.sender_must_match = sender_must_match
        self.test_fails = test_fails
        self.test_unimplemented = test_unimplemented
        # Zitadel v4: the by-id test answers 501, the one with settings works.
        self.test_by_id_unimplemented = test_by_id_unimplemented
        self.tests_sent: list[str] = []
        self._n = 0

    def __call__(self, method, url, headers=None, json=None, timeout=None):  # noqa: A002
        path = url.split("://", 1)[1].split("/", 1)[1]
        path = "/" + path
        self.calls.append((method, path, json))
        assert headers["Authorization"] == "Bearer admin-pat"
        if path == "/admin/v1/policies/domain":
            return self._ok(
                {"policy": {"smtpSenderAddressMatchesInstanceDomain": self.sender_must_match}}
            )
        if path == "/admin/v1/email/_search":
            return self._ok({"result": list(self.providers.values())})
        if path == "/admin/v1/email/smtp" and method == "POST":
            self._n += 1
            pid = f"p{self._n}"
            self.providers[pid] = self._view(pid, json, "EMAIL_PROVIDER_INACTIVE")
            return self._ok({"id": pid})
        if path == "/admin/v1/email/smtp/_test":
            if self.test_unimplemented:
                return httpx.Response(
                    501, json={"message": "Not Implemented"}, request=httpx.Request(method, url)
                )
            # No password: Zitadel uses the provider's own (found by id).
            assert json["password"] == "" and json["id"] in self.providers
            assert json["host"] == self.providers[json["id"]]["smtp"]["host"]
            self.tests_sent.append(json["receiverAddress"])
            return self._ok({})
        if path.startswith("/admin/v1/email/smtp/") and path.endswith("/_test"):
            pid = path.split("/")[5]
            if self.test_unimplemented or self.test_by_id_unimplemented:
                return httpx.Response(
                    501, json={"message": "Not Implemented"}, request=httpx.Request(method, url)
                )
            if self.test_fails:
                return httpx.Response(
                    400,
                    json={"message": "Errors.SMTP.CouldNotAuth"},
                    request=httpx.Request(method, url),
                )
            self.tests_sent.append(json["receiverAddress"])
            assert pid in self.providers
            return self._ok({})
        if path.startswith("/admin/v1/email/smtp/") and path.endswith("/password"):
            assert method == "PUT"
            self.providers[path.split("/")[5]]["_auth"] = {"password": json["password"]}
            return self._ok({})
        if path.startswith("/admin/v1/email/smtp/") and method == "PUT":
            # A config update that carries the password breaks newer
            # Zitadels' smtp_configs projection: it goes on its own call.
            assert "plain" not in json and "password" not in json
            pid = path.split("/")[5]
            old = self.providers[pid]
            self.providers[pid] = dict(self._view(pid, json, old["state"]), _auth=old["_auth"])
            return self._ok({})
        if path.endswith("/_activate"):
            pid = path.split("/")[4]
            for p in self.providers.values():
                p["state"] = "EMAIL_PROVIDER_INACTIVE"
            self.providers[pid]["state"] = "EMAIL_PROVIDER_ACTIVE"
            return self._ok({})
        if path.endswith("/_deactivate"):
            self.providers[path.split("/")[4]]["state"] = "EMAIL_PROVIDER_INACTIVE"
            return self._ok({})
        raise AssertionError(f"unexpected {method} {path}")

    @staticmethod
    def _ok(body: dict) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(body).encode())

    @staticmethod
    def _view(pid: str, body: dict, state: str) -> dict:
        return {
            "id": pid,
            "state": state,
            "description": body["description"],
            "smtp": {k: v for k, v in body.items() if k not in ("plain", "none", "description")},
            "_auth": body.get("plain") or body.get("none"),
        }


@pytest.fixture
def fake(monkeypatch):
    zitadel = FakeZitadel()
    monkeypatch.setattr(httpx, "request", zitadel)
    monkeypatch.setenv("ZITADEL_SEED_PAT", "admin-pat")
    for var in (
        "SWARMFORGE_SMTP_PASSWORD",
        "SWARMFORGE_SMTP_PASSWORD_FILE",
        "SWARMFORGE_SMTP_GMAIL",
        "SWARMFORGE_SMTP_HOST",
        "SWARMFORGE_SMTP_TEST_TO",
    ):
        monkeypatch.delenv(var, raising=False)
    return zitadel


@pytest.fixture
def password_file(tmp_path):
    path = tmp_path / "smtp-password"
    path.write_text(SECRET + "\n")
    return str(path)


def test_gmail_adds_tests_and_activates_one_provider(fake, password_file, capsys):
    code = ensure_smtp.main(
        ["--gmail", "me@gmail.com", "--password-file", password_file, "--test-to", "to@x.org"]
    )
    assert code == 0
    assert len(fake.providers) == 1
    provider = next(iter(fake.providers.values()))
    assert provider["state"] == "EMAIL_PROVIDER_ACTIVE"
    assert provider["description"] == "SwarmForge SMTP"
    smtp = provider["smtp"]
    assert smtp["host"] == "smtp.gmail.com:465"
    assert smtp["tls"] is True
    assert smtp["user"] == smtp["senderAddress"] == "me@gmail.com"
    assert smtp["senderName"] == "SwarmForge Studio"
    # The app password is sent without the display spaces.
    assert provider["_auth"] == {"password": "abcdefghijklmnop"}
    assert fake.tests_sent == ["to@x.org"]
    # Tested before activating.
    order = [p for _, p, _ in fake.calls]
    assert order.index("/admin/v1/email/smtp/p1/_test") < order.index(
        "/admin/v1/email/p1/_activate"
    )
    out = capsys.readouterr()
    assert "abcdefghijklmnop" not in out.out + out.err


def test_rerun_updates_the_same_provider(fake, password_file):
    assert ensure_smtp.main(["--gmail", "me@gmail.com", "--password-file", password_file]) == 0
    assert (
        ensure_smtp.main(
            ["--gmail", "me@gmail.com", "--password-file", password_file, "--sender-name", "SF"]
        )
        == 0
    )
    assert list(fake.providers) == ["p1"]
    assert fake.providers["p1"]["smtp"]["senderName"] == "SF"
    assert fake.providers["p1"]["state"] == "EMAIL_PROVIDER_ACTIVE"
    # Already active: not activated a second time.
    assert [p for _, p, _ in fake.calls].count("/admin/v1/email/p1/_activate") == 1


def test_an_update_sets_the_password_through_its_own_call(fake, password_file, tmp_path):
    assert ensure_smtp.main(["--gmail", "me@gmail.com", "--password-file", password_file]) == 0
    new_password = tmp_path / "new"
    new_password.write_text("qrst uvwx yzab cdef\n")
    assert ensure_smtp.main(["--gmail", "me@gmail.com", "--password-file", str(new_password)]) == 0
    assert fake.providers["p1"]["_auth"] == {"password": "qrstuvwxyzabcdef"}
    assert ("PUT", "/admin/v1/email/smtp/p1/password") in [(m, p) for m, p, _ in fake.calls]


def test_a_zitadel_without_the_test_call_still_activates(fake, password_file, capsys):
    fake.test_unimplemented = True
    code = ensure_smtp.main(
        ["--gmail", "me@gmail.com", "--password-file", password_file, "--test-to", "t@x.org"]
    )
    assert code == 0
    assert fake.providers["p1"]["state"] == "EMAIL_PROVIDER_ACTIVE"
    assert "can't send a test email" in capsys.readouterr().out


def test_zitadel_v4_tests_through_the_call_that_takes_the_settings(
    fake, password_file, capsys
):
    fake.test_by_id_unimplemented = True
    code = ensure_smtp.main(
        ["--gmail", "me@gmail.com", "--password-file", password_file, "--test-to", "t@x.org"]
    )
    assert code == 0
    assert fake.tests_sent == ["t@x.org"]
    assert fake.providers["p1"]["state"] == "EMAIL_PROVIDER_ACTIVE"
    out = capsys.readouterr().out
    assert "Test email sent." in out and "can't send" not in out


def test_failed_test_email_leaves_it_inactive_and_redacts(fake, password_file, monkeypatch, capsys):
    fake.test_fails = True
    code = ensure_smtp.main(
        ["--gmail", "me@gmail.com", "--password-file", password_file, "--test-to", "t@x.org"]
    )
    assert code == 1
    assert fake.providers["p1"]["state"] == "EMAIL_PROVIDER_INACTIVE"
    err = capsys.readouterr().err
    assert "CouldNotAuth" in err
    assert "abcdefghijklmnop" not in err


def test_password_from_env_and_generic_server(fake, monkeypatch):
    monkeypatch.setenv("SWARMFORGE_SMTP_PASSWORD", "s3cret pass")
    code = ensure_smtp.main(
        ["--host", "mail.example.com:587", "--user", "mailer", "--sender", "no-reply@example.com"]
    )
    assert code == 0
    provider = fake.providers["p1"]
    assert provider["smtp"]["host"] == "mail.example.com:587"
    # Only Gmail app passwords lose their spaces.
    assert provider["_auth"] == {"password": "s3cret pass"}


def test_no_user_means_no_auth(fake):
    code = ensure_smtp.main(["--host", "relay:25", "--user", "", "--sender", "a@b.c", "--no-tls"])
    assert code == 0
    assert fake.providers["p1"]["_auth"] == {}
    assert fake.providers["p1"]["smtp"]["tls"] is False


@pytest.mark.parametrize(
    "argv, message",
    [
        (["--host", "mail.example.com", "--sender", "a@b.c", "--user", ""], "needs a port"),
        (["--sender", "a@b.c"], "--gmail, or --host"),
        (["--gmail", "me@gmail.com"], "no mail password"),
    ],
)
def test_bad_input_is_refused_before_any_change(fake, argv, message, capsys):
    assert ensure_smtp.main(argv) == 1
    assert message in capsys.readouterr().err
    assert fake.providers == {}


def test_sender_domain_policy_is_explained(fake, password_file, capsys):
    fake.sender_must_match = True
    assert ensure_smtp.main(["--gmail", "me@gmail.com", "--password-file", password_file]) == 1
    assert "only sends from its own domain" in capsys.readouterr().err
    assert fake.providers == {}


def test_disable_turns_it_off(fake, password_file):
    ensure_smtp.main(["--gmail", "me@gmail.com", "--password-file", password_file])
    assert ensure_smtp.main(["--disable"]) == 0
    assert fake.providers["p1"]["state"] == "EMAIL_PROVIDER_INACTIVE"


def test_needs_an_admin_token(fake, monkeypatch, password_file):
    monkeypatch.delenv("ZITADEL_SEED_PAT")
    assert ensure_smtp.main(["--gmail", "me@gmail.com", "--password-file", password_file]) == 1
    assert fake.calls == []
