"""deploy/ensure_members_account.py against a fake of the parts of
Zitadel it calls: the service account, its instance role and its
Personal Access Tokens. Pins when a new token is made (missing, invalid,
about to expire, --force) and when nothing changes, that the account
can renew its own token without an admin token, that --revoke-others
leaves exactly the new token, and where the token is written.
"""

from __future__ import annotations

import base64
import json
import stat
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from deploy import ensure_members_account as ema

ADMIN = "admin-pat"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


class FakeZitadel:
    """Tokens: ADMIN (instance owner, unless `admin_valid` is False) and
    the PATs it has handed out to the service account."""

    def __init__(self, *, admin_valid: bool = True, self_can_renew: bool = True) -> None:
        self.admin_valid = admin_valid
        self.self_can_renew = self_can_renew
        self.account: dict | None = None
        self.role: list[str] = []
        self.pats: dict[str, dict] = {}  # token -> {"id", "expirationDate"}
        self.calls: list[tuple[str, str, str]] = []
        self._n = 0

    # helpers for tests
    def add_account(self) -> None:
        self.account = {"userId": "u-members", "details": {"resourceOwner": "org-zitadel"}}
        self.role = [ema.ROLE]

    def add_pat(self, token: str, days: float) -> None:
        self._n += 1
        expires = datetime.now(timezone.utc) + timedelta(days=days)
        self.pats[token] = {"id": f"pat{self._n}", "expirationDate": _iso(expires)}

    def _who(self, bearer: str) -> str | None:
        if bearer == ADMIN:
            return "admin" if self.admin_valid else None
        pat = self.pats.get(bearer)
        if pat and datetime.fromisoformat(pat["expirationDate"][:19]) > datetime.now():
            return "members"
        return None

    def __call__(self, method, url, headers=None, json=None, timeout=None):  # noqa: A002
        path = "/" + url.split("://", 1)[1].split("/", 1)[1]
        bearer = headers["Authorization"].removeprefix("Bearer ")
        who = self._who(bearer)
        self.calls.append((method, path, who or "-"))
        request = httpx.Request(method, url)
        if who is None:
            return httpx.Response(401, json={"message": "invalid token"}, request=request)
        if path == "/auth/v1/users/me":
            if who != "members":
                return httpx.Response(
                    200, json={"user": {"id": "admin", "userName": "zitadel-admin"}}
                )
            return httpx.Response(
                200,
                json={
                    "user": {
                        "id": self.account["userId"],
                        "userName": ema.USERNAME,
                        "details": {"resourceOwner": "org-zitadel"},
                    }
                },
            )
        if path == "/v2/users":
            assert who == "admin"
            return httpx.Response(200, json={"result": [self.account] if self.account else []})
        if path == "/management/v1/users/machine":
            assert who == "admin" and json["userName"] == ema.USERNAME
            self.account = {"userId": "u-members", "details": {"resourceOwner": "org-zitadel"}}
            return httpx.Response(200, json=self.account)
        if path == "/admin/v1/members":
            assert who == "admin"
            if self.role:
                return httpx.Response(409, json={"message": "exists"}, request=request)
            self.role = json["roles"]
            return httpx.Response(200, json={})
        if path.startswith("/admin/v1/members/"):
            self.role = json["roles"]
            return httpx.Response(200, json={})
        if path.startswith("/management/v1/users/u-members/pats"):
            assert headers.get("x-zitadel-orgid") == "org-zitadel"
            if who == "members" and not self.self_can_renew and not path.endswith("/_search"):
                return httpx.Response(403, json={"message": "no"}, request=request)
            if path.endswith("/_search"):
                return httpx.Response(200, json={"result": list(self.pats.values())})
            if method == "POST":
                self._n += 1
                token = f"new-token-{self._n}"
                self.pats[token] = {"id": f"pat{self._n}", "expirationDate": json["expirationDate"]}
                return httpx.Response(200, json={"tokenId": f"pat{self._n}", "token": token})
            if method == "DELETE":
                token_id = path.rsplit("/", 1)[1]
                self.pats = {t: p for t, p in self.pats.items() if p["id"] != token_id}
                return httpx.Response(200, json={})
        raise AssertionError(f"unexpected {method} {path}")


@pytest.fixture
def zitadel(monkeypatch):
    fake = FakeZitadel()
    monkeypatch.setattr(ema.httpx, "request", fake)
    monkeypatch.delenv("ZITADEL_SEED_PAT", raising=False)
    monkeypatch.delenv("SWARMFORGE_MEMBERS_TOKEN", raising=False)
    return fake


