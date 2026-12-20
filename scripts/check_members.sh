#!/bin/sh
# Checks org member management (/v1/members) end to end on an install:
# signs in to the API as an org admin and lists the org's members, then
# invites someone (the install must hand out invitations as links, the
# default without a mail server) and removes them again.
#
#   ZITADEL_ADMIN_TOKEN=... LOGIN_CLIENT_TOKEN=... ORG_ID=... PROJECT_ID=... \
#     scripts/check_members.sh AUTH_URL API_URL [curl options...]
#
# ZITADEL_ADMIN_TOKEN is an instance admin's token (the admin API's own
# account, zitadel_admin_api_token in secrets.json; Zitadel's first-start
# admin.pat expires a day after install), LOGIN_CLIENT_TOKEN the login
# UI's own token (login-client.pat in Zitadel's first-start volume); ORG_ID and
# PROJECT_ID are the seed's (state.json).
#
# It signs in the way a person does: a throwaway user with the org's
# `admin` role and a random password, through a throwaway OIDC app of the
# project (Zitadel puts the roles claim the API reads only into tokens of
# the project's own apps), with Zitadel's session API standing in for the
# login page. Both are deleted at the end. Meant for CI and test
# installs: used by .github/workflows/deploy.yml.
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

# Tokens go to curl in header files, never on its command line.
work=$(mktemp -d)
chmod 700 "$work"
admin_header="$work/admin"
user_header="$work/user"
login_header="$work/login"
printf 'Authorization: Bearer %s\n' "$ZITADEL_ADMIN_TOKEN" >"$admin_header"
printf 'Authorization: Bearer %s\n' "$LOGIN_CLIENT_TOKEN" >"$login_header"
user_id=""
app_id=""
cleanup() {
    # shellcheck disable=SC2086
    if [ -n "$user_id" ]; then
        curl -fsS -X DELETE -H "@$admin_header" -H "x-zitadel-orgid: $ORG_ID" $opts \
            "$auth/management/v1/users/$user_id" >/dev/null || true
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

name="ci-members-check-$(date +%s)"
redirect="https://members-check.invalid/callback"
SWARMFORGE_CHECK_PASSWORD="Aa1!$(openssl rand -hex 16)"
export SWARMFORGE_CHECK_PASSWORD

# The admin user, with a password (from the environment, never on a
# command line) and the org's admin role.
jq -n --arg org "$ORG_ID" --arg name "$name" '{
    organization: {orgId: $org}, username: $name,
    profile: {givenName: "Members", familyName: "Check"},
    email: {email: ($name + "@example.com"), isVerified: true},
    password: {password: env.SWARMFORGE_CHECK_PASSWORD, changeRequired: false}}' >"$work/user.json"
user_id=$(zitadel POST /v2/users/human "@$work/user.json" | jq -r .userId)
zitadel POST "/management/v1/users/$user_id/grants" \
    "{\"projectId\": \"$PROJECT_ID\", \"roleKeys\": [\"admin\"]}" >/dev/null

# A public OIDC app of the project (PKCE, signed JWTs with the roles in
# them, like the app a front end would use).
zitadel POST "/management/v1/projects/$PROJECT_ID/apps/oidc" "{
    \"name\": \"$name\", \"redirectUris\": [\"$redirect\"],
    \"responseTypes\": [\"OIDC_RESPONSE_TYPE_CODE\"],
    \"grantTypes\": [\"OIDC_GRANT_TYPE_AUTHORIZATION_CODE\"],
    \"appType\": \"OIDC_APP_TYPE_USER_AGENT\", \"authMethodType\": \"OIDC_AUTH_METHOD_TYPE_NONE\",
    \"accessTokenType\": \"OIDC_TOKEN_TYPE_JWT\",
    \"accessTokenRoleAssertion\": true, \"idTokenRoleAssertion\": true}" >"$work/app.json"
app_id=$(jq -r .appId "$work/app.json")
client_id=$(jq -r .clientId "$work/app.json")

# shellcheck disable=SC2086
login_uid=$(curl -fsS -H "@$login_header" $opts "$auth/auth/v1/users/me" | jq -r .user.id)
# The project doesn't assert roles by itself (projectRoleAssertion is
# off), so the sign-in asks for each role by name, as a front end would;
# Zitadel then puts the user's roles in the claim the API reads.
scope="openid urn:zitadel:iam:org:project:id:$PROJECT_ID:aud urn:zitadel:iam:user:resourceowner"
scope="$scope urn:zitadel:iam:org:project:role:admin urn:zitadel:iam:org:project:role:editor"
scope="$scope urn:zitadel:iam:org:project:role:viewer"
# The sign-in: an authorization request on behalf of the login client
# (as the login page does), a session from the user's password, the
# request finished with that session, and the code traded for a token.
sign_in() {
    verifier=$(openssl rand -hex 32)
    challenge=$(printf '%s' "$verifier" | openssl dgst -sha256 -binary | openssl base64 -A | tr '+/' '-_' | tr -d '=')
    # shellcheck disable=SC2086
    location=$(curl -sS -o /dev/null -w '%{redirect_url}' -H "x-zitadel-login-client: $login_uid" $opts -G \
        --data-urlencode "client_id=$client_id" --data-urlencode "redirect_uri=$redirect" \
        --data-urlencode response_type=code --data-urlencode "scope=$scope" \
        --data-urlencode "code_challenge=$challenge" --data-urlencode code_challenge_method=S256 \
        "$auth/oauth/v2/authorize")
    request_id=$(printf '%s' "$location" | sed -n 's/.*[?&]authRequest=\([^&]*\).*/\1/p')
    if [ -z "$request_id" ]; then
        echo "Zitadel didn't start a sign-in for the login client (redirect: $location)"; exit 1
    fi
    jq -n --arg id "$user_id" '{checks: {user: {userId: $id},
        password: {password: env.SWARMFORGE_CHECK_PASSWORD}}}' >"$work/session.json"
    # shellcheck disable=SC2086
    curl -fsS -X POST -H "@$login_header" -H 'Content-Type: application/json' $opts \
        -d "@$work/session.json" "$auth/v2/sessions" >"$work/session"
    jq '{session: {sessionId: .sessionId, sessionToken: .sessionToken}}' "$work/session" >"$work/finish.json"
    # shellcheck disable=SC2086
    code=$(curl -fsS -X POST -H "@$login_header" -H 'Content-Type: application/json' $opts \
        -d "@$work/finish.json" "$auth/v2/oidc/auth_requests/$request_id" |
        jq -r .callbackUrl | sed -n 's/.*[?&]code=\([^&]*\).*/\1/p')
    # shellcheck disable=SC2086
    curl -fsS $opts --data-urlencode grant_type=authorization_code --data-urlencode "code=$code" \
        --data-urlencode "redirect_uri=$redirect" --data-urlencode "client_id=$client_id" \
        --data-urlencode "code_verifier=$verifier" \
        "$auth/oauth/v2/token" | jq -r '"Authorization: Bearer " + .access_token' >"$user_header"
}

