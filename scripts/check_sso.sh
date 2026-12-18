#!/bin/sh
# Checks the one sign-in for the system tools end to end on an install
# (docs/deployment/sso.md): a system administrator signs in to Grafana
# (as a Grafana server admin) and to the Temporal UI, and may read the
# deployment settings; an org admin who isn't a system administrator is
# turned away by all three.
#
#   ZITADEL_ADMIN_TOKEN=... LOGIN_CLIENT_TOKEN=... ORG_ID=... PROJECT_ID=... \
#     SYSTEM_PROJECT_ID=... scripts/check_sso.sh AUTH_URL API_URL GRAFANA_URL \
#     TEMPORAL_URL [curl options...]
#
# ZITADEL_ADMIN_TOKEN is an instance admin's token, LOGIN_CLIENT_TOKEN the
# login UI's own token; ORG_ID and PROJECT_ID are the seed's and
# SYSTEM_PROJECT_ID the "SwarmForge System" project's (state.json: seed,
# sso). An empty TEMPORAL_URL skips the Temporal UI.
#
# It signs in the way a browser does: each tool sends it to Zitadel, and
# Zitadel's session API stands in for the login page. The two throwaway
# users (one with system_admin in the platform org, granted on both
# projects as deploy/ensure_system_access.py keeps them, one org admin)
# and a throwaway app of the main project (for the API check) are
# deleted at the end. Meant for CI and test installs: used by
# .github/workflows/deploy.yml.
set -eu
# The curl options are split into words on purpose; never glob them ("*").
set -f

auth="$1"
api_url="$2"
grafana="$3"
temporal="$4"
shift 4
: "${ZITADEL_ADMIN_TOKEN:?set ZITADEL_ADMIN_TOKEN to an instance admin token}"
: "${LOGIN_CLIENT_TOKEN:?set LOGIN_CLIENT_TOKEN to the login UI token}"
: "${ORG_ID:?set ORG_ID to the seeded org id}"
: "${PROJECT_ID:?set PROJECT_ID to the seeded project id}"
: "${SYSTEM_PROJECT_ID:?set SYSTEM_PROJECT_ID to the SwarmForge System project id}"
opts="$*"

work=$(mktemp -d)
chmod 700 "$work"
admin_header="$work/admin"
login_header="$work/login"
printf 'Authorization: Bearer %s\n' "$ZITADEL_ADMIN_TOKEN" >"$admin_header"
printf 'Authorization: Bearer %s\n' "$LOGIN_CLIENT_TOKEN" >"$login_header"
app_id=""
cleanup() {
    if [ -f "$work/users" ]; then
        while read -r id; do
            # shellcheck disable=SC2086
            curl -fsS -X DELETE -H "@$admin_header" -H "x-zitadel-orgid: $ORG_ID" $opts \
                "$auth/management/v1/users/$id" >/dev/null </dev/null || true
        done <"$work/users"
    fi
    # shellcheck disable=SC2086
    if [ -n "$app_id" ]; then
        curl -fsS -X DELETE -H "@$admin_header" -H "x-zitadel-orgid: $ORG_ID" $opts \
            "$auth/management/v1/projects/$PROJECT_ID/apps/$app_id" >/dev/null || true
    fi
    rm -rf "$work"
}
trap cleanup EXIT

zitadel() {
    method="$1"
    path="$2"
    body="$3"
    # shellcheck disable=SC2086
    curl -fsS -X "$method" -H "@$admin_header" -H "x-zitadel-orgid: $ORG_ID" \
        -H 'Content-Type: application/json' $opts -d "$body" "$auth$path"
}

stamp=$(date +%s)
SWARMFORGE_CHECK_PASSWORD="Aa1!$(openssl rand -hex 16)"
export SWARMFORGE_CHECK_PASSWORD

# new_user NAME ROLES-ON-THE-MAIN-PROJECT [ROLES-ON-THE-SYSTEM-PROJECT]
new_user() {
    jq -n --arg org "$ORG_ID" --arg name "$1" '{
        organization: {orgId: $org}, username: $name,
        profile: {givenName: "SSO", familyName: "Check"},
        email: {email: ($name + "@example.com"), isVerified: true},
        password: {password: env.SWARMFORGE_CHECK_PASSWORD, changeRequired: false}}' >"$work/user.json"
    id=$(zitadel POST /v2/users/human "@$work/user.json" | jq -r .userId)
    # Written down for the cleanup (this runs in a subshell).
    echo "$id" >>"$work/users"
    zitadel POST "/management/v1/users/$id/grants" \
        "{\"projectId\": \"$PROJECT_ID\", \"roleKeys\": $2}" >/dev/null
    if [ -n "${3:-}" ]; then
        zitadel POST "/management/v1/users/$id/grants" \
            "{\"projectId\": \"$SYSTEM_PROJECT_ID\", \"roleKeys\": $3}" >/dev/null
    fi
    echo "$id"
}