def run_json(monkeypatch, capsys, *args, admin=ADMIN, current=""):
    if admin:
        monkeypatch.setenv("ZITADEL_SEED_PAT", admin)
    else:
        monkeypatch.delenv("ZITADEL_SEED_PAT", raising=False)
    monkeypatch.setenv("SWARMFORGE_MEMBERS_TOKEN", current)
    ema.main(["--json", "--if-needed", "--revoke-others", *args])
    out = capsys.readouterr()
    lines = out.out.strip().splitlines()
    assert len(lines) == 1, out.out  # stdout holds only the result
    return json.loads(lines[0]), out.err


def test_first_run_creates_the_account_its_role_and_one_token(zitadel, monkeypatch, capsys):
    result, err = run_json(monkeypatch, capsys)
    assert result["changed"] is True and result["renewed_by"] == "admin"
    assert zitadel.account and zitadel.role == [ema.ROLE]
    assert list(zitadel.pats) == [result["token"]]
    assert result["token_id"] == zitadel.pats[result["token"]]["id"]
    assert result["token"] not in err


def test_a_valid_token_far_from_expiry_changes_nothing(zitadel, monkeypatch, capsys):
    zitadel.add_account()
    zitadel.add_pat("current", days=200)
    result, _ = run_json(monkeypatch, capsys, current="current")
    assert result["changed"] is False and "token" not in result
    assert result["expires"].startswith(
        (datetime.now(timezone.utc) + timedelta(days=200)).strftime("%Y")
    )
    assert list(zitadel.pats) == ["current"]
    # Nothing was asked of the admin token at all.
    assert all(who != "admin" for _, _, who in zitadel.calls)


def test_a_token_about_to_expire_is_renewed_and_the_old_one_removed(zitadel, monkeypatch, capsys):
    zitadel.add_account()
    zitadel.add_pat("current", days=10)
    result, _ = run_json(monkeypatch, capsys, current="current")
    assert result["changed"] is True
    assert list(zitadel.pats) == [result["token"]]


def test_without_an_admin_token_the_account_renews_its_own(zitadel, monkeypatch, capsys):
    zitadel.add_account()
    zitadel.add_pat("current", days=10)
    result, _ = run_json(monkeypatch, capsys, admin="", current="current")
    assert result["changed"] is True and result["renewed_by"] == "self"
    assert list(zitadel.pats) == [result["token"]]


def test_if_zitadel_wont_let_the_account_renew_itself_it_says_so(zitadel, monkeypatch, capsys):
    zitadel.self_can_renew = False
    zitadel.add_account()
    zitadel.add_pat("current", days=10)
    with pytest.raises(SystemExit) as exc:
        run_json(monkeypatch, capsys, admin="", current="current")
    assert exc.value.code == 1
    assert "ZITADEL_SEED_PAT" in capsys.readouterr().err
    assert list(zitadel.pats) == ["current"]


def test_a_refused_admin_token_falls_back_to_the_accounts_own(zitadel, monkeypatch, capsys):
    zitadel.admin_valid = False
    zitadel.add_account()
    zitadel.add_pat("current", days=100)
    result, err = run_json(monkeypatch, capsys, "--force", current="current")
    assert result["renewed_by"] == "self"
    assert "refused the admin token" in err
    assert list(zitadel.pats) == [result["token"]]


def test_a_lost_or_revoked_token_is_replaced_with_the_admin_token(zitadel, monkeypatch, capsys):
    zitadel.add_account()
    zitadel.add_pat("someone-elses-old-copy", days=200)
    result, err = run_json(monkeypatch, capsys, current="revoked-token")
    assert result["changed"] is True and result["renewed_by"] == "admin"
    assert "no longer signs in" in err
    # The leftover token is gone: only the new one works.
    assert list(zitadel.pats) == [result["token"]]


def test_no_valid_token_and_no_admin_token_is_a_clear_error(zitadel, monkeypatch, capsys):
    zitadel.add_account()
    with pytest.raises(SystemExit) as exc:
        run_json(monkeypatch, capsys, admin="", current="")
    assert "ZITADEL_SEED_PAT" in str(exc.value)


def test_out_mode_still_needs_the_admin_token_and_writes_a_private_file(
    zitadel, monkeypatch, tmp_path
):
    out = tmp_path / "m" / "members.pat"
    with pytest.raises(SystemExit):
        ema.main(["--out", str(out)])
    monkeypatch.setenv("ZITADEL_SEED_PAT", ADMIN)
    ema.main(["--out", str(out)])
    token = out.read_text().strip()
    assert token in zitadel.pats
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    # Without --if-needed every run adds a token (the dev stack's old way).
    ema.main(["--out", str(out), "--world-readable"])
    assert len(zitadel.pats) == 2
    assert stat.S_IMODE(out.stat().st_mode) == 0o644
    # --if-needed reads the file it writes: a fresh token stays.
    before = out.read_text()
    ema.main(["--out", str(out), "--if-needed"])
    assert out.read_text() == before


