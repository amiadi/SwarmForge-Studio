#!/bin/sh
# Checks the web interface for users and organizations on an install
# (docs/manual/11-web-interface.md): the API serves it at /app/ with its
# security headers, its sign-in application ("SwarmForge Web", made by
# deploy/ensure_system_access.py --web-url) signs a user in with PKCE
# and the scopes /app/config.json gives, and that user's token works for
# the pages' calls, the account page included (password, two-step
# sign-in with an authenticator app, signed-in places), against the
# real Zitadel.
#
#   ZITADEL_ADMIN_TOKEN=... LOGIN_CLIENT_TOKEN=... ORG_ID=... PROJECT_ID=... \
#     [WEB_CLIENT_ID=...] scripts/check_web.sh AUTH_URL API_URL [curl options...]
#
# ZITADEL_ADMIN_TOKEN is an instance admin's token, LOGIN_CLIENT_TOKEN the
# login UI's own token, ORG_ID and PROJECT_ID the seed's (state.json:
# seed). WEB_CLIENT_ID, when set, must be the client id the API hands
# out (state.json: sso.web.client_id).
#
# It signs in the way the browser does: /app/ sends it to Zitadel, and
# Zitadel's session API stands in for the login page. The throwaway user
# is deleted at the end. Meant for CI and test installs: used by
# .github/workflows/deploy.yml.
set -eu
# The curl options are split into words on purpose; never glob them ("*").
set -f

auth="$1"
api_url="$2"
shift 2
: "${ZITADEL_ADMIN_TOKEN:?set ZITADEL_ADMIN_TOKEN to an instance admin token}"
: "${LOGIN_CLIENT_TOKEN:?set LOGIN_CLIENT_TOKEN to the login UI token}"
: "${ORG_ID:?set ORG_ID to the seeded org id}"
: "${PROJECT_ID:?set PROJECT_ID to the seeded project id}"
opts="$*"

work=$(mktemp -d)
chmod 700 "$work"
admin_header="$work/admin"
login_header="$work/login"
printf 'Authorization: Bearer %s\n' "$ZITADEL_ADMIN_TOKEN" >"$admin_header"
printf 'Authorization: Bearer %s\n' "$LOGIN_CLIENT_TOKEN" >"$login_header"
user_id=""
invited=""
cleanup() {
    for id in $user_id $invited; do
        # shellcheck disable=SC2086
        curl -fsS -X DELETE -H "@$admin_header" -H "x-zitadel-orgid: $ORG_ID" $opts \
            "$auth/management/v1/users/$id" >/dev/null || true
    done
    rm -rf "$work"
}
trap cleanup EXIT

fail() {
    echo "$1"
    if [ -n "${2:-}" ] && [ -f "$2" ]; then head -c 800 "$2"; echo; fi
    exit 1
}

# -- the files and the configuration ----------------------------------------
# shellcheck disable=SC2086
code=$(curl -sS -o "$work/index" -D "$work/index.headers" -w '%{http_code}' $opts "$api_url/app/")
[ "$code" = 200 ] || fail "GET /app/ answered $code" "$work/index"
grep -q '<div id="root">' "$work/index" || fail "/app/ isn't the web interface" "$work/index"
grep -qi "^content-security-policy:.*script-src 'self'" "$work/index.headers" ||
    fail "/app/ has no Content-Security-Policy that limits scripts" "$work/index.headers"
script=$(sed -n 's/.*<script[^>]* src="\([^"]*\)".*/\1/p' "$work/index" | head -n 1)
[ -n "$script" ] || fail "/app/ loads no script" "$work/index"
# shellcheck disable=SC2086
code=$(curl -sS -o /dev/null -D "$work/script.headers" -w '%{http_code}' $opts "$api_url$script")
[ "$code" = 200 ] || fail "GET $script answered $code"
grep -qi '^cache-control:.*immutable' "$work/script.headers" ||
    fail "$script isn't cached as immutable" "$work/script.headers"
echo "Files: /app/ and its script are served, with the security headers"

# shellcheck disable=SC2086
curl -fsS $opts "$api_url/app/config.json" >"$work/config"
client_id=$(jq -r '.client_id // ""' "$work/config")
authority=$(jq -r '.authority // ""' "$work/config")
if [ -z "$client_id" ] || [ "$(jq -r '.error // ""' "$work/config")" != "" ]; then
    fail "/app/config.json has no sign-in application:" "$work/config"