sysadmin=$(new_user "ci-sso-sysadmin-$stamp" '["admin", "system_admin"]' '["system_admin"]')
orgadmin=$(new_user "ci-sso-orgadmin-$stamp" '["admin"]')

# shellcheck disable=SC2086
login_uid=$(curl -fsS -H "@$login_header" $opts "$auth/auth/v1/users/me" | jq -r .user.id)

# finish USER_ID AUTHORIZE_URL: a sign-in Zitadel started (for the login
# client, as the login page does) finished with a session from the
# user's password. Prints the URL Zitadel sends the browser back to;
# fails when Zitadel refuses the user.
finish() {
    # Zitadel finds a client it has just created only a moment later (its
    # read side catches up on its own), so a fresh app gets a few tries.
    request_id=""
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        # shellcheck disable=SC2086
        answer=$(curl -sS -o /dev/null -w '%{http_code} %{redirect_url}' \
            -H "x-zitadel-login-client: $login_uid" $opts "$2")
        location=${answer#* }
        request_id=$(printf '%s' "$location" | sed -n 's/.*[?&]authRequest=\([^&]*\).*/\1/p')
        [ -n "$request_id" ] && break
        sleep 2
    done
    if [ -z "$request_id" ]; then
        echo "Zitadel didn't start a sign-in for the login client (HTTP ${answer%% *}, redirect: $location)" >&2
        return 1
    fi
    jq -n --arg id "$1" '{checks: {user: {userId: $id},
        password: {password: env.SWARMFORGE_CHECK_PASSWORD}}}' >"$work/session.json"
    # shellcheck disable=SC2086
    curl -fsS -X POST -H "@$login_header" -H 'Content-Type: application/json' $opts \
        -d "@$work/session.json" "$auth/v2/sessions" >"$work/session"
    jq '{session: {sessionId: .sessionId, sessionToken: .sessionToken}}' "$work/session" >"$work/finish.json"
    # shellcheck disable=SC2086
    curl -sS -o "$work/callback" -w '%{http_code}' -X POST -H "@$login_header" \
        -H 'Content-Type: application/json' $opts -d "@$work/finish.json" \
        "$auth/v2/oidc/auth_requests/$request_id" >"$work/callback_code"
    if [ "$(cat "$work/callback_code")" != 200 ]; then
        echo "Zitadel refused the sign-in ($(cat "$work/callback_code")): $(jq -c '.message? // .' "$work/callback")" >&2
        return 1
    fi
    jq -r .callbackUrl "$work/callback"
}

# browser USER_ID START_URL JAR: a browser that opens START_URL (the tool
# sends it to Zitadel), signs in, and comes back to the tool. Fails when
# Zitadel or the tool turns the user away.
browser() {
    # shellcheck disable=SC2086
    to_zitadel=$(curl -sS -o /dev/null -w '%{redirect_url}' -c "$3" -b "$3" $opts "$2")
    case "$to_zitadel" in
        "$auth"/oauth/v2/authorize*) ;;
        *) echo "$2 didn't send the browser to Zitadel (redirect: $to_zitadel)" >&2; return 1 ;;
    esac
    back=$(finish "$1" "$to_zitadel") || return 1
    # shellcheck disable=SC2086
    curl -sS -o "$work/back" -w '%{http_code} %{redirect_url}\n' -c "$3" -b "$3" $opts "$back" >"$work/back_code"
    read -r code next <"$work/back_code" || true
    if [ "$code" != 302 ] && [ "$code" != 303 ]; then
        echo "the tool answered the sign-in with $code: $(head -c 300 "$work/back")" >&2
        return 1
    fi
    echo "${next:-}"
}

# -- Grafana ---------------------------------------------------------------
grafana_get() {
    # shellcheck disable=SC2086
    curl -sS -o "$work/grafana" -w '%{http_code}' -b "$1" $opts "$grafana$2"
}
jar="$work/grafana-sysadmin"
browser "$sysadmin" "$grafana/login/generic_oauth" "$jar" >/dev/null
code=$(grafana_get "$jar" /api/user)
if [ "$code" != 200 ] || ! jq -e '.isGrafanaAdmin == true' "$work/grafana" >/dev/null; then
    echo "Grafana didn't let the system administrator in as a server admin ($code):"
    cat "$work/grafana"; echo; exit 1
fi
echo "Grafana: the system administrator signed in through Zitadel, as a Grafana server admin"

