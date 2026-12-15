"""Org member management (`/v1/members`): the Zitadel service account
the API uses, and its token.

After the seed (and on every later run) the installer runs
deploy/ensure_members_account.py inside the api image with `--json
--if-needed --revoke-others`. The admin token (when there is one) and
the current service account token go in on its standard input, so
neither is on a command line. The script keeps a valid token that
doesn't expire within 30 days and changes nothing; otherwise it makes a
new one (with the admin token, or with the current token itself while
that one is still valid) and deletes the account's older tokens.

The token is kept in secrets.json (zitadel_members_token) like the
installer's other secrets; the API gets it as a file:
- compose and Swarm: <workdir>/zitadel-members/members.pat, mounted
  read-only into the api container, which reads it on every call;
- Kubernetes: key zitadel-members-token of the chart's Secret, mounted
  as a file; the token's id goes into the Helm values, so a new token
  rolls the api pods.

state["members"] keeps what isn't secret: the account's user id, the
token's id and its expiry.
"""

from __future__ import annotations

import calendar
import json
import os
import time

SECRET_KEY = "zitadel_members_token"
FILE_NAME = "members.pat"

MEMBERS_SHELL = (
    "IFS= read -r ZITADEL_SEED_PAT || true; IFS= read -r SWARMFORGE_MEMBERS_TOKEN || true; "
    "export ZITADEL_SEED_PAT SWARMFORGE_MEMBERS_TOKEN; "
    'exec python -m deploy.ensure_members_account "$@"'
)


def script_args(force: bool = False) -> list[str]:
    args = ["--json", "--if-needed", "--revoke-others"]
    renew = os.environ.get("SWARMFORGE_MEMBERS_RENEW_DAYS", "").strip()
    if renew.isdigit():
        args += ["--renew-days", renew]
    if force:
        args.append("--force")
    return args


def parse_result(output: str) -> dict:
    """The script's result is the last JSON line it prints."""
    for line in reversed((output or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            data = json.loads(line)
            if "changed" in data:
                return data
    raise ValueError("the member-management step didn't print a result")


def record(result: dict, secrets: dict, state: dict) -> bool:
    """Keeps a new token (secrets) and what isn't secret about it
    (state). Returns True when the API has to be given a new token."""
    entry = dict(state.get("members") or {})
    entry["user_id"] = result.get("user_id", entry.get("user_id", ""))
    entry["expires"] = result.get("expires", entry.get("expires", ""))
    entry["checked"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    changed = bool(result.get("changed") and result.get("token"))
    if changed:
        secrets[SECRET_KEY] = result["token"]
        entry["token_id"] = result.get("token_id", "")
        entry["renewed_by"] = result.get("renewed_by", "")
    state["members"] = entry
    return changed


def token_revision(state: dict) -> str:
    """Not secret: the id of the token the API should be using (a new one
    rolls the api pods on Kubernetes)."""
    return str((state.get("members") or {}).get("token_id", ""))


def admin_token_usable(state: dict, now: float | None = None) -> bool:
    """Whether Zitadel's one-time admin token (written on its first start,
    valid for a day) can still be used."""
    expires = state.get("seed_pat_expires")
    if not expires:
        return False
    try:
        limit = calendar.timegm(time.strptime(expires, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return False
    return (now if now is not None else time.time()) < limit - 300