fi
if [ -n "${WEB_CLIENT_ID:-}" ] && [ "$client_id" != "$WEB_CLIENT_ID" ]; then
    fail "/app/config.json hands out client $client_id, the installer made $WEB_CLIENT_ID"
fi
[ "$authority" = "$auth" ] || fail "/app/config.json points to $authority, not $auth"
scope=$(jq -r '.scopes | join(" ")' "$work/config")
case " $scope " in
    *" openid "*urn:zitadel:iam:org:project:role:editor*) ;;
    *) fail "/app/config.json doesn't ask for openid and the roles: $scope" ;;
esac
echo "Configuration: client $client_id at $authority"

# -- a throwaway user ----------------------------------------------------------
zitadel() {
    # shellcheck disable=SC2086
    curl -fsS -X "$1" -H "@$admin_header" -H "x-zitadel-orgid: $ORG_ID" \
        -H 'Content-Type: application/json' $opts -d "$3" "$auth$2"
}
stamp=$(date +%s)
SWARMFORGE_CHECK_PASSWORD="Aa1!$(openssl rand -hex 16)"
export SWARMFORGE_CHECK_PASSWORD
jq -n --arg org "$ORG_ID" --arg name "ci-web-$stamp" '{
    organization: {orgId: $org}, username: $name,
    profile: {givenName: "Web", familyName: "Check"},
    email: {email: ($name + "@example.com"), isVerified: true},
    password: {password: env.SWARMFORGE_CHECK_PASSWORD, changeRequired: false}}' >"$work/user.json"
user_id=$(zitadel POST /v2/users/human "@$work/user.json" | jq -r .userId)
grant_id=$(zitadel POST "/management/v1/users/$user_id/grants" \
    "{\"projectId\": \"$PROJECT_ID\", \"roleKeys\": [\"editor\"]}" | jq -r .userGrantId)

# shellcheck disable=SC2086
login_uid=$(curl -fsS -H "@$login_header" $opts "$auth/auth/v1/users/me" | jq -r .user.id)

# sign_in: the browser's way in, with the web interface's own client,
# redirect and scopes, the user's current password standing in for the
# login page. Writes the bearer header to $work/bearer.
sign_in() {
    verifier=$(openssl rand -hex 32)
    challenge=$(printf '%s' "$verifier" | openssl dgst -sha256 -binary | openssl base64 -A | tr '+/' '-_' | tr -d '=')
    redirect="$api_url/app/callback"
    query="client_id=$client_id&redirect_uri=$(printf '%s' "$redirect" | jq -sRr @uri)"
    query="$query&response_type=code&scope=$(printf '%s' "$scope" | jq -sRr @uri)"
    query="$query&code_challenge=$challenge&code_challenge_method=S256&state=check"
    # shellcheck disable=SC2086
    location=$(curl -sS -o "$work/authorize" -w '%{redirect_url}' -H "x-zitadel-login-client: $login_uid" \
        $opts "$auth/oauth/v2/authorize?$query")
    request_id=$(printf '%s' "$location" | sed -n 's/.*[?&]authRequest=\([^&]*\).*/\1/p')
    [ -n "$request_id" ] || fail "Zitadel didn't start a sign-in for the web interface (redirect: $location)" \
        "$work/authorize"
    jq -n --arg id "$user_id" '{checks: {user: {userId: $id},
        password: {password: env.SWARMFORGE_CHECK_PASSWORD}}}' >"$work/session.json"
    # shellcheck disable=SC2086
    curl -fsS -X POST -H "@$login_header" -H 'Content-Type: application/json' $opts \
        -d "@$work/session.json" "$auth/v2/sessions" >"$work/session"
    jq '{session: {sessionId: .sessionId, sessionToken: .sessionToken}}' "$work/session" >"$work/finish.json"
    # shellcheck disable=SC2086
    code=$(curl -sS -o "$work/callback" -w '%{http_code}' -X POST -H "@$login_header" \
        -H 'Content-Type: application/json' $opts -d "@$work/finish.json" \
        "$auth/v2/oidc/auth_requests/$request_id")
    [ "$code" = 200 ] || fail "Zitadel refused the sign-in ($code)" "$work/callback"
    back=$(jq -r .callbackUrl "$work/callback")
    case "$back" in
        "$redirect?"*) ;;
        *) fail "Zitadel sent the browser to $back, not back to /app/callback" ;;
    esac
    auth_code=$(printf '%s' "$back" | sed -n 's/.*[?&]code=\([^&]*\).*/\1/p')
    # A public client: no secret, the PKCE verifier proves it's the same browser.
    # shellcheck disable=SC2086
    curl -fsS $opts --data-urlencode grant_type=authorization_code --data-urlencode "code=$auth_code" \
        --data-urlencode "redirect_uri=$redirect" --data-urlencode "client_id=$client_id" \
        --data-urlencode "code_verifier=$verifier" \
        "$auth/oauth/v2/token" | jq -r '"Authorization: Bearer " + .access_token' >"$work/bearer"
}

