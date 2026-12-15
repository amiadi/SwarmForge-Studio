"""One-time bootstrap: creates a fully-provisioned Zitadel org, project
(with this app's admin/editor/viewer roles and the system_admin role),
and an admin user who is also the deployment's system admin — so
there's a ready-to-use environment immediately after `docker compose up`
instead of starting from an empty instance.

This is Ami's own org: `SWARMFORGE_UNLIMITED_ORG_ID` (app/api/config.py)
should be set to the org id this script prints, which is what makes the
"platform" credential kind (free default connectors — Qwen/GLM/
OpenRouter) work without-limits for this org specifically; see
app/api/service.py's `_resolve_credential`.

Requires a Zitadel Personal Access Token with the IAM_OWNER role.

`./install.sh` (see docs/deployment/README.md) does this step for you:
it has Zitadel create an instance-owner machine user and a short-lived
token on its very first start (ZITADEL_FIRSTINSTANCE_PATPATH), runs this
script once with that token (`--json`, so it can read the result), and
shows you the generated password. The steps below are only for an
instance that was set up without the installer — a one-time *manual*
step:

  1. Log in to the Zitadel console (http://localhost:8081/ui/console) as
     the default admin (zitadel-admin@zitadel.localhost / Password1! —
     you'll be asked to change it on first login).
  2. Users > Service Accounts > New. Any username/name works.
  3. Open it > Personal Access Tokens > New (no expiration needed for a
     one-off bootstrap run) > copy the token — it's shown once.
  4. Instance Settings (http://localhost:8081/ui/console/instance) > the
     "+" next to the admin avatars, top right > pick the service account
     > check "Iam Owner" > Add.
  5. Run this script:
       ZITADEL_SEED_PAT=<token> python -m deploy.seed_admin_org

Safe to re-run: Zitadel rejects a duplicate org/project/role/username
with a clear "already exists" error, which this script reports and
continues past rather than treating as fatal — but it will create a
*new* admin user (with a new generated password) each time unless you
pass --user-email for an email that's already taken, in which case
Zitadel's own "already exists" error is what you'll see for that step.
"""

import argparse
import contextlib
import json
import os
import secrets
import sys

import httpx

DEFAULT_PROJECT_NAME = "SwarmForge Studio API"
DEFAULT_ROLES = ["admin", "editor", "viewer"]
# Not an org role: it marks a system administrator of the whole deployment
# (deployment settings, Grafana, Temporal UI). The API counts it only when
# it is granted in the platform org (SWARMFORGE_PLATFORM_ORG_ID), which is
# the org this script creates, and only this script's user gets it here.
SYSTEM_ADMIN_ROLE = "system_admin"
PROJECT_ROLES = [*DEFAULT_ROLES, SYSTEM_ADMIN_ROLE]


def _zitadel_base_url() -> str:
    return os.environ.get("ZITADEL_SEED_ISSUER", "http://localhost:8081")


def _host_header() -> str | None:
    """Zitadel picks the instance from the Host header. When the script
    reaches Zitadel at an internal address (http://zitadel:8080 inside the
    installer's network), ZITADEL_SEED_HOST carries the public hostname."""
    return os.environ.get("ZITADEL_SEED_HOST") or None


def _request(
    pat: str,
    method: str,
    path: str,
    json: dict,
    *,
    connect: bool = False,
    org_id: str | None = None,
) -> dict:
    headers = {"Authorization": f"Bearer {pat}", "Content-Type": "application/json"}
    host = _host_header()
    if host:
        headers["Host"] = host
    if connect:
        headers["Connect-Protocol-Version"] = "1"
    if org_id:
        # The v1 management API acts on the caller's own "home" org by
        # default (the default org, not whichever one we just created)
        # unless told otherwise — this is what makes the project and its
        # roles land in the new org instead.
        headers["x-zitadel-orgid"] = org_id
    response = httpx.request(method, f"{_zitadel_base_url()}{path}", headers=headers, json=json)
    if response.status_code >= 400:
        print(f"  -> {response.status_code}: {response.text}", file=sys.stderr)
        response.raise_for_status()
    return response.json()