class FakeKube:
    def __init__(self) -> None:
        self.secret: dict | None = None
        self.patches: list[dict] = []

    def get(self, url):
        assert url.endswith("/api/v1/namespaces/sf/secrets/members")
        if self.secret is None:
            return httpx.Response(404, request=httpx.Request("GET", url))
        return httpx.Response(200, json=self.secret, request=httpx.Request("GET", url))

    def post(self, url, json):  # noqa: A002
        assert url.endswith("/api/v1/namespaces/sf/secrets") and self.secret is None
        self.secret = dict(json, metadata=dict(json["metadata"], resourceVersion="1"))
        return httpx.Response(201, json=self.secret, request=httpx.Request("POST", url))

    def put(self, url, json):  # noqa: A002
        assert json["metadata"]["resourceVersion"] == self.secret["metadata"]["resourceVersion"]
        self.secret = dict(json, metadata=dict(json["metadata"], resourceVersion="2"))
        return httpx.Response(200, json=self.secret, request=httpx.Request("PUT", url))

    def patch(self, url, content, headers):
        assert url.endswith("/apis/apps/v1/namespaces/sf/deployments/api")
        assert headers["Content-Type"] == "application/strategic-merge-patch+json"
        self.patches.append(json.loads(content))
        return httpx.Response(200, json={}, request=httpx.Request("PATCH", url))


def test_kubernetes_secret_mode_creates_then_keeps_then_renews(zitadel, monkeypatch, tmp_path):
    sa = tmp_path / "sa"
    sa.mkdir()
    (sa / "namespace").write_text("sf")
    (sa / "token").write_text("sa-token")
    (sa / "ca.crt").write_text("ca")
    monkeypatch.setattr(ema, "SERVICE_ACCOUNT_DIR", sa)
    kube = FakeKube()
    monkeypatch.setattr(ema.httpx, "Client", lambda **kwargs: kube)
    monkeypatch.setenv("ZITADEL_SEED_PAT", ADMIN)
    args = ["--k8s-secret", "members", "--k8s-rollout", "api", "--if-needed", "--revoke-others"]

    ema.main(args)
    token = base64.b64decode(kube.secret["data"]["token"]).decode()
    assert token in zitadel.pats and len(kube.patches) == 1
    token_id = zitadel.pats[token]["id"]
    assert kube.patches[0]["spec"]["template"]["metadata"]["annotations"] == {
        ema.ROLLOUT_ANNOTATION: token_id
    }
    # Again: valid, so no new token and no restart (even without the admin token).
    monkeypatch.delenv("ZITADEL_SEED_PAT")
    ema.main(args)
    assert len(kube.patches) == 1 and list(zitadel.pats) == [token]
    # Forced: renewed by the account itself, Secret updated in place.
    ema.main([*args, "--force"])
    new = base64.b64decode(kube.secret["data"]["token"]).decode()
    assert new != token and list(zitadel.pats) == [new]
    assert kube.secret["metadata"]["resourceVersion"] == "2" and len(kube.patches) == 2


def test_zitadels_nanosecond_times_are_read():
    assert ema._parse_time("2027-01-02T03:04:05.123456789Z") == datetime(
        2027, 1, 2, 3, 4, 5, 123456, tzinfo=timezone.utc
    )
    assert ema._parse_time("2027-01-02T03:04:05Z").year == 2027


def test_the_admin_api_account_has_its_own_name_role_and_token_env(
    zitadel, monkeypatch, capsys
):
    monkeypatch.setenv("ZITADEL_SEED_PAT", ADMIN)
    monkeypatch.setenv("SWARMFORGE_MEMBERS_TOKEN", "not-this-one")
    monkeypatch.setenv("SWARMFORGE_ADMIN_API_TOKEN", "")
    try:
        ema.main(["--account", "admin", "--json", "--if-needed", "--revoke-others"])
        result = json.loads(capsys.readouterr().out.strip())
        assert ema.USERNAME == "swarmforge-admin-api"
        assert zitadel.role == ["IAM_OWNER"]
        assert result["changed"] is True and result["token"].startswith("new-token")
    finally:
        ema.use_account("members")
    assert ema.USERNAME == "swarmforge-members" and ema.ROLE == "IAM_USER_MANAGER"