# call METHOD PATH [BODY]: the API as the signed-in user; prints the
# status, the body is in $work/out.
call() {
    printf '%s' "${3:-}" >"$work/body"
    if [ -n "${3:-}" ]; then
        # shellcheck disable=SC2086
        curl -sS -o "$work/out" -w '%{http_code}' -X "$1" -H "@$work/bearer" \
            -H 'Content-Type: application/json' $opts -d "@$work/body" "$api_url$2"
    else
        # shellcheck disable=SC2086
        curl -sS -o "$work/out" -w '%{http_code}' -X "$1" -H "@$work/bearer" $opts "$api_url$2"
    fi
}
expect() {
    [ "$1" = "$2" ] || fail "$3 answered $1 (expected $2):" "$work/out"
}

# sign_in_as ROLE: signs in until the token carries ROLE (a new role
# grant can take a moment to apply).
sign_in_as() {
    tries=0
    while :; do
        sign_in
        code=$(call GET /v1/me)
        if [ "$code" = 200 ] && jq -e --arg r "$1" '.roles | index($r)' "$work/out" >/dev/null; then return; fi
        tries=$((tries + 1))
        [ "$tries" -lt 8 ] || fail "GET /v1/me answered $code without the $1 role:" "$work/out"
        sleep 3
    done
}

# -- signing in and the work pages' calls --------------------------------------
sign_in_as editor
[ "$(jq -r .user_id "$work/out")" = "$user_id" ] || fail "GET /v1/me shows another user:" "$work/out"
echo "Sign-in: a user signed in through SwarmForge Web (PKCE, public client) and the API knows them"

expect "$(call GET /v1/me/orgs)" 200 "GET /v1/me/orgs"
jq -e --arg org "$ORG_ID" 'map(select(.id == $org)) | length == 1' "$work/out" >/dev/null ||
    fail "the space switcher doesn't list the user's org:" "$work/out"
for path in /v1/swarms /v1/runs /v1/tools /v1/model-credentials /v1/integrations/providers /v1/me/integrations; do
    expect "$(call GET "$path")" 200 "GET $path"
done
echo "Pages: spaces, swarms, runs, tools, model keys and connections answer"

# -- a swarm's schedules, through the real Temporal and worker -----------------
# A schedule that fires every minute: Temporal fires it, the worker's
# activity reads it and either starts a run or records why it couldn't
# (with no saved model key here it records that), so either shows the
# whole path works. Then it's paused, and deleting the swarm removes it.
body=$(jq -n --arg name "ci-web-$stamp" \
    '{name: $name, agents: [{name: "a", model: "ci/none", system_prompt: "Say hi."}]}')
expect "$(call POST /v1/swarms "$body")" 201 "POST /v1/swarms"
swarm=$(jq -r .id "$work/out")
# -- teams and access to the swarm (docs/manual/06-identity-and-access.md) ------
# A new swarm is private and its creator owns it; an editor sees the
# teams but can't make one.
expect "$(call GET "/v1/swarms/$swarm/access")" 200 "GET /v1/swarms/{id}/access"
jq -e --arg me "$user_id" '.visibility == "private" and .my_access == "own" and .sponsor_id == $me and .can_manage' \
    "$work/out" >/dev/null || fail "a new swarm isn't private and owned by its creator:" "$work/out"
