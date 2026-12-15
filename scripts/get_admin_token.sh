#!/usr/bin/env bash
# Logs in to this stack's Zitadel and prints an access token with the
# `admin` role — the token /admin/deployment (and any other admin-only
# endpoint) asks you to paste in.
#
# Usage:
#   ./scripts/get_admin_token.sh                      # against localhost
#   ./scripts/get_admin_token.sh 192.168.1.159         # against a LAN IP
#
# This opens a short device-login flow: it prints a URL, you open it (or
# click it) and approve in your browser as whichever admin you're
# already logged in as there, then this prints the token once you have.
# The token is valid for its lifetime (Zitadel's default, several
# hours) — re-run this when it expires.
set -euo pipefail

HOST="${1:-localhost}"
BASE="http://$HOST:8081"
CLIENT_ID="${SWARMFORGE_LOGIN_CLIENT_ID:-403909125534187524}"
# The project doesn't assert roles by itself (projectRoleAssertion is off),
# so each role is asked for by name; a generic "roles" scope gets none.
SCOPE="openid profile email urn:zitadel:iam:org:project:id:zitadel:aud urn:zitadel:iam:user:resourceowner"
for role in admin editor viewer system_admin; do
  SCOPE="$SCOPE urn:zitadel:iam:org:project:role:$role"
done

resp="$(curl -s -X POST "$BASE/oauth/v2/device_authorization" \
  -d "client_id=$CLIENT_ID" -d "scope=$SCOPE")"

verification_uri="$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['verification_uri_complete'])" "$resp")"
device_code="$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['device_code'])" "$resp")"
interval="$(python3 -c "import json,sys; print(json.loads(sys.argv[1]).get('interval', 5))" "$resp")"

echo "==> Open this URL and approve as whichever admin you're logged in as:"
echo
echo "    $verification_uri"
echo
echo -n "Waiting for approval"

while true; do
  sleep "$interval"
  echo -n "."
  token_resp="$(curl -s -X POST "$BASE/oauth/v2/token" \
    -d "grant_type=urn:ietf:params:oauth:grant-type:device_code" \
    -d "device_code=$device_code" \
    -d "client_id=$CLIENT_ID")"
  access_token="$(python3 -c "import json,sys; print(json.loads(sys.argv[1]).get('access_token', ''))" "$token_resp")"
  if [ -n "$access_token" ]; then
    echo
    echo
    echo "Paste this into /admin/deployment's token field:"
    echo
    echo "$access_token"
    exit 0
  fi
  error="$(python3 -c "import json,sys; print(json.loads(sys.argv[1]).get('error', ''))" "$token_resp")"
  if [ "$error" != "authorization_pending" ] && [ -n "$error" ]; then
    echo
    echo "Login failed: $error" >&2
    exit 1
  fi
done
