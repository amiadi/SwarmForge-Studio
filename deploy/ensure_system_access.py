"""Sets up (idempotently) what system administrators need in Zitadel:
the `system_admin` role, and one sign-in for the deployment's own tools
(Grafana and the Temporal UI) instead of a separate login for each.

A system administrator runs the whole deployment: its settings
(`/v1/deployment/*`, `/admin/deployment`), Grafana and the Temporal UI.
That is a different thing from an organization's `admin` role, which
only manages its own org. See docs/deployment/sso.md.

What it does, in the platform org (`--org-id`, the org
deploy/seed_admin_org.py created):
- adds the role `system_admin` to the main project (`--main-project-id`,
  "SwarmForge Studio API") and grants it to each `--grant USER_ID`
  (keeping the user's other roles there);
- creates the project "SwarmForge System" with the single role
  `system_admin`, set so that Zitadel signs in only users who hold a
  role in it ("check for roles on authentication") and puts the role in
  every token ("assert roles on authentication");
- in it, one OIDC web application for each tool you give a URL for:
  "Grafana" (`--grafana-url`, redirect `<url>/login/generic_oauth`) and
  "Temporal UI" (`--temporal-url`, redirect `<url>/oauth2/callback`);
- keeps the system project's grants in step with the main project:
  everyone who holds `system_admin` on the main project in the platform
  org gets it on the system project, and nobody else keeps it there.
  The main project is the one place to say who is a system admin.

With `--web-url` (the API's public address) it also sets up the web
interface's sign-in app, "SwarmForge Web", in the main project: a public
client (PKCE, no secret), redirect `<url>/app/callback`. `--web-only`
does only that, for an install without the tools' single sign-on.

The applications' client secrets are printed only when an application
is created, or with `--new-secret grafana|temporal` (which makes a new
one; the old one stops working).

Credentials (on standard input with `--stdin`, one per line, so neither
is on a command line; otherwise from the environment):
- ZITADEL_SEED_PAT: an instance admin's token (IAM_OWNER), as for
  deploy/seed_admin_org.py. Needed for everything but `--sync-only`.
- SWARMFORGE_MEMBERS_TOKEN: the member-management service account's
  token (deploy/ensure_members_account.py, role IAM_USER_MANAGER). With
  `--sync-only` and no admin token, it is enough to keep the grants in
  step (`--system-project-id` is then required).

Prints one JSON line with the result (`--json`), for ./install.sh.

Usage (an install without the installer):
  ZITADEL_SEED_PAT=<token> python -m deploy.ensure_system_access --json \\
      --org-id <platform org> --main-project-id <project> --grant <user id> \\
      --grafana-url https://grafana.example.com --temporal-url https://temporal.example.com
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import httpx

ROLE = "system_admin"
SYSTEM_PROJECT_NAME = "SwarmForge System"
TOOLS = {
    # name: (application name, redirect path, post-logout path)
    "grafana": ("Grafana", "/login/generic_oauth", "/login"),
    "temporal": ("Temporal UI", "/oauth2/callback", "/"),
    # The web interface (app/api/routers/web.py), at the API's address.
    # Unlike the tools, it lives in the main project (its tokens carry the
    # org roles every /v1 call checks), everyone with a role may sign in,
    # and it's a public client: a browser app has no place to keep a
    # secret, so it uses PKCE instead.
    "web": ("SwarmForge Web", "/app/callback", "/app/"),
}
SECRET_TOOLS = ("grafana", "temporal")
_ACTIVE = "USER_GRANT_STATE_ACTIVE"


def _log(message: str) -> None:
    # stdout carries only the --json result; everything else goes here.
    print(message, file=sys.stderr)


def _base_url() -> str:
    return os.environ.get("ZITADEL_SEED_ISSUER", "http://localhost:8081")


class Refused(Exception):
    """Zitadel refused the credential (401 or 403)."""


class Zitadel:
    def __init__(self, token: str, org_id: str) -> None:
        self.token = token
        self.org_id = org_id

    def call(
        self, method: str, path: str, body: dict | None = None, ok: tuple[int, ...] = ()
    ) -> tuple[int, dict]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "x-zitadel-orgid": self.org_id,
        }
        host = os.environ.get("ZITADEL_SEED_HOST")
        if host:
            headers["Host"] = host
        response = httpx.request(
            method, f"{_base_url()}{path}", headers=headers, json=body, timeout=30
        )
        if response.status_code in (401, 403) and response.status_code not in ok:
            raise Refused(f"{method} {path}: {response.status_code}")
        if response.status_code >= 400 and response.status_code not in ok:
            _log(f"  -> {method} {path}: {response.status_code}: {response.text}")
            response.raise_for_status()
        return response.status_code, (response.json() if response.content else {})


# -- projects and roles ------------------------------------------------------
def find_project(z: Zitadel, name: str) -> str | None:
    _, body = z.call(
        "POST",
        "/management/v1/projects/_search",
        {"queries": [{"nameQuery": {"name": name, "method": "TEXT_QUERY_METHOD_EQUALS"}}]},
    )
    found = body.get("result") or []
    return str(found[0]["id"]) if found else None


SYSTEM_PROJECT_SETTINGS = {
    "name": SYSTEM_PROJECT_NAME,
    # Only users with a role in this project may sign in to its apps, and
    # every token carries the role without asking for it by name.
    "projectRoleAssertion": True,
    "projectRoleCheck": True,
    "hasProjectCheck": False,
}


def ensure_system_project(z: Zitadel) -> tuple[str, bool]:
    project_id = find_project(z, SYSTEM_PROJECT_NAME)
    if project_id:
        _, body = z.call("GET", f"/management/v1/projects/{project_id}")
        current = body.get("project") or {}
        if not (current.get("projectRoleCheck") and current.get("projectRoleAssertion")):
            z.call("PUT", f"/management/v1/projects/{project_id}", SYSTEM_PROJECT_SETTINGS)
            _log(f"Project {SYSTEM_PROJECT_NAME!r} ({project_id}): role check turned back on")
        return project_id, False
    _, body = z.call("POST", "/management/v1/projects", SYSTEM_PROJECT_SETTINGS)
    _log(f"Created project {SYSTEM_PROJECT_NAME!r} ({body['id']})")
    return str(body["id"]), True


def ensure_role(z: Zitadel, project_id: str) -> None:
    status, _ = z.call(
        "POST",
        f"/management/v1/projects/{project_id}/roles",
        {"roleKey": ROLE, "displayName": "System administrator"},
        ok=(409,),
    )
    if status != 409:
        _log(f"Added role {ROLE!r} to project {project_id}")


# -- grants --------------------------------------------------------------------
def project_grants(z: Zitadel, project_id: str) -> list[dict]:
    """The platform org's user grants on a project (each with userId, id
    and roleKeys)."""
    grants: list[dict] = []
    offset = 0
    while True:
        _, body = z.call(
            "POST",
            "/management/v1/users/grants/_search",
            {
                "query": {"offset": str(offset), "limit": 200},
                "queries": [{"projectIdQuery": {"projectId": project_id}}],
            },
        )
        page = body.get("result") or []
        grants += [g for g in page if g.get("projectId", project_id) == project_id]
        if len(page) < 200:
            return grants
        offset += len(page)


def grant_role(z: Zitadel, project_id: str, user_id: str, grants: list[dict]) -> bool:
    """Gives `user_id` the role on the project, keeping their other roles.
    Returns True when something changed."""
    mine = [g for g in grants if g.get("userId") == user_id]
    if mine:
        grant = mine[0]
        roles = list(grant.get("roleKeys") or [])
        if ROLE in roles:
            return False
        z.call(
            "PUT",
            f"/management/v1/users/{user_id}/grants/{grant['id']}",
            {"roleKeys": [*roles, ROLE]},
        )
    else:
        z.call(
            "POST",
            f"/management/v1/users/{user_id}/grants",
            {"projectId": project_id, "roleKeys": [ROLE]},
        )
    _log(f"Granted {ROLE!r} to user {user_id} on project {project_id}")
    return True


def system_admins(main_grants: list[dict]) -> set[str]:
    return {
        str(g["userId"])
        for g in main_grants
        if ROLE in (g.get("roleKeys") or []) and g.get("state", _ACTIVE) == _ACTIVE
    }


def sync_system_project(
    z: Zitadel, system_project_id: str, admins: set[str]
) -> tuple[list[str], list[str]]:
    """Grants the system project to exactly `admins`. Returns (added,
    removed) user ids."""
    grants = project_grants(z, system_project_id)
    holders = {str(g["userId"]): g for g in grants}
    added, removed = [], []
    for user_id in sorted(admins - set(holders)):
        z.call(
            "POST",
            f"/management/v1/users/{user_id}/grants",
            {"projectId": system_project_id, "roleKeys": [ROLE]},
        )
        added.append(user_id)
        _log(f"User {user_id} may now sign in to Grafana and the Temporal UI")
    for user_id, grant in sorted(holders.items()):
        if user_id not in admins:
            z.call("DELETE", f"/management/v1/users/{user_id}/grants/{grant['id']}", ok=(404,))
            removed.append(user_id)
            _log(f"User {user_id} is no longer a system admin: tool sign-in removed")
    return added, removed


# -- applications --------------------------------------------------------------
def app_config(tool: str, url: str) -> dict:
    _, redirect, logout = TOOLS[tool]
    base = url.rstrip("/")
    if tool == "web":
        return {
            "redirectUris": [base + redirect],
            "postLogoutRedirectUris": [base + logout],
            "responseTypes": ["OIDC_RESPONSE_TYPE_CODE"],
            "grantTypes": ["OIDC_GRANT_TYPE_AUTHORIZATION_CODE"],
            "appType": "OIDC_APP_TYPE_USER_AGENT",
            "authMethodType": "OIDC_AUTH_METHOD_TYPE_NONE",
            "version": "OIDC_VERSION_1_0",
            "accessTokenType": "OIDC_TOKEN_TYPE_JWT",
            "accessTokenRoleAssertion": True,
            "idTokenRoleAssertion": True,
            "idTokenUserinfoAssertion": True,
            "devMode": base.startswith("http://"),
        }
    return {
        "redirectUris": [base + redirect],
        "postLogoutRedirectUris": [base + logout],
        "responseTypes": ["OIDC_RESPONSE_TYPE_CODE"],
        "grantTypes": ["OIDC_GRANT_TYPE_AUTHORIZATION_CODE"],
        "appType": "OIDC_APP_TYPE_WEB",
        "authMethodType": "OIDC_AUTH_METHOD_TYPE_BASIC",
        "version": "OIDC_VERSION_1_0",
        "accessTokenType": "OIDC_TOKEN_TYPE_JWT",
        "accessTokenRoleAssertion": True,
        "idTokenRoleAssertion": True,
        # The tools read the user's name and email from the ID token.
        "idTokenUserinfoAssertion": True,
        # Plain-http redirect URIs only for a local test setup.
        "devMode": base.startswith("http://"),
    }


_COMPARED = (
    "redirectUris",
    "postLogoutRedirectUris",
    "appType",
    "authMethodType",
    "accessTokenType",
    "accessTokenRoleAssertion",
    "idTokenRoleAssertion",
    "idTokenUserinfoAssertion",
    "devMode",
)


# Zitadel's answers leave out enum fields that hold the first (zero)
# value, as they leave out false booleans.
_ENUM_ZERO = {
    "appType": "OIDC_APP_TYPE_WEB",
    "authMethodType": "OIDC_AUTH_METHOD_TYPE_BASIC",
    "accessTokenType": "OIDC_TOKEN_TYPE_BEARER",
}


def _differs(current: dict, wanted: dict) -> bool:
    for key in _COMPARED:
        have, want = current.get(key, _ENUM_ZERO.get(key)), wanted[key]
        if isinstance(want, list):
            same = sorted(have or []) == sorted(want)
        elif isinstance(want, bool):
            # Zitadel leaves false values out of its answers.
            same = bool(have) == want
        else:
            same = have == want
        if not same:
            return True
    return False


def find_app(z: Zitadel, project_id: str, name: str) -> str | None:
    _, body = z.call(
        "POST",
        f"/management/v1/projects/{project_id}/apps/_search",
        {"queries": [{"nameQuery": {"name": name, "method": "TEXT_QUERY_METHOD_EQUALS"}}]},
    )
    found = body.get("result") or []
    return str(found[0]["id"]) if found else None


def ensure_app(z: Zitadel, project_id: str, tool: str, url: str, new_secret: bool) -> dict:
    """The tool's application, created or brought up to date. Returns
    client_id, and client_secret when one was made."""
    name = TOOLS[tool][0]
    wanted = app_config(tool, url)
    app_id = find_app(z, project_id, name)
    if not app_id:
        _, body = z.call(
            "POST", f"/management/v1/projects/{project_id}/apps/oidc", {"name": name, **wanted}
        )
        _log(f"Created application {name!r} ({body['appId']})")
        created = {"client_id": body["clientId"], "created": True}
        if body.get("clientSecret"):
            created["client_secret"] = body["clientSecret"]
        return created
    _, body = z.call("GET", f"/management/v1/projects/{project_id}/apps/{app_id}")
    current = (body.get("app") or {}).get("oidcConfig") or {}
    result = {"client_id": current["clientId"], "created": False}
    if _differs(current, wanted):
        status, answer = z.call(
            "PUT",
            f"/management/v1/projects/{project_id}/apps/{app_id}/oidc_config",
            wanted,
            ok=(400,),
        )
        if status == 400:
            # Zitadel's "No changes" (COMMAND-1m88i): it already matches.
            if "COMMAND-1m88i" not in json.dumps(answer):
                _log(f"  -> PUT .../apps/{app_id}/oidc_config: 400: {answer}")
                raise SystemExit(f"Zitadel refused the settings of {name!r}")
        else:
            result["updated"] = True
            _log(f"Updated application {name!r}: {wanted['redirectUris'][0]}")
    if new_secret and tool in SECRET_TOOLS:
        _, secret = z.call(
            "POST",
            f"/management/v1/projects/{project_id}/apps/{app_id}/oidc_config/_generate_client_secret",
            {},
        )
        result["client_secret"] = secret["clientSecret"]
        _log(f"Made a new client secret for {name!r}")
    return result


# -- the whole run -------------------------------------------------------------
def run(args: argparse.Namespace, admin: str, members: str) -> dict:
    result: dict = {"changed": False}
    if args.sync_only and not admin:
        if not (members and args.system_project_id):
            raise SystemExit(
                "--sync-only without an admin token needs the member-management token and "
                "--system-project-id"
            )
        z = Zitadel(members, args.org_id)
        admins = system_admins(project_grants(z, args.main_project_id))
        added, removed = sync_system_project(z, args.system_project_id, admins)
        result.update(
            changed=bool(added or removed),
            system_project_id=args.system_project_id,
            system_admins=sorted(admins),
        )
        return result
    if not admin:
        raise SystemExit(
            "No instance admin token: set ZITADEL_SEED_PAT to an instance admin's token "
            "(docs/deployment/sso.md) and run this again."
        )

    z = Zitadel(admin, args.org_id)
    if args.web_url:
        app = ensure_app(z, args.main_project_id, "web", args.web_url, False)
        created_app, updated_app = app.pop("created"), app.pop("updated", False)
        result["changed"] |= created_app or updated_app
        app["url"] = args.web_url.rstrip("/")
        result["web"] = app
    if args.web_only:
        return result
    ensure_role(z, args.main_project_id)
    main_grants = project_grants(z, args.main_project_id)
    for user_id in args.grant or []:
        if grant_role(z, args.main_project_id, user_id, main_grants):
            result["changed"] = True
            main_grants = project_grants(z, args.main_project_id)

    system_project_id, created = ensure_system_project(z)
    ensure_role(z, system_project_id)
    result["changed"] |= created
    result["system_project_id"] = system_project_id

    for tool, url in (("grafana", args.grafana_url), ("temporal", args.temporal_url)):
        if not url:
            continue
        app = ensure_app(z, system_project_id, tool, url, tool in (args.new_secret or []))
        created_app = app.pop("created")
        updated_app = app.pop("updated", False)
        if created_app or updated_app or "client_secret" in app:
            result["changed"] = True
        app["url"] = url.rstrip("/")
        result[tool] = app

    admins = system_admins(main_grants)
    added, removed = sync_system_project(z, system_project_id, admins)
    result["changed"] |= bool(added or removed)
    result["system_admins"] = sorted(admins)
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--org-id", required=True, help="the platform org")
    parser.add_argument("--main-project-id", required=True, help='"SwarmForge Studio API"')
    parser.add_argument("--system-project-id", help="for --sync-only")
    parser.add_argument("--grant", action="append", metavar="USER_ID", help="make a system admin")
    parser.add_argument("--grafana-url", help="Grafana's public address")
    parser.add_argument("--temporal-url", help="the Temporal UI's public address")
    parser.add_argument(
        "--web-url", help="the API's public address, for the web interface's sign-in app"
    )
    parser.add_argument(
        "--web-only",
        action="store_true",
        help="only set up the web interface's sign-in app (needs --web-url)",
    )
    parser.add_argument(
        "--new-secret",
        action="append",
        choices=sorted(SECRET_TOOLS),
        help="make a new client secret for that tool's application",
    )
    parser.add_argument(
        "--sync-only", action="store_true", help="only keep the system project's grants in step"
    )
    parser.add_argument(
        "--stdin", action="store_true", help="read the admin and members tokens from stdin"
    )
    parser.add_argument("--json", action="store_true", help="print the result as one JSON line")
    args = parser.parse_args(argv)
    if args.web_only and not args.web_url:
        parser.error("--web-only needs --web-url")

    if args.stdin:
        lines = sys.stdin.read().splitlines() + ["", ""]
        admin, members = lines[0].strip(), lines[1].strip()
    else:
        admin = os.environ.get("ZITADEL_SEED_PAT", "").strip()
        members = os.environ.get("SWARMFORGE_MEMBERS_TOKEN", "").strip()

    try:
        result = run(args, admin, members)
    except Refused as exc:
        _log(f"Zitadel refused the token ({exc}). See docs/deployment/sso.md.")
        raise SystemExit(1) from exc
    # The result (client ids, and a tool's secret when one was made) is
    # this script's output for the installer, on stdout only.
    out = json.dumps(result) if args.json else json.dumps(result, indent=2)
    sys.stdout.write(out + "\n")


if __name__ == "__main__":
    main()