expect "$(call GET /v1/access/me)" 200 "GET /v1/access/me"
jq -e --arg id "$swarm" '.swarms | map(select(.swarm_id == $id and .level == "own")) | length == 1' \
    "$work/out" >/dev/null || fail "the caller's access doesn't list the new swarm:" "$work/out"
expect "$(call GET /v1/teams)" 200 "GET /v1/teams"
expect "$(call POST /v1/teams '{"name": "ci"}')" 403 "an editor making a team"
echo "Access: a new swarm is private and its creator owns it; teams answer"
expect "$(call POST "/v1/swarms/$swarm/schedules" '{"name": "ci", "task": "say hi", "timezone": "Asia/Jerusalem", "spec": {"kind": "weekly", "days": [0, 4], "time": "08:30"}}')" \
    201 "POST /v1/swarms/{id}/schedules"
weekly=$(jq -r .id "$work/out")
jq -e '.scheduler == "ok" and (.next_runs | length) > 0' "$work/out" >/dev/null ||
    fail "Temporal doesn't show when the schedule runs next:" "$work/out"
expect "$(call POST "/v1/swarms/$swarm/schedules" '{"name": "ci-every-minute", "task": "say hi", "spec": {"kind": "cron", "cron": "* * * * *"}}')" \
    201 "POST /v1/swarms/{id}/schedules (every minute)"
minute=$(jq -r .id "$work/out")
tries=0
while :; do
    expect "$(call GET "/v1/swarms/$swarm/schedules")" 200 "GET /v1/swarms/{id}/schedules"
    if jq -e --arg id "$minute" 'map(select(.id == $id and .last_fired_at != null)) | length == 1' \
        "$work/out" >/dev/null; then break; fi
    tries=$((tries + 1))
    [ "$tries" -lt 30 ] || fail "the every-minute schedule didn't fire within two and a half minutes:" "$work/out"
    sleep 5
done
fired_run=$(jq -r --arg id "$minute" '.[] | select(.id == $id) | .last_run_id // empty' "$work/out")
expect "$(call PATCH "/v1/swarms/$swarm/schedules/$minute" '{"enabled": false}')" 200 "pausing a schedule"
jq -e '.enabled == false and .next_runs == []' "$work/out" >/dev/null || fail "the schedule didn't pause:" "$work/out"
if [ -n "$fired_run" ]; then
    expect "$(call GET "/v1/runs/$fired_run")" 200 "GET /v1/runs/{id} (the scheduled run)"
    jq -e --arg id "$minute" '.trigger == "schedule" and .schedule_id == $id' "$work/out" >/dev/null ||
        fail "the scheduled run isn't marked as one:" "$work/out"
    if jq -e '.status == "pending" or .status == "running"' "$work/out" >/dev/null; then
        expect "$(call POST "/v1/runs/$fired_run/cancel")" 200 "stopping the scheduled run"
    fi
    echo "Schedules: Temporal fired one and the worker started its run"
else
    # $work/out holds the paused schedule itself, from the PATCH above.
    jq -e '.last_error | length > 0' "$work/out" >/dev/null ||
        fail "the schedule fired but shows neither a run nor why:" "$work/out"
    echo "Schedules: Temporal fired one and the worker recorded why it started no run (no model key)"
fi
expect "$(call DELETE "/v1/swarms/$swarm/schedules/$weekly")" 204 "DELETE /v1/swarms/{id}/schedules/{id}"
expect "$(call DELETE "/v1/swarms/$swarm")" 204 "DELETE /v1/swarms/{id}"
expect "$(call GET "/v1/swarms/$swarm/schedules")" 404 "the deleted swarm's schedules"
echo "Schedules: next times from Temporal, paused, and removed with the swarm"

# -- the account page, against the real Zitadel --------------------------------
expect "$(call GET /v1/me/account)" 200 "GET /v1/me/account"
jq -e '.has_password and (.login_name | length > 0)' "$work/out" >/dev/null ||
    fail "the account summary is missing the login name or the password:" "$work/out"

expect "$(call GET /v1/me/account/sessions)" 200 "GET /v1/me/account/sessions"
jq -e 'length >= 1' "$work/out" >/dev/null || fail "no signed-in places listed after signing in:" "$work/out"
place=$(jq -r '.[0].id' "$work/out")

