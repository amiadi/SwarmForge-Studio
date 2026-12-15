#!/bin/sh
# Checks org member management (/v1/members) end to end on an install:
# signs in to the API as an org admin and lists the org's members, then
# invites someone (the install must hand out invitations as links, the
# default without a mail server) and removes them again.
#
#   ZITADEL_ADMIN_TOKEN=... ORG_ID=... PROJECT_ID=... \
#     scripts/check_members.sh AUTH_URL API_URL [curl options...]
#
# ZITADEL_ADMIN_TOKEN is an instance admin's token (on a fresh install,
# the one-time token Zitadel wrote on its first start); ORG_ID and
# PROJECT_ID are the seed's (state.json). It signs in as a throwaway
# machine user that it gives the org's `admin` role and deletes at the
# end. Meant for CI and test installs: used by .github/workflows/deploy.yml.
set -eu
# The curl options are split into words on purpose; never glob them ("*").
set -f

auth="$1"
api_url="$2"
shift 2
: "${ZITADEL_ADMIN_TOKEN:?set ZITADEL_ADMIN_TOKEN to an instance admin token}"
: "${ORG_ID:?set ORG_ID to the seeded org id}"
: "${PROJECT_ID:?set PROJECT_ID to the seeded project id}"
opts="$*"

# Tokens go to curl in header files, never on its command line.
work=$(mktemp -d)
chmod 700 "$work"
admin_header="$work/admin"
user_header="$work/user"
printf 'Authorization: Bearer %s\n' "$ZITADEL_ADMIN_TOKEN" >"$admin_header"
user_id=""
cleanup() {
    if [ -n "$user_id" ]; then
        # shellcheck disable=SC2086
        curl -fsS -X DELETE -H "@$admin_header" -H "x-zitadel-orgid: $ORG_ID" $opts \
            "$auth/management/v1/users/$user_id" >/dev/null || true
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
user_id=$(zitadel POST /management/v1/users/machine \
    "{\"userName\": \"$name\", \"name\": \"members check\", \"accessTokenType\": \"ACCESS_TOKEN_TYPE_JWT\"}" |
    jq -r .userId)
zitadel POST "/management/v1/users/$user_id/grants" \
    "{\"projectId\": \"$PROJECT_ID\", \"roleKeys\": [\"admin\"]}" >/dev/null
zitadel PUT "/management/v1/users/$user_id/secret" '{}' >"$work/client"
# A machine user signs in for itself (no application), so it asks for
# the roles by name: the role scope and the roles of the projects in its
# audience.
scope="openid urn:zitadel:iam:org:project:id:$PROJECT_ID:aud urn:zitadel:iam:org:project:roles"
scope="$scope urn:zitadel:iam:org:projects:roles urn:zitadel:iam:org:project:role:admin"
scope="$scope urn:zitadel:iam:user:resourceowner"
# shellcheck disable=SC2086
curl -fsS $opts -u "$(jq -r .clientId "$work/client"):$(jq -r .clientSecret "$work/client")" \
    --data-urlencode grant_type=client_credentials --data-urlencode "scope=$scope" \
    "$auth/oauth/v2/token" | jq -r '"Authorization: Bearer " + .access_token' >"$user_header"
echo "signed in as $name (org admin)"

members() {
    method="$1"
    path="$2"
    shift 2
    # shellcheck disable=SC2086
    curl -sS -o "$work/out" -w '%{http_code}' -X "$method" -H "@$user_header" \
        -H 'Content-Type: application/json' $opts "$@" "$api_url/v1/members$path"
}

code=$(members GET "")
if [ "$code" != 200 ]; then
    echo "GET /v1/members answered $code:"; cat "$work/out"; echo
    # The names of the token's claims (no values) and the role claims, to
    # see why. The token is the check's own throwaway user's.
    sed 's/^Authorization: Bearer //' "$user_header" | cut -d. -f2 | tr '_-' '/+' |
        { b=$(cat); while [ $((${#b} % 4)) -ne 0 ]; do b="$b="; done; printf '%s' "$b"; } |
        base64 -d 2>/dev/null | jq '{claims: keys, roles: with_entries(select(.key | test("roles")))}' || true
    exit 1
fi
jq -e --arg id "$user_id" 'map(.user_id) | index($id) != null' "$work/out" >/dev/null
echo "GET /v1/members: $(jq length "$work/out") member(s), the signed-in admin among them"

email="$name@example.com"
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
