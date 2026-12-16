"""One-time (idempotent) setup: registers the OIDC application that
`/admin/deployment`'s "Log in" button, and any other client wanting to
log a human into SwarmForge, authenticates against — see
docs/integration/sample-login-app.md for how to reuse it as a template
for a new client app.

A public client (Authorization Code + PKCE, no secret) rather than a
machine credential: this is for a *person* logging in through a
browser, the same way Zitadel's own console works, not for service-to-
service calls (those use `app/api/zitadel_system.py`'s system user, or
a user's own token, elsewhere in this app).

Requires the same kind of credential as deploy/seed_admin_org.py
(ZITADEL_SEED_PAT — a Personal Access Token *or* a human admin's own
access token both work; Zitadel treats either as a bearer token scoped
to whatever that subject can do). `./scripts/get_admin_token.sh` prints
one.

Safe to re-run: finds the existing app by name under the project first,
and only updates its redirect URIs (to add any new host you pass) if it
already exists, rather than creating a duplicate.

Usage:
  ZITADEL_SEED_PAT=<token> python -m deploy.ensure_login_app \
      --redirect-host localhost --redirect-host 192.168.1.50
"""

from __future__ import annotations

import argparse
import os
import sys

import httpx

DEFAULT_PROJECT_NAME = "SwarmForge Studio API"
DEFAULT_APP_NAME = "SwarmForge Sample App"
ADMIN_PAGE_PATH = "/admin/deployment"


def _zitadel_base_url() -> str:
    return os.environ.get("ZITADEL_SEED_ISSUER", "http://localhost:8081")


def _host_header() -> str | None:
    return os.environ.get("ZITADEL_SEED_HOST") or None


def _request(pat: str, method: str, path: str, json: dict | None = None) -> dict:
    headers = {"Authorization": f"Bearer {pat}", "Content-Type": "application/json"}
    host = _host_header()
    if host:
        headers["Host"] = host
    response = httpx.request(method, f"{_zitadel_base_url()}{path}", headers=headers, json=json)
    if response.status_code >= 400:
        print(f"  -> {response.status_code}: {response.text}", file=sys.stderr)
        response.raise_for_status()
    return response.json() if response.content else {}


def find_project_id(pat: str, project_name: str) -> str:
    result = _request(
        pat,
        "POST",
        "/management/v1/projects/_search",
        {"queries": [{"nameQuery": {"name": project_name, "method": "TEXT_QUERY_METHOD_EQUALS"}}]},
    )
    projects = result.get("result", [])
    if not projects:
        raise SystemExit(
            f"No project named {project_name!r} — run deploy.seed_admin_org first."
        )
    return projects[0]["id"]


def find_app_id(pat: str, project_id: str, app_name: str) -> str | None:
    result = _request(
        pat,
        "POST",
        f"/management/v1/projects/{project_id}/apps/_search",
        {"queries": [{"nameQuery": {"name": app_name, "method": "TEXT_QUERY_METHOD_EQUALS"}}]},
    )
    apps = result.get("result", [])
    return apps[0]["id"] if apps else None


# The web interface (app/api/routers/web.py) signs in with this same app on
# the dev stack: SWARMFORGE_WEB_CLIENT_ID falls back to the login app's id.
WEB_CALLBACK_PATH = "/app/callback"
WEB_HOME_PATH = "/app/"


def _redirect_uris(hosts: list[str]) -> list[str]:
    paths = (ADMIN_PAGE_PATH, WEB_CALLBACK_PATH)
    return [f"http://{h}:8000{path}" for h in hosts for path in paths]


def _post_logout_uris(hosts: list[str]) -> list[str]:
    return [f"http://{h}:8000{path}" for h in hosts for path in (ADMIN_PAGE_PATH, WEB_HOME_PATH)]


