"""Makes (idempotently) the Zitadel org that self-registered individuals'
accounts live in, for sign-up (app/api/signup.py,
docs/deployment/signup.md). They have no role there: the API treats them
as belonging to no org, so they work in their personal space.

The org is named "SwarmForge Individuals" and is only ever found by the
id this script returns, which the installer keeps (state.json) and gives
the API as SWARMFORGE_SIGNUP_INDIVIDUALS_ORG_ID. It's never looked up by
name: an org someone else named the same must not receive these
accounts. If that name is taken by an org this script didn't make, it
stops and says so.

Admin credential: an instance admin's token (IAM_OWNER) in
ZITADEL_SEED_PAT; the installer passes the admin API account's token.
ZITADEL_SEED_ISSUER is where to reach Zitadel (default
http://localhost:8081), ZITADEL_SEED_HOST the Host header to send when
that isn't the public address.

  ZITADEL_SEED_PAT=<token> python -m deploy.ensure_signup [--org-id ID] [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import httpx

ORG_NAME = "SwarmForge Individuals"


class SignupSetupError(RuntimeError):
    pass


def _client() -> httpx.Client:
    pat = os.environ.get("ZITADEL_SEED_PAT", "").strip()
    if not pat:
        raise SignupSetupError("ZITADEL_SEED_PAT is required (an instance admin's token)")
    headers = {"Authorization": f"Bearer {pat}", "Accept": "application/json"}
    host = os.environ.get("ZITADEL_SEED_HOST")
    if host:
        headers["Host"] = host
    base = os.environ.get("ZITADEL_SEED_ISSUER", "http://localhost:8081").rstrip("/")
    return httpx.Client(base_url=base, headers=headers, timeout=30.0)


def org_exists(client: httpx.Client, org_id: str) -> bool:
    response = client.get("/management/v1/orgs/me", headers={"x-zitadel-orgid": org_id})
    if response.status_code == 200:
        return True
    if response.status_code in (400, 403, 404):
        return False
    raise SignupSetupError(f"Zitadel answered {response.status_code} looking up org {org_id}")


def create_org(client: httpx.Client) -> str:
    response = client.post("/v2/organizations", json={"name": ORG_NAME})
    if response.status_code == 409:
        raise SignupSetupError(
            f"an organization named {ORG_NAME!r} already exists and this install didn't "
            "make it, so it can't be trusted with people's accounts. Rename or remove it "
            "in Zitadel's console and run the installer again (docs/deployment/signup.md)."
        )
    if response.status_code >= 400:
        raise SignupSetupError(f"Zitadel answered {response.status_code} creating the org")
    org_id = response.json().get("organizationId")
    if not org_id:
        raise SignupSetupError("Zitadel made no organization id")
    return str(org_id)


def ensure(client: httpx.Client, known_id: str | None) -> tuple[str, bool]:
    """(org id, whether it was made now)."""
    if known_id and org_exists(client, known_id):
        return known_id, False
    return create_org(client), True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org-id", help="the id this script returned before (state.json)")
    parser.add_argument("--json", action="store_true", help="print one JSON result line")
    args = parser.parse_args(argv)
    try:
        with _client() as client:
            org_id, changed = ensure(client, args.org_id)
    except (SignupSetupError, httpx.HTTPError) as exc:
        print(f"sign-up setup failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"org_id": org_id, "changed": changed}))
    else:
        print(f"{'Made' if changed else 'Kept'} the individuals' org {org_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