def create_org_with_admin(
    pat: str, org_name: str, email: str, username: str
) -> tuple[str, str, str]:
    """Returns (org_id, user_id, generated_password)."""
    # token_urlsafe alone sometimes has no symbol, digit or capital, which
    # Zitadel's default password policy rejects; the suffix guarantees each.
    password = secrets.token_urlsafe(18) + "#7Kq"
    given_name, _, family_name = username.partition(" ")
    body = {
        "name": org_name,
        "admins": [
            {
                "human": {
                    "username": username,
                    "profile": {
                        "givenName": given_name or username,
                        "familyName": family_name or "Admin",
                    },
                    "email": {"email": email, "isVerified": True},
                    "password": {"password": password, "changeRequired": True},
                }
            }
        ],
    }
    result = _request(pat, "POST", "/v2/organizations", body)
    org_id = result["organizationId"]
    user_id = result["createdAdmins"][0]["userId"]
    print(f"Created org {org_name!r} ({org_id}) with admin user {email!r} ({user_id})")
    return org_id, user_id, password


def create_project_with_roles(pat: str, org_id: str, project_name: str, roles: list[str]) -> str:
    result = _request(
        pat, "POST", "/management/v1/projects", {"name": project_name}, org_id=org_id
    )
    project_id = result["id"]
    print(f"Created project {project_name!r} ({project_id})")
    for role in roles:
        _request(
            pat,
            "POST",
            f"/management/v1/projects/{project_id}/roles",
            {"roleKey": role, "displayName": role.capitalize()},
            org_id=org_id,
        )
        print(f"  added role {role!r}")
    return project_id


def grant_role(
    pat: str,
    org_id: str,
    project_id: str,
    user_id: str,
    role: str,
    *,
    system_admin: bool = False,
) -> None:
    role_keys = [role, SYSTEM_ADMIN_ROLE] if system_admin else [role]
    _request(
        pat,
        "POST",
        "/zitadel.authorization.v2.AuthorizationService/CreateAuthorization",
        {
            "userId": user_id,
            "projectId": project_id,
            "organizationId": org_id,
            "roleKeys": role_keys,
        },
        connect=True,
    )
    print(f"Granted {', '.join(role_keys)} to user {user_id} in org {org_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org-name", default="SwarmForge Platform")
    parser.add_argument("--project-name", default=DEFAULT_PROJECT_NAME)
    parser.add_argument("--user-email", default="amiadi29@gmail.com")
    parser.add_argument("--username", default="AMIADI")
    parser.add_argument("--role", default="admin", choices=DEFAULT_ROLES)
    parser.add_argument(
        "--json",
        action="store_true",
        help="print only one JSON object with the result (for the installer)",
    )
    args = parser.parse_args()

    pat = os.environ.get("ZITADEL_SEED_PAT")
    if not pat:
        print("ZITADEL_SEED_PAT is required — see this script's module docstring", file=sys.stderr)
        raise SystemExit(1)

    if args.json:
        # Progress lines go to stderr so stdout holds only the result.
        with contextlib.redirect_stdout(sys.stderr):
            org_id, user_id, password = create_org_with_admin(
                pat, args.org_name, args.user_email, args.username
            )
            project_id = create_project_with_roles(
                pat, org_id, args.project_name, PROJECT_ROLES
            )
            grant_role(pat, org_id, project_id, user_id, args.role, system_admin=True)
        print(
            json.dumps(
                {
                    "org_id": org_id,
                    "project_id": project_id,
                    "user_id": user_id,
                    "user_email": args.user_email,
                    "username": args.username,
                    "password": password,
                }
            )
        )
        return

    org_id, user_id, password = create_org_with_admin(
        pat, args.org_name, args.user_email, args.username
    )
    project_id = create_project_with_roles(pat, org_id, args.project_name, PROJECT_ROLES)
    grant_role(pat, org_id, project_id, user_id, args.role, system_admin=True)

    print()
    print("Done. Next steps:")
    print(f"  - Set SWARMFORGE_PLATFORM_ORG_ID={org_id} wherever the API runs, so the")
    print("    system_admin role counts only from this org (see docs/deployment/sso.md).")
    print(f"  - Set SWARMFORGE_UNLIMITED_ORG_ID={org_id} wherever the API runs, to give")
    print("    this org the platform's own keys for the free-tier connectors (Qwen/GLM/")
    print("    OpenRouter) instead of needing its own — see app/api/config.py.")
    print(f"  - {args.user_email} / {args.username} can log in now with a one-time")
    print(f"    generated password: {password}")
    print("    (shown once, never stored anywhere — Zitadel will require changing it")
    print("    on first login).")


if __name__ == "__main__":
    main()
