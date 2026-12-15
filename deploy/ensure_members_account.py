"""Sets up (idempotently) what org member management (`/v1/members`,
app/api/zitadel_members.py) needs: a Zitadel service account the API
uses to invite, re-role and remove members, and a Personal Access Token
(PAT) for it that the API reads from a file.

What it creates:
- a machine user `swarmforge-members` in the org that owns the admin
  token you run it with (normally Zitadel's first org);
- an instance membership for it with the single role `IAM_USER_MANAGER`
  (manage users and their grants in every org; it can't change instance
  settings, add admins or read anything else);
- a PAT for it (365 days by default).

Where the token goes (one of):
- `--out FILE`: a file, mode 0600 (0644 with `--world-readable`, for a
  dev bind mount read by a container's own non-root user). The dev stack
  (scripts/dev_stack_up.sh) uses this.
- `--json`: one JSON line on stdout, for ./install.sh, which keeps the
  token in its secrets.json and hands it to the API itself.
- `--k8s-secret NAME`: key `token` of a Kubernetes Secret, written with
  the pod's own service account (the Helm chart's members-setup Job,
  `members.configure`). `--k8s-rollout DEPLOYMENT` then restarts that
  Deployment so it reads the new token at once.

`--if-needed` (what the installer and the Helm Job use) first checks the
token already there: when it still signs in as the service account and
none of the account's tokens expires within `--renew-days` (30), nothing
changes. Otherwise a new token is made: with the admin token when one
is given and accepted, else with the current token itself (the account
may renew its own token while that one is still valid). `--force`
always makes a new one. `--revoke-others` then deletes the account's
other tokens, so a lost or replaced one stops working.

Credentials:
- ZITADEL_SEED_PAT: a token of an instance admin (IAM_OWNER), as for
  deploy/seed_admin_org.py. Needed to create the account, and to make a
  token when there is no valid one to renew from. Optional with
  `--if-needed`.
- SWARMFORGE_MEMBERS_TOKEN: the current token, for `--json` (the other
  modes read it from where they write it).

Usage (dev stack):
  ZITADEL_SEED_PAT=<token> python -m deploy.ensure_members_account \\
      --out .swarmforge-dev/zitadel-members/members.pat --world-readable

`--account admin` does the same for the system admin API's settings
account instead (app/admin/zitadel.py): a machine user
`swarmforge-admin-api` with the instance role `IAM_OWNER`, which may
change the instance's sign-in settings, identity providers and mail
server. Its token goes where the API reads
SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH; for `--json` the current one comes
from SWARMFORGE_ADMIN_API_TOKEN. See docs/deployment/admin-api.md.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

USERNAME = "swarmforge-members"
ROLE = "IAM_USER_MANAGER"
SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
ROLLOUT_ANNOTATION = "swarmforge.io/members-token"
TOKEN_ENV = "SWARMFORGE_MEMBERS_TOKEN"

# --account NAME: (user name, instance role, rollout annotation, env var
# holding the current token for --json)
ACCOUNTS = {
    "members": (USERNAME, ROLE, ROLLOUT_ANNOTATION, TOKEN_ENV),
    "admin": (
        "swarmforge-admin-api",
        "IAM_OWNER",
        "swarmforge.io/admin-api-token",
        "SWARMFORGE_ADMIN_API_TOKEN",
    ),
}

DESCRIPTIONS = {
    "swarmforge-members": (
        "SwarmForge member management",
        "Used by the SwarmForge API to invite and manage org members",
    ),
    "swarmforge-admin-api": (
        "SwarmForge admin API",
        "Used by the SwarmForge API to change sign-in and mail settings for system admins",
    ),
}


def use_account(name: str) -> None:
    global USERNAME, ROLE, ROLLOUT_ANNOTATION, TOKEN_ENV
    USERNAME, ROLE, ROLLOUT_ANNOTATION, TOKEN_ENV = ACCOUNTS[name]


def _log(message: str) -> None:
    # stdout carries only the --json result; everything else goes here.
    print(message, file=sys.stderr)


def _base_url() -> str:
    return os.environ.get("ZITADEL_SEED_ISSUER", "http://localhost:8081")


class Refused(Exception):
    """Zitadel refused the credential (401 or 403)."""


def _request(
    pat: str,
    method: str,
    path: str,
    json: dict | None = None,  # noqa: A002
    ok: tuple[int, ...] = (),
    org_id: str | None = None,
) -> tuple[int, dict]:
    headers = {"Authorization": f"Bearer {pat}", "Content-Type": "application/json"}
    host = os.environ.get("ZITADEL_SEED_HOST")
    if host:
        headers["Host"] = host
    if org_id:
        headers["x-zitadel-orgid"] = org_id
    response = httpx.request(method, f"{_base_url()}{path}", headers=headers, json=json, timeout=30)
    if response.status_code in (401, 403) and response.status_code not in ok:
        raise Refused(f"{method} {path}: {response.status_code}")
    if response.status_code >= 400 and response.status_code not in ok:
        _log(f"  -> {method} {path}: {response.status_code}: {response.text}")
        response.raise_for_status()
    return response.status_code, (response.json() if response.content else {})


@dataclass
class Account:
    user_id: str
    org_id: str


def whoami(token: str) -> Account | None:
    """The service account `token` signs in as, or None when the token
    isn't valid (expired, revoked) or belongs to someone else."""
    try:
        status, body = _request(token, "GET", "/auth/v1/users/me", ok=(404,))
    except Refused:
        return None
    user = body.get("user") or {}
    if status != 200 or user.get("userName") != USERNAME:
        return None
    return Account(str(user["id"]), str((user.get("details") or {}).get("resourceOwner", "")))