# The names of a token's claims (no values) and its role claims.
claims() {
    sed 's/^Authorization: Bearer //' "$user_header" | cut -d. -f2 | tr '_-' '/+' |
        { b=$(cat); while [ $((${#b} % 4)) -ne 0 ]; do b="$b="; done; printf '%s' "$b"; } |
        base64 -d 2>/dev/null
}

# A new role grant can take a moment to apply, so sign in again until
# the token carries the role.
tries=0
until sign_in && claims | jq -e '."urn:zitadel:iam:org:project:roles".admin' >/dev/null 2>&1; do
    tries=$((tries + 1))
    if [ "$tries" -ge 8 ]; then
        echo "the token never carried the admin role; its claims:"
        claims | jq '{claims: keys, roles: with_entries(select(.key | test("roles")))}' || true
        echo "the user's grants:"
        zitadel POST /management/v1/users/grants/_search \
            "{\"queries\": [{\"userIdQuery\": {\"userId\": \"$user_id\"}}]}" |
            jq '[.result[]? | {projectId, roleKeys, state}]' || true
        echo "the app's token settings:"
        # shellcheck disable=SC2086
        curl -fsS -H "@$admin_header" -H "x-zitadel-orgid: $ORG_ID" $opts \
            "$auth/management/v1/projects/$PROJECT_ID/apps/$app_id" |
            jq '.app.oidcConfig | {accessTokenType, accessTokenRoleAssertion, idTokenRoleAssertion}' || true
        echo "userinfo (claim names and role claims):"
        # shellcheck disable=SC2086
        curl -sS -H "@$user_header" $opts "$auth/oidc/v1/userinfo" |
            jq '{claims: keys, roles: with_entries(select(.key | test("roles")))}' || true
        echo "the project's settings:"
        # shellcheck disable=SC2086
        curl -fsS -H "@$admin_header" -H "x-zitadel-orgid: $ORG_ID" $opts \
            "$auth/management/v1/projects/$PROJECT_ID" |
            jq '.project | {projectRoleAssertion, projectRoleCheck, hasProjectCheck}' || true
        exit 1
    fi
    sleep 3
done
echo "signed in as $name (org admin)"

members() {
    method="$1"
    path="$2"
    shift 2
    # shellcheck disable=SC2086
    curl -sS -o "$work/out" -w '%{http_code}' -X "$method" -H "@$user_header" \
        -H 'Content-Type: application/json' $opts "$@" "$api_url/v1/members$path"
}

# Right after an upgrade the members Job restarts the API once more, and
# for a few seconds the ingress can still send a request to the pod that is
# shutting down; it answers with its own plain "Bad Gateway". The API's own
# errors are JSON, so only that proxy answer is retried.
for _ in 1 2 3 4 5 6 7 8 9 10; do
    code=$(members GET "")
    case "$code" in
        502 | 503 | 504) jq -e . "$work/out" >/dev/null 2>&1 || { sleep 3; continue; } ;;
    esac
    break
done
if [ "$code" != 200 ]; then
    echo "GET /v1/members answered $code:"; cat "$work/out"; echo
    claims | jq '{claims: keys, roles: with_entries(select(.key | test("roles")))}' || true
    exit 1
fi
jq -e --arg id "$user_id" 'map(.user_id) | index($id) != null' "$work/out" >/dev/null
echo "GET /v1/members: $(jq length "$work/out") member(s), the signed-in admin among them"

email="$name-invitee@example.com"
code=$(members POST /invitations -d "{\"email\": \"$email\", \"role\": \"viewer\"}")
if [ "$code" != 201 ]; then
    echo "POST /v1/members/invitations answered $code:"; cat "$work/out"; echo; exit 1
fi
jq -e '.created == true and (.invite_link | type == "string") and .role == "viewer"' "$work/out" >/dev/null
invited=$(jq -r .user_id "$work/out")
echo "POST /v1/members/invitations: created $email with an invitation link"

code=$(members GET "")
jq -e --arg id "$invited" 'map(.user_id) | index($id) != null' "$work/out" >/dev/null
code=$(members DELETE "/$invited?delete_user=true")
if [ "$code" != 204 ]; then
    echo "DELETE /v1/members/$invited answered $code:"; cat "$work/out"; echo; exit 1
fi
echo "DELETE /v1/members/{id}: removed again"
echo "member management works"
