"""deploy/ensure_grafana_access.py against a fake of Grafana's service
account API."""

from __future__ import annotations

import json

import httpx
import pytest

from deploy import ensure_grafana_access as ega

PASSWORD = "grafana-admin"


class FakeGrafana:
    def __init__(self) -> None:
        self.accounts: dict[int, dict] = {}
        self.tokens: dict[str, dict] = {}  # key -> {"id", "name", "account"}
        self._n = 0

    def __call__(self, method, url, headers=None, json=None, auth=None, timeout=None):  # noqa: A002
        path = "/" + url.split("://", 1)[1].split("/", 1)[1]
        request = httpx.Request(method, url)
        bearer = (headers or {}).get("Authorization", "").removeprefix("Bearer ")
        if auth:
            if auth != ("admin", PASSWORD):
                return httpx.Response(401, json={"message": "bad"}, request=request)
        elif bearer not in self.tokens:
            return httpx.Response(401, json={"message": "bad"}, request=request)
        if path == "/api/org":
            return httpx.Response(200, json={"id": 1}, request=request)
        if path.startswith("/api/serviceaccounts/search"):
            found = [{**a, "id": i} for i, a in self.accounts.items()]
            return httpx.Response(200, json={"serviceAccounts": found}, request=request)
        if path == "/api/serviceaccounts" and method == "POST":
            self._n += 1
            self.accounts[self._n] = {"name": json["name"], "role": json["role"]}
            return httpx.Response(201, json={"id": self._n}, request=request)
        if path.endswith("/tokens") and method == "GET":
            found = [{"id": t["id"], "name": t["name"]} for t in self.tokens.values()]
            return httpx.Response(200, json=found, request=request)
        if path.endswith("/tokens") and method == "POST":
            self._n += 1
            key = f"glsa_{self._n}"
            self.tokens[key] = {"id": self._n, "name": json["name"]}
            return httpx.Response(200, json={"id": self._n, "key": key}, request=request)
        if "/tokens/" in path and method == "DELETE":
            token_id = int(path.rsplit("/", 1)[1])
            self.tokens = {k: t for k, t in self.tokens.items() if t["id"] != token_id}
            return httpx.Response(200, json={}, request=request)
        raise AssertionError(f"unexpected {method} {path}")


@pytest.fixture
def grafana(monkeypatch):
    fake = FakeGrafana()
    monkeypatch.setattr(ega.httpx, "request", fake)
    monkeypatch.setenv("GRAFANA_ADMIN_PASSWORD", PASSWORD)
    monkeypatch.delenv(ega.TOKEN_ENV, raising=False)
    return fake


def _run(capsys, *args):
    ega.main(["--json", "--if-needed", "--revoke-others", *args])
    return json.loads(capsys.readouterr().out.strip())


def test_first_run_creates_an_admin_service_account_and_a_token(grafana, capsys):
    result = _run(capsys)
    assert result["changed"] is True
    assert list(grafana.accounts.values()) == [{"name": ega.ACCOUNT, "role": "Admin"}]
    assert list(grafana.tokens) == [result["token"]]


def test_a_working_token_is_kept(grafana, capsys, monkeypatch):
    first = _run(capsys)
    monkeypatch.setenv(ega.TOKEN_ENV, first["token"])
    assert _run(capsys) == {"changed": False}


def test_a_dead_token_is_replaced_and_old_ones_removed(grafana, capsys, monkeypatch):
    first = _run(capsys)
    monkeypatch.setenv(ega.TOKEN_ENV, "glsa_gone")
    second = _run(capsys)
    assert second["changed"] is True and second["token"] != first["token"]
    assert list(grafana.tokens) == [second["token"]]
    assert len(grafana.accounts) == 1


def test_without_the_admin_password_it_says_so(grafana, capsys, monkeypatch):
    monkeypatch.delenv("GRAFANA_ADMIN_PASSWORD")
    with pytest.raises(SystemExit) as raised:
        _run(capsys)
    assert "GRAFANA_ADMIN_PASSWORD" in str(raised.value)


def test_a_wrong_password_is_reported(grafana, capsys, monkeypatch):
    monkeypatch.setenv("GRAFANA_ADMIN_PASSWORD", "wrong")
    with pytest.raises(SystemExit):
        _run(capsys)
    assert "refused" in capsys.readouterr().err


def test_file_store(grafana, tmp_path):
    out = tmp_path / "grafana" / "token"
    ega.main(["--out", str(out), "--if-needed"])
    assert out.read_text().startswith("glsa_")
    ega.main(["--out", str(out), "--if-needed"])
    assert len(grafana.tokens) == 1