# A wrong current password is refused, the right one changes it, and
# the new one signs in.
new_password="Bb2!$(openssl rand -hex 16)"
body=$(jq -n --arg new "$new_password" '{current_password: "Wrong-0-password!", new_password: $new}')
expect "$(call POST /v1/me/account/password "$body")" 400 "a password change with the wrong password"
body=$(jq -n --arg new "$new_password" '{current_password: env.SWARMFORGE_CHECK_PASSWORD, new_password: $new}')
expect "$(call POST /v1/me/account/password "$body")" 204 "POST /v1/me/account/password"
SWARMFORGE_CHECK_PASSWORD=$new_password
sign_in
expect "$(call GET /v1/me)" 200 "GET /v1/me after the new password"
echo "Account: the password changed (the wrong current one was refused) and the new one signs in"

# Two-step sign-in with an authenticator app: start, confirm with a code
# worked out from the secret as an app would, then remove it.
expect "$(call POST /v1/me/account/totp)" 200 "POST /v1/me/account/totp"
case "$(jq -r .uri "$work/out")" in
    otpauth://totp/*) ;;
    *) fail "the authenticator app's QR code isn't an otpauth:// address:" "$work/out" ;;
esac
SWARMFORGE_TOTP_SECRET=$(jq -r .secret "$work/out")
export SWARMFORGE_TOTP_SECRET
totp=$(python3 -c '
import base64, hashlib, hmac, os, struct, time
secret = os.environ["SWARMFORGE_TOTP_SECRET"].upper()
key = base64.b32decode(secret + "=" * (-len(secret) % 8))
digest = hmac.new(key, struct.pack(">Q", int(time.time()) // 30), hashlib.sha1).digest()
offset = digest[-1] & 15
print("%06d" % ((struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000))
')
expect "$(call POST /v1/me/account/totp/verify "{\"code\": \"$totp\"}")" 204 "POST /v1/me/account/totp/verify"
expect "$(call GET /v1/me/account)" 200 "GET /v1/me/account"
jq -e '.methods | index("totp")' "$work/out" >/dev/null || fail "the authenticator app isn't listed:" "$work/out"
body=$(jq -n '{password: "Wrong-0-password!"}')
expect "$(call POST /v1/me/account/totp/remove "$body")" 400 "removing the app with the wrong password"
body=$(jq -n '{password: env.SWARMFORGE_CHECK_PASSWORD}')
expect "$(call POST /v1/me/account/totp/remove "$body")" 204 "POST /v1/me/account/totp/remove"
expect "$(call GET /v1/me/account)" 200 "GET /v1/me/account"
if jq -e '.methods | index("totp")' "$work/out" >/dev/null; then
    fail "the authenticator app is still listed after removing it:" "$work/out"
fi
echo "Account: an authenticator app was added with a real code and removed with the password"

expect "$(call DELETE "/v1/me/account/sessions/$place")" 204 "DELETE /v1/me/account/sessions/{id}"
expect "$(call DELETE /v1/me/account/sessions/not-a-session)" 404 "signing out a place that isn't the user's"
echo "Account: a signed-in place was signed out; one that isn't the user's was refused"

# -- the organization pages, as an org admin -------------------------------------
expect "$(call GET /v1/members)" 403 "GET /v1/members as an editor"
zitadel PUT "/management/v1/users/$user_id/grants/$grant_id" '{"roleKeys": ["admin"]}' >/dev/null
sign_in_as admin

expect "$(call GET /v1/members)" 200 "GET /v1/members"
jq -e --arg id "$user_id" 'map(select(.user_id == $id and .is_you and .role == "admin")) | length == 1' \
    "$work/out" >/dev/null || fail "the members list doesn't show the signed-in admin:" "$work/out"
body=$(jq -n --arg email "ci-web-$stamp-invitee@example.com" '{email: $email, role: "viewer"}')
expect "$(call POST /v1/members/invitations "$body")" 201 "POST /v1/members/invitations"
invited=$(jq -r .user_id "$work/out")
expect "$(call PATCH "/v1/members/$invited" '{"role": "editor"}')" 200 "PATCH /v1/members/{id}"
jq -e '.role == "editor"' "$work/out" >/dev/null || fail "the role didn't change:" "$work/out"
echo "Members: listed, invited someone and changed their role"

# Personal API keys: one made by the signed-in session acts as its owner
# with its own role, can't make keys itself, and stops working once
# revoked. An admin key is kept for the handover at the end.
# call_key KEY_FILE METHOD PATH [BODY]: like `call`, with an API key.
call_key() {
    printf 'Authorization: Bearer %s\n' "$(cat "$1")" >"$work/key_header"
    printf '%s' "${4:-}" >"$work/body"
    # shellcheck disable=SC2086
    curl -sS -o "$work/out" -w '%{http_code}' -X "$2" -H "@$work/key_header" \
        -H 'Content-Type: application/json' $opts ${4:+-d "@$work/body"} "$api_url$3"
}
expect "$(call POST /v1/api-keys '{"name": "ci-web viewer key", "role": "viewer", "expires_in_days": 1}')" 201 \
    "POST /v1/api-keys"
jq -r .key "$work/out" >"$work/viewer_key"
viewer_key_id=$(jq -r .id "$work/out")
grep -q '^sfk_' "$work/viewer_key" || fail "the new API key isn't shown once:" "$work/out"
expect "$(call GET /v1/api-keys)" 200 "GET /v1/api-keys"
if grep -q "$(cat "$work/viewer_key")" "$work/out"; then fail "the key list shows a key:" "$work/out"; fi
expect "$(call_key "$work/viewer_key" GET /v1/me)" 200 "GET /v1/me with an API key"
jq -e --arg id "$user_id" '.user_id == $id and .roles == ["viewer"] and .system_admin == false' \
    "$work/out" >/dev/null || fail "the API key doesn't act as its owner with its role:" "$work/out"
expect "$(call_key "$work/viewer_key" POST /v1/api-keys '{"name": "from a key"}')" 403 \
    "POST /v1/api-keys with an API key"
expect "$(call_key "$work/viewer_key" GET /v1/members)" 403 "GET /v1/members with a viewer key"
# The system area (chapter 12) is for system admins only, whatever an org role.
for path in /v1/admin/stats /v1/admin/orgs /v1/admin/versions /v1/admin/deployment /v1/admin/integrations /v1/admin/temporal/schedules; do
    expect "$(call "GET" "$path")" 403 "GET $path as someone who isn't a system admin"
done
expect "$(call DELETE "/v1/api-keys/$viewer_key_id")" 204 "DELETE /v1/api-keys/{id}"
expect "$(call_key "$work/viewer_key" GET /v1/me)" 401 "GET /v1/me with a revoked API key"
expect "$(call POST /v1/api-keys '{"name": "ci-web admin key", "role": "admin", "expires_in_days": 1}')" 201 \
    "POST /v1/api-keys (admin)"
jq -r .key "$work/out" >"$work/admin_key"
expect "$(call_key "$work/admin_key" PATCH "/v1/members/$invited" '{"role": "viewer"}')" 403 \
    "PATCH /v1/members/{id} with an API key"
echo "API keys: a key acted as its owner with its role, couldn't make keys or change members, and stopped working once revoked"

# The tool policy: whatever the org has now is put back at the end.
expect "$(call GET /v1/security/tool-policy)" 200 "GET /v1/security/tool-policy"
cp "$work/out" "$work/policy.before"
body='{"denied_permissions": ["subprocess"], "max_output_chars": 5000, "allowed_hosts": ["api.example.com"]}'
expect "$(call PUT /v1/security/tool-policy "$body")" 200 "PUT /v1/security/tool-policy"
expect "$(call GET /v1/security/tool-policy)" 200 "GET /v1/security/tool-policy"
jq -e '.denied_permissions == ["subprocess"] and .max_output_chars == 5000 and .updated_at != null' \
    "$work/out" >/dev/null || fail "the tool policy wasn't saved:" "$work/out"
expect "$(call PUT /v1/security/tool-policy '{"allowed_hosts": ["not a host"]}')" 422 \
    "a tool policy with a bad host"
if jq -e '.updated_at == null' "$work/policy.before" >/dev/null; then
    expect "$(call DELETE /v1/security/tool-policy)" 204 "DELETE /v1/security/tool-policy"
else
    body=$(jq 'del(.org_id, .updated_at, .updated_by)' "$work/policy.before")
    expect "$(call PUT /v1/security/tool-policy "$body")" 200 "putting the tool policy back"
fi
echo "Tool policy: saved, a bad host refused, and put back as it was"

body='{"kind": "webhook_outbound", "name": "ci-web check", "config": {"callback_url": "https://example.com/hook"}}'
expect "$(call POST /v1/connections "$body")" 201 "POST /v1/connections (outgoing webhook)"
outbound=$(jq -r .id "$work/out")
body='{"kind": "webhook_inbound", "name": "ci-web check in", "config": {"swarm_id": "none"}}'
expect "$(call POST /v1/connections "$body")" 201 "POST /v1/connections (incoming webhook)"
inbound=$(jq -r .id "$work/out")
jq -e '.webhook_token | length > 20' "$work/out" >/dev/null || fail "no one-time webhook address:" "$work/out"
expect "$(call GET /v1/connections)" 200 "GET /v1/connections"
jq -e --arg a "$outbound" --arg b "$inbound" '[.[].id] | index($a) and index($b)' "$work/out" >/dev/null ||
    fail "the new connections aren't listed:" "$work/out"
if grep -q webhook_token "$work/out"; then fail "the list shows a webhook's secret:" "$work/out"; fi
expect "$(call DELETE "/v1/connections/$outbound")" 204 "DELETE /v1/connections/{id}"
expect "$(call DELETE "/v1/connections/$inbound")" 204 "DELETE /v1/connections/{id}"
echo "Connections: an outgoing and an incoming webhook were added (its address shown once) and removed"

# The mailbox for the email tools: only when the org has none, so a real
# one is never touched. A server that can't be reached shows as an error.
code=$(call GET /v1/mail-account)
if [ "$code" = 404 ]; then
    body='{"from_address": "ci-web@example.com", "password": "ci-not-a-password", "smtp_host": "127.0.0.1", "smtp_port": 9, "smtp_security": "none", "allowed_recipients": ["@example.com"]}'
    expect "$(call PUT /v1/mail-account "$body")" 200 "PUT /v1/mail-account"
    if grep -q ci-not-a-password "$work/out"; then fail "the mailbox shows its password:" "$work/out"; fi
    expect "$(call POST /v1/mail-account/check)" 200 "POST /v1/mail-account/check"
    jq -e '.smtp.ok == false and (.smtp.error | length) > 0 and .imap == null' "$work/out" >/dev/null ||
        fail "checking an unreachable mail server didn't report an error:" "$work/out"
    expect "$(call DELETE /v1/mail-account)" 204 "DELETE /v1/mail-account"
    expect "$(call GET /v1/mail-account)" 404 "GET /v1/mail-account after deleting it"
    echo "Mail: a mailbox was saved (password not shown), its check reported the unreachable server, and it was deleted"
else
    expect "$code" 200 "GET /v1/mail-account"
    echo "Mail: the org already has a mailbox, left as it is"
fi

expect "$(call GET "/v1/audit/events?action=member.*&actor_id=$user_id&limit=50")" 200 "GET /v1/audit/events"
jq -e --arg id "$user_id" 'map(select(.actor_id == $id) | .action) | index("member.invite") and
    index("member.role_change")' "$work/out" >/dev/null ||
    fail "the audit log doesn't show this check's invite and role change:" "$work/out"
expect "$(call GET /v1/audit/verify)" 200 "GET /v1/audit/verify"
jq -e '.ok and .events_checked > 0' "$work/out" >/dev/null || fail "the audit chain doesn't check out:" "$work/out"
echo "Audit log: this check's actions are there and the chain is intact"

# Handing over last: the token still says admin until the next sign-in.
expect "$(call POST "/v1/members/$invited/handover" '{"your_role": "editor"}')" 200 \
    "POST /v1/members/{id}/handover"
jq -e '.new_admin.role == "admin" and .you.role == "editor"' "$work/out" >/dev/null ||
    fail "the handover didn't swap the roles:" "$work/out"
sign_in_as editor
expect "$(call GET /v1/members)" 403 "GET /v1/members after handing over"
expect "$(call_key "$work/admin_key" GET /v1/me)" 401 "the former admin's admin API key after handing over"
echo "Members: the admin role was handed over; signed in again, the former admin is an editor, and their admin API key was revoked"
echo "the web interface works"
