"""The system admin API (`/v1/admin/*`, docs/deployment/admin-api.md):
the two service credentials it uses beyond member management.

- Zitadel's settings (sign-in methods, identity providers, mail): the
  service account `swarmforge-admin-api` with the instance role
  IAM_OWNER, set up by deploy/ensure_members_account.py --account admin.
  Creating it needs an instance admin's token (Zitadel's one-time token
  while it lasts, or ZITADEL_SEED_PAT); after that, the account renews
  its own token.
- Grafana (monitoring, alert rules and recipients): a Grafana service
  account with the Admin role, set up by deploy/ensure_grafana_access.py
  with Grafana's admin password (only when observability is on).

Both scripts run inside the api image with `--json --if-needed
--revoke-others`; their credentials come in on standard input. The
tokens are kept in secrets.json; the API reads them as files:
- compose and Swarm: <workdir>/admin-api/{zitadel-admin.pat,grafana.token},
  mounted read-only into the api container;
- Kubernetes: keys zitadel-admin-api-token and grafana-api-token of the
  chart's Secret; their ids go into the Helm values, so a new token rolls
  the api pods.

state["admin_api"] keeps what isn't secret (token ids, expiry).
"""

from __future__ import annotations

import calendar
import time

from installer import members

ZITADEL_SECRET_KEY = "zitadel_admin_api_token"
GRAFANA_SECRET_KEY = "grafana_api_token"
SECRET_KEYS = (ZITADEL_SECRET_KEY, GRAFANA_SECRET_KEY)
DIRECTORY = "admin-api"
ZITADEL_FILE = "zitadel-admin.pat"
GRAFANA_FILE = "grafana.token"
# Inside the api container / pod.
MOUNT = "/run/secrets/admin-api"
GRAFANA_INTERNAL_URL = "http://grafana:3000"

ZITADEL_SHELL = (
    "IFS= read -r ZITADEL_SEED_PAT || true; IFS= read -r SWARMFORGE_ADMIN_API_TOKEN || true; "
    "export ZITADEL_SEED_PAT SWARMFORGE_ADMIN_API_TOKEN; "
    'exec python -m deploy.ensure_members_account --account admin "$@"'
)
GRAFANA_SHELL = (
    "IFS= read -r GRAFANA_ADMIN_PASSWORD || true; "
    "IFS= read -r SWARMFORGE_GRAFANA_API_TOKEN || true; "
    f"export GRAFANA_URL={GRAFANA_INTERNAL_URL} GRAFANA_ADMIN_PASSWORD "
    "SWARMFORGE_GRAFANA_API_TOKEN; "
    'exec python -m deploy.ensure_grafana_access "$@"'
)


def script_args(force: bool = False) -> list[str]:
    args = ["--json", "--if-needed", "--revoke-others"]
    if force:
        args.append("--force")
    return args


def parse_result(output: str) -> dict:
    try:
        return members.parse_result(output)
    except ValueError:
        raise ValueError("the admin API step didn't print a result") from None


# Sign-up's individuals' org (deploy/ensure_signup.py), made with the
# admin API account's own token.
SIGNUP_SHELL = (
    "IFS= read -r ZITADEL_SEED_PAT || true; export ZITADEL_SEED_PAT; "
    'exec python -m deploy.ensure_signup "$@"'
)


def shell(kind: str) -> str:
    if kind == "signup":
        return SIGNUP_SHELL
    return ZITADEL_SHELL if kind == "zitadel" else GRAFANA_SHELL


def record(kind: str, result: dict, secrets: dict, state: dict) -> bool:
    """kind: "zitadel" or "grafana". Returns True when the API has to be
    given a new token."""
    entry = dict(state.get("admin_api") or {})
    item = dict(entry.get(kind) or {})
    item["checked"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if result.get("expires"):
        item["expires"] = result["expires"]
    changed = bool(result.get("changed") and result.get("token"))
    if changed:
        secrets[ZITADEL_SECRET_KEY if kind == "zitadel" else GRAFANA_SECRET_KEY] = result["token"]
        item["token_id"] = str(result.get("token_id", ""))
    entry[kind] = item
    state["admin_api"] = entry
    return changed


def stored_zitadel_token(secrets: dict, state: dict, now: float | None = None) -> str:
    """The admin API account's own Zitadel token (instance role IAM_OWNER)
    when it's kept and not about to expire, else "". Once Zitadel's
    one-time token has expired, it stands in as the instance admin's
    token, so re-runs need no ZITADEL_SEED_PAT."""
    token = secrets.get(ZITADEL_SECRET_KEY, "")
    expires = ((state.get("admin_api") or {}).get("zitadel") or {}).get("expires", "")
    if not token or not expires:
        return ""
    try:
        limit = calendar.timegm(time.strptime(expires, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return ""
    return token if (now if now is not None else time.time()) < limit - 300 else ""


def token_revision(state: dict) -> str:
    """Not secret: changes whenever either token does (rolls the api pods
    on Kubernetes)."""
    entry = state.get("admin_api") or {}
    return "-".join(
        str((entry.get(kind) or {}).get("token_id", "")) for kind in ("zitadel", "grafana")
    ).strip("-")


def system_project_id(state: dict) -> str:
    return str((state.get("sso") or {}).get("system_project_id", ""))