def find_or_create_account(pat: str) -> Account:
    _, found = _request(
        pat,
        "POST",
        "/v2/users",
        {
            "queries": [
                {"userNameQuery": {"userName": USERNAME, "method": "TEXT_QUERY_METHOD_EQUALS"}}
            ]
        },
    )
    for user in found.get("result", []):
        _log(f"Found service account {USERNAME} ({user['userId']})")
        owner = (user.get("details") or {}).get("resourceOwner", "")
        return Account(str(user["userId"]), str(owner))
    _, created = _request(
        pat,
        "POST",
        "/management/v1/users/machine",
        {
            "userName": USERNAME,
            "name": DESCRIPTIONS[USERNAME][0],
            "description": DESCRIPTIONS[USERNAME][1],
            "accessTokenType": "ACCESS_TOKEN_TYPE_BEARER",
        },
    )
    _log(f"Created service account {USERNAME} ({created['userId']})")
    return Account(
        str(created["userId"]), str((created.get("details") or {}).get("resourceOwner", ""))
    )


def ensure_instance_role(pat: str, user_id: str) -> None:
    status, _ = _request(
        pat,
        "POST",
        "/admin/v1/members",
        {"userId": user_id, "roles": [ROLE]},
        ok=(409,),
    )
    if status == 409:
        # Already a member: make sure the role is the one we want (Zitadel
        # answers 400 "not changed" when it already is).
        _request(pat, "PUT", f"/admin/v1/members/{user_id}", {"roles": [ROLE]}, ok=(400,))
    _log(f"Instance role {ROLE} set")


def list_pats(pat: str, account: Account) -> list[dict]:
    _, body = _request(
        pat,
        "POST",
        f"/management/v1/users/{account.user_id}/pats/_search",
        {},
        org_id=account.org_id or None,
    )
    return list(body.get("result", []))


def _parse_time(value: str) -> datetime:
    # Zitadel sends nanoseconds and "Z"; Python 3.10 takes neither.
    value = value.replace("Z", "+00:00")
    match = re.fullmatch(r"([^.]+)\.(\d+)(.*)", value)
    if match:
        value = f"{match.group(1)}.{match.group(2)[:6].ljust(6, '0')}{match.group(3)}"
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def soonest_expiry(tokens: list[dict]) -> datetime | None:
    dates = [_parse_time(t["expirationDate"]) for t in tokens if t.get("expirationDate")]
    return min(dates) if dates else None


