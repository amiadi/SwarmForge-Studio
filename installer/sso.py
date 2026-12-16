"""One sign-in for the deployment's own tools (docs/deployment/sso.md):
Grafana and the Temporal UI sign in through the stack's Zitadel, and
only system administrators (role system_admin) get in.

After the seed (and on every later run) the installer runs
deploy/ensure_system_access.py inside the api image. With an instance
admin's token (Zitadel's one-time token while it lasts, or
ZITADEL_SEED_PAT) it sets up or updates the role, the "SwarmForge
System" project and one application per tool. Without one, when that is
already done and nothing changed, it only keeps the tools' grants in
step with who holds system_admin, using the member-management token.

The applications' client secrets, and the cookie secret of the proxy in
front of the Temporal UI, are kept in secrets.json; state["sso"] keeps
what isn't secret (client ids, addresses, the system project's id).
A tool is wired to the sign-in only once its application exists and its
secret is at hand (`ready`); until then Grafana keeps its own login and
the Temporal UI isn't deployed.

The same step sets up the web interface's sign-in app ("SwarmForge
Web", at the API's address /app/, docs/manual/11-web-interface.md) in
the main project, whether or not the tools' single sign-on is on. It is
a public client (PKCE), so it has no secret; state["sso"]["web"] keeps
its client id, which reaches the API as SWARMFORGE_WEB_CLIENT_ID
(`web_client_id`).
"""

from __future__ import annotations

import json
import secrets as random
import time

from installer import config

SECRET_KEYS = {
    "grafana": "sso_grafana_client_secret",
    "temporal": "sso_temporal_client_secret",
}
COOKIE_SECRET_KEY = "sso_temporal_cookie_secret"

SSO_SHELL = (
    # The admin token and the member-management token come in on stdin.
    'exec python -m deploy.ensure_system_access --stdin --json "$@"'
)


def wanted(answers: dict) -> dict[str, str]:
    """tool -> public address, for the tools this deployment runs."""
    if not config.single_sign_on(answers):
        return {}
    tools: dict[str, str] = {}
    if config.observability_enabled(answers):
        tools["grafana"] = config.grafana_url(answers)
    if config.temporal_ui_enabled(answers):
        tools["temporal"] = config.temporal_ui_url(answers)
    return tools


def web_url(answers: dict) -> str:
    """The web interface lives at the API's address."""
    return config.api_url(answers)


def _web_missing(answers: dict, state: dict) -> bool:
    have = _entry(state).get("web") or {}
    return have.get("url") != web_url(answers) or not have.get("client_id")


def web_client_id(answers: dict, state: dict) -> str:
    """The web interface's client id, once its app is set up for the
    API's current address."""
    if _web_missing(answers, state):
        return ""
    return str(_entry(state)["web"]["client_id"])


def _entry(state: dict) -> dict:
    return dict(state.get("sso") or {})


def needs_setup(answers: dict, secrets: dict, state: dict) -> bool:
    """Whether the admin step has work: a tool (or the web interface)
    without its application or secret, or at a new address."""
    entry = _entry(state)
    if _web_missing(answers, state):
        return True
    if not entry.get("system_project_id"):
        return config.single_sign_on(answers)
    for tool, url in wanted(answers).items():
        have = entry.get(tool) or {}
        if have.get("url") != url or not have.get("client_id"):
            return True
        if not secrets.get(SECRET_KEYS[tool]):
            return True
    return False


def script_args(answers: dict, secrets: dict, state: dict, *, sync_only: bool) -> list[str]:
    seed = state.get("seed") or {}
    args = ["--org-id", str(seed["org_id"]), "--main-project-id", str(seed["project_id"])]
    entry = _entry(state)
    if sync_only:
        return args + ["--sync-only", "--system-project-id", str(entry["system_project_id"])]
    args += ["--web-url", web_url(answers)]
    if not config.single_sign_on(answers):
        return args + ["--web-only"]
    if not entry.get("system_project_id") and seed.get("user_id"):
        # First setup: the admin the seed created is the first system admin.
        args += ["--grant", str(seed["user_id"])]
    for tool, url in wanted(answers).items():
        args += [f"--{tool}-url", url]
        if not secrets.get(SECRET_KEYS[tool]):
            args += ["--new-secret", tool]
    return args


def parse_result(output: str) -> dict:
    """The script's result is the last JSON line it prints."""
    for line in reversed((output or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            data = json.loads(line)
            if "changed" in data:
                return data
    raise ValueError("the single sign-on step didn't print a result")


def ensure_cookie_secret(secrets: dict) -> None:
    """oauth2-proxy's cookie secret: 32 characters."""
    if not secrets.get(COOKIE_SECRET_KEY):
        secrets[COOKIE_SECRET_KEY] = random.token_urlsafe(32)[:32]


def record(result: dict, secrets: dict, state: dict) -> bool:
    """Keeps new client secrets (secrets) and the rest (state). Returns
    True when the stack has to be redeployed to pick them up."""
    before = json.dumps(_tool_view(state, secrets), sort_keys=True)
    entry = _entry(state)
    if result.get("system_project_id"):
        entry["system_project_id"] = result["system_project_id"]
    for tool in SECRET_KEYS:
        app = result.get(tool)
        if not app:
            continue
        if app.get("client_secret"):
            secrets[SECRET_KEYS[tool]] = app["client_secret"]
        entry[tool] = {"client_id": app["client_id"], "url": app.get("url", "")}
    if result.get("web"):
        entry["web"] = {
            "client_id": result["web"]["client_id"],
            "url": result["web"].get("url", ""),
        }
    if "system_admins" in result:
        entry["system_admins"] = list(result["system_admins"])
    entry["checked"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    state["sso"] = entry
    return json.dumps(_tool_view(state, secrets), sort_keys=True) != before


def _tool_view(state: dict, secrets: dict) -> dict:
    entry = _entry(state)
    view = {
        tool: [
            (entry.get(tool) or {}).get("client_id"),
            (entry.get(tool) or {}).get("url"),
            secrets.get(key, ""),
        ]
        for tool, key in SECRET_KEYS.items()
    }
    web = entry.get("web") or {}
    view["web"] = [web.get("client_id"), web.get("url")]
    return view


def ready(answers: dict, secrets: dict, state: dict) -> dict[str, dict]:
    """tool -> {"client_id", "client_secret", "url"} for each tool whose
    sign-in is set up for its current address."""
    entry = _entry(state)
    found: dict[str, dict] = {}
    for tool, url in wanted(answers).items():
        app = entry.get(tool) or {}
        secret = secrets.get(SECRET_KEYS[tool], "")
        if app.get("client_id") and secret and app.get("url") == url:
            found[tool] = {"client_id": app["client_id"], "client_secret": secret, "url": url}
    return found


def platform_org_id(state: dict) -> str:
    return str((state.get("seed") or {}).get("org_id", "") or "")