jar="$work/grafana-orgadmin"
if browser "$orgadmin" "$grafana/login/generic_oauth" "$jar" >/dev/null 2>"$work/why"; then
    code=$(grafana_get "$jar" /api/user)
    if [ "$code" = 200 ]; then
        echo "Grafana let an org admin who isn't a system administrator in:"; cat "$work/grafana"; exit 1
    fi
fi
echo "Grafana: an org admin was turned away ($(head -c 200 "$work/why"))"

# -- the Temporal UI -------------------------------------------------------
if [ -n "$temporal" ]; then
    temporal_get() {
        # shellcheck disable=SC2086
        curl -sS -o "$work/temporal" -w '%{http_code}' -b "$1" $opts "$temporal$2"
    }
    touch "$work/empty-jar"
    code=$(temporal_get "$work/empty-jar" /)
    if [ "$code" = 200 ]; then
        echo "the Temporal UI answered without a sign-in"; exit 1
    fi
    jar="$work/temporal-sysadmin"
    browser "$sysadmin" "$temporal/oauth2/start?rd=%2F" "$jar" >/dev/null
    code=$(temporal_get "$jar" /api/v1/namespaces)
    if [ "$code" != 200 ] || ! jq -e '.namespaces | length > 0' "$work/temporal" >/dev/null; then
        echo "the Temporal UI didn't list the namespaces for the system administrator ($code):"
        head -c 500 "$work/temporal"; echo; exit 1
    fi
    echo "Temporal UI: the system administrator signed in and sees $(jq '.namespaces | length' "$work/temporal") namespace(s)"

    jar="$work/temporal-orgadmin"
    if browser "$orgadmin" "$temporal/oauth2/start?rd=%2F" "$jar" >/dev/null 2>"$work/why"; then
        code=$(temporal_get "$jar" /api/v1/namespaces)
        if [ "$code" = 200 ]; then
            echo "the Temporal UI let an org admin who isn't a system administrator in"; exit 1
        fi
    fi
    echo "Temporal UI: an org admin was turned away ($(head -c 200 "$work/why"))"
fi

# -- the API's deployment settings -----------------------------------------
# A public app of the main project, asking for each role by name as a
# front end does (the project doesn't assert roles by itself).
redirect="https://sso-check.invalid/callback"
zitadel POST "/management/v1/projects/$PROJECT_ID/apps/oidc" "{
    \"name\": \"ci-sso-check-$stamp\", \"redirectUris\": [\"$redirect\"],
    \"responseTypes\": [\"OIDC_RESPONSE_TYPE_CODE\"],
    \"grantTypes\": [\"OIDC_GRANT_TYPE_AUTHORIZATION_CODE\"],
    \"appType\": \"OIDC_APP_TYPE_USER_AGENT\", \"authMethodType\": \"OIDC_AUTH_METHOD_TYPE_NONE\",
    \"accessTokenType\": \"OIDC_TOKEN_TYPE_JWT\",
    \"accessTokenRoleAssertion\": true, \"idTokenRoleAssertion\": true}" >"$work/app.json"
app_id=$(jq -r .appId "$work/app.json")
client_id=$(jq -r .clientId "$work/app.json")
scope="openid urn:zitadel:iam:org:project:id:$PROJECT_ID:aud urn:zitadel:iam:user:resourceowner"
for role in admin editor viewer system_admin; do
    scope="$scope urn:zitadel:iam:org:project:role:$role"
done

# api_token USER_ID: signs in through the app and prints a bearer header.
api_token() {
    verifier=$(openssl rand -hex 32)
    challenge=$(printf '%s' "$verifier" | openssl dgst -sha256 -binary | openssl base64 -A | tr '+/' '-_' | tr -d '=')
    query="client_id=$client_id&redirect_uri=$(printf '%s' "$redirect" | jq -sRr @uri)"
    query="$query&response_type=code&scope=$(printf '%s' "$scope" | jq -sRr @uri)"
    query="$query&code_challenge=$challenge&code_challenge_method=S256"
    back=$(finish "$1" "$auth/oauth/v2/authorize?$query")
    code=$(printf '%s' "$back" | sed -n 's/.*[?&]code=\([^&]*\).*/\1/p')
    # shellcheck disable=SC2086
    curl -fsS $opts --data-urlencode grant_type=authorization_code --data-urlencode "code=$code" \
        --data-urlencode "redirect_uri=$redirect" --data-urlencode "client_id=$client_id" \
        --data-urlencode "code_verifier=$verifier" \
        "$auth/oauth/v2/token" | jq -r '"Authorization: Bearer " + .access_token'
}

settings() {
    # shellcheck disable=SC2086
    curl -sS -o "$work/settings" -w '%{http_code}' -H "@$1" $opts "$api_url/v1/deployment/settings"
}