def create_token(pat: str, account: Account, days: int) -> tuple[str, str, str]:
    expires = (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _, result = _request(
        pat,
        "POST",
        f"/management/v1/users/{account.user_id}/pats",
        {"expirationDate": expires},
        org_id=account.org_id or None,
    )
    _log(f"New token for {USERNAME}, expires {expires}")
    return str(result["tokenId"]), str(result["token"]), expires


def revoke_other_tokens(pat: str, account: Account, keep: str) -> int:
    removed = 0
    for entry in list_pats(pat, account):
        pat_id = entry.get("id")
        if pat_id and pat_id != keep:
            _request(
                pat,
                "DELETE",
                f"/management/v1/users/{account.user_id}/pats/{pat_id}",
                ok=(404,),
                org_id=account.org_id or None,
            )
            removed += 1
    if removed:
        _log(f"Removed {removed} older token(s) of {USERNAME}")
    return removed


# -- where the token is kept ---------------------------------------------------


class FileStore:
    def __init__(self, path: Path, world_readable: bool) -> None:
        self.path = path
        self.world_readable = world_readable

    def read(self) -> str:
        try:
            return self.path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def write(self, token: str, token_id: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token + "\n")
        tmp.chmod(0o644 if self.world_readable else 0o600)
        tmp.replace(self.path)
        _log(f"Wrote the token to {self.path}. The API reads it on every call: no restart needed.")


class EnvStore:
    """--json: the token comes from the environment, the new one goes to
    stdout (in main)."""

    def read(self) -> str:
        return os.environ.get(TOKEN_ENV, "").strip()

    def write(self, token: str, token_id: str) -> None:
        pass


class KubernetesSecretStore:
    """Key `token` of a Secret in the pod's own namespace, read and
    written with the pod's service account."""

    def __init__(self, name: str, rollout: str | None, annotation: str | None = None) -> None:
        self.name = name
        self.rollout = rollout
        self.annotation = annotation
        host = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        if ":" in host:
            host = f"[{host}]"
        self.base = f"https://{host}:{port}"
        self.namespace = (SERVICE_ACCOUNT_DIR / "namespace").read_text().strip()
        self.client = httpx.Client(
            verify=str(SERVICE_ACCOUNT_DIR / "ca.crt"),
            headers={
                "Authorization": "Bearer " + (SERVICE_ACCOUNT_DIR / "token").read_text().strip()
            },
            timeout=30,
        )
        self._existing: dict | None = None

    @property
    def _secret_path(self) -> str:
        return f"/api/v1/namespaces/{self.namespace}/secrets/{self.name}"

    def read(self) -> str:
        response = self.client.get(self.base + self._secret_path)
        if response.status_code == 404:
            return ""
        response.raise_for_status()
        self._existing = response.json()
        encoded = (self._existing.get("data") or {}).get("token", "")
        return base64.b64decode(encoded).decode().strip() if encoded else ""

    def write(self, token: str, token_id: str) -> None:
        body = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {
                "name": self.name,
                "namespace": self.namespace,
                "labels": {"app.kubernetes.io/part-of": "swarmforge"},
                "annotations": {self.annotation or ROLLOUT_ANNOTATION: token_id},
            },
            "type": "Opaque",
            "data": {"token": base64.b64encode(token.encode()).decode()},
        }
        if self._existing is not None:
            body["metadata"]["resourceVersion"] = self._existing["metadata"]["resourceVersion"]
            response = self.client.put(self.base + self._secret_path, json=body)
        else:
            response = self.client.post(
                f"{self.base}/api/v1/namespaces/{self.namespace}/secrets", json=body
            )
        response.raise_for_status()
        _log(f"Wrote the token to Secret {self.namespace}/{self.name}")
        if self.rollout:
            annotation = self.annotation or ROLLOUT_ANNOTATION
            patch = {
                "spec": {"template": {"metadata": {"annotations": {annotation: token_id}}}}
            }
            response = self.client.patch(
                f"{self.base}/apis/apps/v1/namespaces/{self.namespace}/deployments/{self.rollout}",
                content=json.dumps(patch),
                headers={"Content-Type": "application/strategic-merge-patch+json"},
            )
            response.raise_for_status()
            _log(f"Restarting Deployment {self.rollout} so it reads the new token")


