"""Sets up (idempotently) the Grafana access the system admin API needs
(app/admin/grafana.py: monitoring health, alert rules, who gets the
alerts, charts): a Grafana service account `swarmforge-admin-api` with
the Admin role, and a token for it that the API reads from a file
(SWARMFORGE_GRAFANA_TOKEN_PATH).

With `--if-needed` (what ./install.sh and the Helm Job use), a token
already there that Grafana still accepts is kept. Otherwise the account
is found or created and a new token made with Grafana's admin password;
`--revoke-others` then deletes the account's other tokens.

Where the token goes, as for deploy/ensure_members_account.py:
`--out FILE`, `--json` (current token from SWARMFORGE_GRAFANA_API_TOKEN,
a new one in the JSON line), or `--k8s-secret NAME` (key `token`;
`--k8s-rollout DEPLOYMENT` restarts it).

Environment:
- GRAFANA_URL: where to reach Grafana (default http://localhost:3000);
- GRAFANA_ADMIN_PASSWORD: the password of Grafana's `admin` user
  (`--stdin`: read from the first line of standard input instead, so it
  is on no command line). Needed only when a new token must be made.

Usage:
  GRAFANA_URL=http://grafana:3000 GRAFANA_ADMIN_PASSWORD=... \\
      python -m deploy.ensure_grafana_access --out /run/secrets/grafana-admin-api/token
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

from deploy.ensure_members_account import FileStore, KubernetesSecretStore

ACCOUNT = "swarmforge-admin-api"
ROLE = "Admin"
TOKEN_ENV = "SWARMFORGE_GRAFANA_API_TOKEN"
ROLLOUT_ANNOTATION = "swarmforge.io/grafana-api-token"


class GrafanaRefused(Exception):
    pass


def _log(message: str) -> None:
    print(message, file=sys.stderr)


def _base() -> str:
    return os.environ.get("GRAFANA_URL", "http://localhost:3000").rstrip("/")


def _request(
    method: str,
    path: str,
    *,
    token: str | None = None,
    password: str | None = None,
    body: dict | None = None,
    ok: tuple[int, ...] = (),
) -> tuple[int, object]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    auth = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif password is not None:
        auth = ("admin", password)
    response = httpx.request(
        method, f"{_base()}{path}", headers=headers, json=body, auth=auth, timeout=30
    )
    if response.status_code in (401, 403) and response.status_code not in ok:
        raise GrafanaRefused(f"{method} {path}: {response.status_code}")
    if response.status_code >= 400 and response.status_code not in ok:
        raise SystemExit(f"Grafana answered {response.status_code} to {method} {path}")
    return response.status_code, (response.json() if response.content else None)


def token_works(token: str) -> bool:
    if not token:
        return False
    try:
        status, _ = _request("GET", "/api/org", token=token, ok=(401, 403))
    except httpx.HTTPError:
        return False
    return status == 200


def find_or_create_account(password: str) -> int:
    _, found = _request(
        "GET", f"/api/serviceaccounts/search?query={ACCOUNT}", password=password
    )
    for account in (found or {}).get("serviceAccounts") or []:
        if account.get("name") == ACCOUNT:
            if account.get("role") != ROLE:
                _request(
                    "PATCH",
                    f"/api/serviceaccounts/{account['id']}",
                    password=password,
                    body={"role": ROLE},
                )
            _log(f"Found Grafana service account {ACCOUNT} ({account['id']})")
            return int(account["id"])
    _, created = _request(
        "POST",
        "/api/serviceaccounts",
        password=password,
        body={"name": ACCOUNT, "role": ROLE, "isDisabled": False},
    )
    account_id = int((created or {})["id"])
    _log(f"Created Grafana service account {ACCOUNT} ({account_id})")
    return account_id


def create_token(password: str, account_id: int) -> tuple[str, str]:
    _, tokens = _request("GET", f"/api/serviceaccounts/{account_id}/tokens", password=password)
    taken = {t.get("name") for t in tokens or []}
    n = len(taken) + 1
    while f"{ACCOUNT}-{n}" in taken:
        n += 1
    _, created = _request(
        "POST",
        f"/api/serviceaccounts/{account_id}/tokens",
        password=password,
        body={"name": f"{ACCOUNT}-{n}"},
    )
    created = created or {}
    _log(f"New Grafana token {created.get('name')}")
    return str(created["id"]), str(created["key"])


def revoke_other_tokens(password: str, account_id: int, keep: str) -> int:
    _, tokens = _request("GET", f"/api/serviceaccounts/{account_id}/tokens", password=password)
    removed = 0
    for token in tokens or []:
        if str(token.get("id")) != keep:
            _request(
                "DELETE",
                f"/api/serviceaccounts/{account_id}/tokens/{token['id']}",
                password=password,
                ok=(404,),
            )
            removed += 1
    if removed:
        _log(f"Removed {removed} older Grafana token(s) of {ACCOUNT}")
    return removed


class EnvStore:
    def read(self) -> str:
        return os.environ.get(TOKEN_ENV, "").strip()

    def write(self, token: str, token_id: str) -> None:
        pass


def run(store, args: argparse.Namespace, password: str) -> dict:
    current = store.read()
    if args.if_needed and not args.force and token_works(current):
        _log(f"Grafana still accepts the token of {ACCOUNT}: nothing to do.")
        return {"changed": False}
    if not password:
        raise SystemExit(
            "No Grafana admin password: the token is missing or Grafana no longer accepts it. "
            "Set GRAFANA_ADMIN_PASSWORD (or use --stdin) and run this again."
        )
    account_id = find_or_create_account(password)
    token_id, token = create_token(password, account_id)
    store.write(token, token_id)
    if args.revoke_others:
        revoke_other_tokens(password, account_id, token_id)
    return {"changed": True, "account_id": account_id, "token_id": token_id, "token": token}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--out", help="file to write the token to")
    where.add_argument("--json", action="store_true", help="print the result as one JSON line")
    where.add_argument("--k8s-secret", dest="k8s_store", metavar="NAME")
    parser.add_argument("--k8s-rollout", help="Deployment to restart after a new token")
    parser.add_argument("--world-readable", action="store_true")
    parser.add_argument("--if-needed", action="store_true", help="keep a token that still works")
    parser.add_argument("--force", action="store_true", help="always make a new token")
    parser.add_argument("--revoke-others", action="store_true")
    parser.add_argument(
        "--stdin", action="store_true", help="read the admin password from standard input"
    )
    args = parser.parse_args(argv)

    if args.stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = os.environ.get("GRAFANA_ADMIN_PASSWORD", "")

    if args.json:
        store = EnvStore()
    elif args.k8s_store:
        store = KubernetesSecretStore(args.k8s_store, args.k8s_rollout, ROLLOUT_ANNOTATION)
    else:
        store = FileStore(Path(args.out), args.world_readable)
    try:
        result = run(store, args, password)
    except GrafanaRefused as exc:
        _log(f"Grafana refused the admin password ({exc}).")
        raise SystemExit(1) from exc
    except httpx.HTTPError as exc:
        _log(f"Grafana can't be reached at {_base()}: {type(exc).__name__}")
        raise SystemExit(1) from exc
    if args.json:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