# A new role grant can take a moment to apply, so sign in again until
# the API sees the system administrator.
tries=0
while :; do
    api_token "$sysadmin" >"$work/sysadmin-header"
    code=$(settings "$work/sysadmin-header")
    [ "$code" = 200 ] && break
    tries=$((tries + 1))
    if [ "$tries" -ge 8 ]; then
        echo "GET /v1/deployment/settings answered $code for the system administrator:"
        cat "$work/settings"; echo; exit 1
    fi
    sleep 3
done
echo "API: the system administrator reads the deployment settings"

api_token "$orgadmin" >"$work/orgadmin-header"
code=$(settings "$work/orgadmin-header")
if [ "$code" != 403 ]; then
    echo "GET /v1/deployment/settings answered $code for an org admin (expected 403):"
    cat "$work/settings"; echo; exit 1
fi
echo "API: an org admin gets 403 on the deployment settings"

# -- the system admin API (docs/deployment/admin-api.md) -------------------
# admin_api HEADER METHOD PATH [BODY]: prints the status; the body is in
# $work/admin.
admin_api() {
    printf '%s' "${4:-}" >"$work/admin-body"
    if [ -n "${4:-}" ]; then
        # shellcheck disable=SC2086
        curl -sS -o "$work/admin" -w '%{http_code}' -X "$2" -H "@$1" \
            -H 'Content-Type: application/json' $opts -d "@$work/admin-body" "$api_url/v1/admin$3"
    else
        # shellcheck disable=SC2086
        curl -sS -o "$work/admin" -w '%{http_code}' -X "$2" -H "@$1" $opts "$api_url/v1/admin$3"
    fi
}
expect() {
    if [ "$1" != "$2" ]; then
        echo "$3 answered $1 (expected $2):"; head -c 800 "$work/admin"; echo; exit 1
    fi
}
service_status() {
    jq -r --arg s "$1" '.services[] | select(.name == $s) | .status' "$work/admin"
}
expect "$(admin_api "$work/orgadmin-header" GET /overview)" 403 "GET /v1/admin/overview (org admin)"
expect "$(admin_api "$work/sysadmin-header" GET /overview)" 200 "GET /v1/admin/overview"
if [ "$(service_status zitadel)" != ok ] || [ "$(service_status temporal)" != ok ]; then
    echo "the admin overview doesn't show Zitadel and Temporal as ok:"; jq -c .services "$work/admin"; exit 1
fi
case "$(service_status grafana)" in
    ok | degraded) ;;
    *) echo "the admin overview can't reach Grafana:"; jq -c .services "$work/admin"; exit 1 ;;
esac
echo "Admin API: the overview reaches Zitadel, Grafana and Temporal; an org admin gets 403"
expect "$(admin_api "$work/sysadmin-header" GET /identity)" 200 "GET /v1/admin/identity"
if ! jq -e '.settings_configured and .login.password_login' "$work/admin" >/dev/null; then
    echo "the admin API can't read Zitadel's sign-in settings:"; cat "$work/admin"; echo; exit 1
fi
expect "$(admin_api "$work/sysadmin-header" GET /monitoring)" 200 "GET /v1/admin/monitoring"
if ! jq -e '.configured and (.alerts | length > 0)' "$work/admin" >/dev/null; then
    echo "the admin API can't read Grafana's alerts:"; head -c 800 "$work/admin"; echo; exit 1
fi
alerts=$(jq '.alerts | length' "$work/admin")
expect "$(admin_api "$work/sysadmin-header" GET /temporal)" 200 "GET /v1/admin/temporal"
jq -e '.healthy' "$work/admin" >/dev/null
echo "Admin API: reads Zitadel's sign-in settings, Grafana's $alerts alert rules and Temporal"
# A new system admin through the API alone (no installer run): granted on
# the main project and on the system tools' project, then taken back.
expect "$(admin_api "$work/sysadmin-header" POST /system-admins "{\"user_id\": \"$orgadmin\"}")" 201 \
    "POST /v1/admin/system-admins"
expect "$(admin_api "$work/sysadmin-header" GET /system-admins)" 200 "GET /v1/admin/system-admins"
if ! jq -e --arg id "$orgadmin" '.[] | select(.user_id == $id) | .tools_access' "$work/admin" >/dev/null; then
    echo "the new system admin isn't listed with access to the system tools:"; cat "$work/admin"; echo; exit 1
fi
expect "$(admin_api "$work/sysadmin-header" DELETE "/system-admins/$orgadmin")" 204 \
    "DELETE /v1/admin/system-admins/{id}"
echo "Admin API: granted system_admin (with the system tools) and took it back"
echo "the one sign-in for the system tools works"