# -- main --------------------------------------------------------------------------


def run(store, args: argparse.Namespace, admin: str) -> dict:
    current = store.read()
    current_account = whoami(current) if current else None
    if current and not current_account:
        _log("The current token no longer signs in as the service account (expired or revoked).")

    if args.if_needed and current_account and not args.force:
        expiry = soonest_expiry(list_pats(current, current_account))
        if expiry and expiry - datetime.now(timezone.utc) > timedelta(days=args.renew_days):
            _log(f"The token of {USERNAME} is valid until {expiry:%Y-%m-%d}: nothing to do.")
            return {
                "changed": False,
                "user_id": current_account.user_id,
                "expires": expiry.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }

    creator, account, renewed_by = "", None, ""
    if admin:
        try:
            account = find_or_create_account(admin)
            ensure_instance_role(admin, account.user_id)
            creator, renewed_by = admin, "admin"
        except Refused:
            if not current_account:
                raise
            _log("Zitadel refused the admin token; renewing with the service account's own token.")
    if not creator and current_account:
        creator, account, renewed_by = current, current_account, "self"
    if not creator or account is None:
        raise SystemExit(
            "No token to work with: the service account's token is missing or no longer valid, "
            "and no instance admin token was given. Set ZITADEL_SEED_PAT to an instance admin's "
            "token (docs/deployment/members.md) and run this again."
        )
    if not account.org_id and current_account:
        account.org_id = current_account.org_id

    token_id, token, expires = create_token(creator, account, args.days)
    store.write(token, token_id)
    if args.revoke_others:
        # The new token deletes the others when it was made by the old one
        # (which may be among them); the admin's otherwise.
        revoke_other_tokens(token if renewed_by == "self" else creator, account, token_id)
    return {
        "changed": True,
        "user_id": account.user_id,
        "token_id": token_id,
        "expires": expires,
        "renewed_by": renewed_by,
        "token": token,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--out", help="file to write the token to")
    where.add_argument(
        "--json", action="store_true", help="print the result (and a new token) as one JSON line"
    )
    where.add_argument(
        "--k8s-secret",
        dest="k8s_store",
        metavar="NAME",
        help="Kubernetes Secret to keep the token in (key: token)",
    )
    parser.add_argument("--k8s-rollout", help="Deployment to restart after a new token")
    parser.add_argument(
        "--account",
        choices=sorted(ACCOUNTS),
        default="members",
        help="members: member management (IAM_USER_MANAGER, the default); "
        "admin: the admin API's settings account (IAM_OWNER)",
    )
    parser.add_argument("--days", type=int, default=365, help="token lifetime (default 365)")
    parser.add_argument("--world-readable", action="store_true")
    parser.add_argument(
        "--if-needed",
        action="store_true",
        help="keep a valid token that doesn't expire within --renew-days",
    )
    parser.add_argument("--renew-days", type=int, default=30)
    parser.add_argument("--force", action="store_true", help="always make a new token")
    parser.add_argument(
        "--revoke-others", action="store_true", help="delete the account's other tokens"
    )
    args = parser.parse_args(argv)
    use_account(args.account)

    admin = os.environ.get("ZITADEL_SEED_PAT", "").strip()
    if not admin and not args.if_needed:
        _log("ZITADEL_SEED_PAT is required — see this script's module docstring")
        raise SystemExit(1)

    if args.json:
        store = EnvStore()
    elif args.k8s_store:
        store = KubernetesSecretStore(args.k8s_store, args.k8s_rollout)
    else:
        store = FileStore(Path(args.out), args.world_readable)

    try:
        result = run(store, args, admin)
    except Refused as exc:
        _log(
            f"Zitadel refused the token ({exc}). "
            "Check ZITADEL_SEED_PAT (docs/deployment/members.md)."
        )
        raise SystemExit(1) from exc
    if args.json:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
