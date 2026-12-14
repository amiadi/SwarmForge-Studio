"""One-time (idempotent) setup for org member management (`/v1/members`,
app/api/zitadel_members.py): a Zitadel service account the API uses to
invite, re-role and remove members, and a Personal Access Token for it,
written to a file the API reads.

What it creates:
- a machine user `swarmforge-members` in the org that owns the token
  you run it with (normally the admin org);
- an instance membership for it with the single role `IAM_USER_MANAGER`
  (manage users and their grants in every org; it can't change instance
  settings, add admins or read anything else);
- a PAT for it, written to `--out` with mode 0600 (or 0644 with
  `--world-readable`, for a dev bind mount read by a container's own
  non-root user).

Re-running finds the existing account and its membership and only adds
a new PAT (the old one keeps working until it expires; remove it in
Zitadel's console if it should stop).

Needs the same kind of credential as deploy/seed_admin_org.py:
ZITADEL_SEED_PAT, a token of an instance admin (IAM_OWNER), for example
what ./scripts/get_admin_token.sh prints.

Usage:
  ZITADEL_SEED_PAT=<token> python -m deploy.ensure_members_account \
      --out .swarmforge-dev/zitadel-members/members.pat
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

USERNAME = "swarmforge-members"
ROLE = "IAM_USER_MANAGER"


def _base_url() -> str:
    return os.environ.get("ZITADEL_SEED_ISSUER", "http://localhost:8081")


def _request(
    pat: str, method: str, path: str, json: dict | None = None, ok: tuple[int, ...] = ()
) -> tuple[int, dict]:
    headers = {"Authorization": f"Bearer {pat}", "Content-Type": "application/json"}
    host = os.environ.get("ZITADEL_SEED_HOST")
    if host:
        headers["Host"] = host
    response = httpx.request(method, f"{_base_url()}{path}", headers=headers, json=json)
    if response.status_code >= 400 and response.status_code not in ok:
        print(f"  -> {method} {path}: {response.status_code}: {response.text}", file=sys.stderr)
        response.raise_for_status()
    return response.status_code, (response.json() if response.content else {})


def find_or_create_account(pat: str) -> str:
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
        print(f"Found service account {USERNAME} ({user['userId']})")
        return str(user["userId"])
    _, created = _request(
        pat,
        "POST",
        "/management/v1/users/machine",
        {
            "userName": USERNAME,
            "name": "SwarmForge member management",
            "description": "Used by the SwarmForge API to invite and manage org members",
            "accessTokenType": "ACCESS_TOKEN_TYPE_BEARER",
        },
    )
    print(f"Created service account {USERNAME} ({created['userId']})")
    return str(created["userId"])


def ensure_instance_role(pat: str, user_id: str) -> None:
    status, _ = _request(
        pat,
        "POST",
        "/admin/v1/members",
        {"userId": user_id, "roles": [ROLE]},
        ok=(409,),
    )
    if status == 409:
        _request(pat, "PUT", f"/admin/v1/members/{user_id}", {"roles": [ROLE]})
    print(f"Instance role {ROLE} set")


def create_pat(pat: str, user_id: str, days: int) -> str:
    expires = (datetime.now(UTC) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _, result = _request(
        pat, "POST", f"/management/v1/users/{user_id}/pats", {"expirationDate": expires}
    )
    print(f"New token, expires {expires}")
    return str(result["token"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="file to write the token to")
    parser.add_argument("--days", type=int, default=365, help="token lifetime (default 365)")
    parser.add_argument("--world-readable", action="store_true")
    args = parser.parse_args()

    pat = os.environ.get("ZITADEL_SEED_PAT")
    if not pat:
        print("ZITADEL_SEED_PAT is required — see this script's module docstring", file=sys.stderr)
        raise SystemExit(1)

    user_id = find_or_create_account(pat)
    ensure_instance_role(pat, user_id)
    token = create_pat(pat, user_id, args.days)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(token + "\n")
    tmp.chmod(0o644 if args.world_readable else 0o600)
    tmp.replace(out)
    print(f"Wrote the token to {out}. The API reads it on every call: no restart needed.")


if __name__ == "__main__":
    main()