def create_app(pat: str, project_id: str, app_name: str, hosts: list[str]) -> str:
    uris = _redirect_uris(hosts)
    result = _request(
        pat,
        "POST",
        f"/management/v1/projects/{project_id}/apps/oidc",
        {
            "name": app_name,
            "redirectUris": uris,
            "postLogoutRedirectUris": _post_logout_uris(hosts),
            "responseTypes": ["OIDC_RESPONSE_TYPE_CODE"],
            "grantTypes": ["OIDC_GRANT_TYPE_AUTHORIZATION_CODE"],
            "appType": "OIDC_APP_TYPE_USER_AGENT",
            "authMethodType": "OIDC_AUTH_METHOD_TYPE_NONE",
            "version": "OIDC_VERSION_1_0",
            # A self-contained, signed JWT (what app/api/auth.py verifies
            # directly, no introspection call) rather than Zitadel's
            # opaque default — this app exists specifically to be used
            # that way.
            "accessTokenType": "OIDC_TOKEN_TYPE_JWT",
            # Without these, Zitadel still computes the project roles
            # (visible at the userinfo endpoint) but leaves them out of
            # the access/id token JWTs themselves — and app/api/auth.py
            # reads the role claim straight off the access token, no
            # userinfo call.
            "accessTokenRoleAssertion": True,
            "idTokenRoleAssertion": True,
            # Dev-stack only: plain http redirect URIs (no public domain/TLS
            # yet — see docker-compose.yml). A real deployment with its own
            # domain should turn this off and use https redirect URIs.
            "devMode": True,
        },
    )
    app_id = result["appId"]
    client_id = result["clientId"]
    print(f"Created app {app_name!r} ({app_id}), client_id={client_id}")
    return client_id


def update_redirect_uris(pat: str, project_id: str, app_id: str, hosts: list[str]) -> None:
    uris = _redirect_uris(hosts)
    _request(
        pat,
        "PUT",
        f"/management/v1/projects/{project_id}/apps/{app_id}/oidc_config",
        {
            "redirectUris": uris,
            "postLogoutRedirectUris": _post_logout_uris(hosts),
            "responseTypes": ["OIDC_RESPONSE_TYPE_CODE"],
            "grantTypes": ["OIDC_GRANT_TYPE_AUTHORIZATION_CODE"],
            "appType": "OIDC_APP_TYPE_USER_AGENT",
            "authMethodType": "OIDC_AUTH_METHOD_TYPE_NONE",
            "accessTokenType": "OIDC_TOKEN_TYPE_JWT",
            "accessTokenRoleAssertion": True,
            "idTokenRoleAssertion": True,
            "devMode": True,
        },
    )
    print(f"Updated redirect URIs for app {app_id}: {uris}")


def get_client_id(pat: str, project_id: str, app_id: str) -> str:
    result = _request(pat, "GET", f"/management/v1/projects/{project_id}/apps/{app_id}")
    return result["app"]["oidcConfig"]["clientId"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-name", default=DEFAULT_PROJECT_NAME)
    parser.add_argument("--app-name", default=DEFAULT_APP_NAME)
    parser.add_argument(
        "--redirect-host",
        action="append",
        dest="hosts",
        default=None,
        help="a host the admin page or sample app is reachable at (repeatable); "
        "defaults to just localhost",
    )
    args = parser.parse_args()
    hosts = args.hosts or ["localhost"]

    pat = os.environ.get("ZITADEL_SEED_PAT")
    if not pat:
        print("ZITADEL_SEED_PAT is required — see this script's module docstring", file=sys.stderr)
        raise SystemExit(1)

    project_id = find_project_id(pat, args.project_name)
    app_id = find_app_id(pat, project_id, args.app_name)

    if app_id:
        update_redirect_uris(pat, project_id, app_id, hosts)
        client_id = get_client_id(pat, project_id, app_id)
    else:
        client_id = create_app(pat, project_id, args.app_name, hosts)

    print()
    print("Done. Set this wherever the API runs:")
    print(f"  SWARMFORGE_ZITADEL_LOGIN_CLIENT_ID={client_id}")
    print()
    print("This client_id is public (every browser sees it on the login redirect")
    print("anyway) — unlike a PAT or the system key, it's fine to put in")
    print("docker-compose.yml or commit it, same as any OAuth client_id.")


if __name__ == "__main__":
    main()
