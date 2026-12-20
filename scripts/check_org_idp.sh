#!/bin/sh
# Checks an organization's own sign-in (/v1/org/identity) end to end on
# an install with the test identity providers (answers test_idp.enabled,
# docs/deployment/test-idp.md):
#
# - as an org admin, adds the test Samba domain as the org's LDAP
#   directory and signs in through it as alice (right and wrong password);
# - adds the test Keycloak realm as the org's OpenID Connect provider,
#   checks that Zitadel reaches it, then signs in through it as dana the
#   way a browser does (Keycloak's own login form), which proves Zitadel
#   trusts the install's CA and Keycloak sends people back to Zitadel,
#   with the admin's test sign-in API (sign-in-test, then its result);
# - adds the same Keycloak realm as the org's SAML provider (from its
#   metadata address), registers Zitadel's entity id and ACS address as a
#   SAML client in Keycloak (through Keycloak's admin API), checks the
#   provider and signs in through it as dana the same way;
# - checks that password sign-in can't be turned off by an admin who
#   never signed in through the org's provider;
# - removes the three providers (and the Keycloak SAML client) and puts the org back on the default settings.
#
#   ZITADEL_ADMIN_TOKEN=... LOGIN_CLIENT_TOKEN=... ORG_ID=... PROJECT_ID=... \
#   BIND_PASSWORD=... ALICE_PASSWORD=... DANA_PASSWORD=... KEYCLOAK_CLIENT_SECRET=... \
#   KEYCLOAK_ADMIN_PASSWORD=... \
#   DOMAIN=swarmforge.internal \
#     scripts/check_org_idp.sh AUTH_URL API_URL KEYCLOAK_URL [curl options...]
#
# The first four are as for scripts/check_members.sh (use the admin API's
# own account for ZITADEL_ADMIN_TOKEN, not the first-start token that
# expires a day after install); the passwords are
# the test_idp_* ones in secrets.json. Signs in as a throwaway org admin,
# deleted at the end. Used by .github/workflows/deploy.yml.
set -eu
# The curl options are split into words on purpose; never glob them ("*").
set -f

auth="$1"
api_url="$2"
keycloak="$3"
shift 3
: "${ZITADEL_ADMIN_TOKEN:?set ZITADEL_ADMIN_TOKEN to an instance admin token}"
: "${LOGIN_CLIENT_TOKEN:?set LOGIN_CLIENT_TOKEN to the login UI token}"
: "${ORG_ID:?set ORG_ID to the seeded org id}"
: "${PROJECT_ID:?set PROJECT_ID to the seeded project id}"
: "${BIND_PASSWORD:?set BIND_PASSWORD to the password of the test user ldapbind}"
: "${ALICE_PASSWORD:?set ALICE_PASSWORD to the password of the test user alice}"
: "${DANA_PASSWORD:?set DANA_PASSWORD to the password of the Keycloak test user dana}"
: "${KEYCLOAK_CLIENT_SECRET:?set KEYCLOAK_CLIENT_SECRET to the secret of the Keycloak client zitadel}"
: "${KEYCLOAK_ADMIN_PASSWORD:?set KEYCLOAK_ADMIN_PASSWORD to the password of the Keycloak admin user}"
: "${DOMAIN:?set DOMAIN to the domain of the install}"
opts="$*"
export BIND_PASSWORD ALICE_PASSWORD DANA_PASSWORD KEYCLOAK_CLIENT_SECRET KEYCLOAK_ADMIN_PASSWORD

work=$(mktemp -d)
chmod 700 "$work"
admin_header="$work/admin"
user_header="$work/user"
login_header="$work/login"
kc_header="$work/keycloak"
printf 'Authorization: Bearer %s\n' "$ZITADEL_ADMIN_TOKEN" >"$admin_header"
printf 'Authorization: Bearer %s\n' "$LOGIN_CLIENT_TOKEN" >"$login_header"
user_id=""
app_id=""
ldap_id=""
oidc_id=""
saml_id=""
kc_client=""
cleanup() {
    # shellcheck disable=SC2086
    for idp in $ldap_id $oidc_id $saml_id; do
        curl -sS -o /dev/null -X DELETE -H "@$user_header" $opts \
            "$api_url/v1/org/identity/providers/$idp" || true
    done
    # shellcheck disable=SC2086
    if [ -s "$user_header" ]; then
        curl -sS -o /dev/null -X DELETE -H "@$user_header" $opts \
            "$api_url/v1/org/identity/login" || true
    fi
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
    # shellcheck disable=SC2086
    if [ -n "$kc_client" ]; then
        curl -sS -o /dev/null -X DELETE -H "@$kc_header" $opts \
            "$keycloak/admin/realms/acme/clients/$kc_client" || true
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

name="ci-org-idp-check-$(date +%s)"
redirect="https://org-idp-check.invalid/callback"
SWARMFORGE_CHECK_PASSWORD="Aa1!$(openssl rand -hex 16)"
export SWARMFORGE_CHECK_PASSWORD

# The admin user, with a password (from the environment, never on a
# command line) and the org's admin role.
jq -n --arg org "$ORG_ID" --arg name "$name" '{
    organization: {orgId: $org}, username: $name,
    profile: {givenName: "OrgIdp", familyName: "Check"},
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

# The org's sign-in API: METHOD PATH [curl args]; the body in $work/out.
api() {
    method="$1"
    path="$2"
    shift 2
    # shellcheck disable=SC2086
    curl -sS -o "$work/out" -w '%{http_code}' -X "$method" -H "@$user_header" \
        -H 'Content-Type: application/json' $opts "$@" "$api_url/v1/org/identity$path"
}
expect() {
    want="$1"
    got="$2"
    what="$3"
    if [ "$got" != "$want" ]; then
        echo "$what answered $got, not $want:"; cat "$work/out"; echo; exit 1
    fi
}

code=$(api GET "")
expect 200 "$code" "GET /v1/org/identity"
jq -e --arg org "$ORG_ID" '.configured and .org.id == $org
    and .sign_in_scope == ("urn:zitadel:iam:org:id:" + $org)' "$work/out" >/dev/null
echo "GET /v1/org/identity: set up, for this org"

# --- the directory (Samba AD over LDAP, on the private network) -------------
base_dn=$(printf 'ad.%s' "$DOMAIN" | sed 's/^/DC=/; s/\./,DC=/g')
jq -n --arg dn "$base_dn" --arg bind "ldapbind@ad.$DOMAIN" '{
    name: "CI directory", servers: ["ldap://samba:389"], base_dn: $dn,
    bind_dn: $bind, bind_password: env.BIND_PASSWORD,
    user_object_classes: ["user"], user_filters: ["sAMAccountName", "userPrincipalName"]}' \
    >"$work/ldap.json"
code=$(api POST /providers/ldap -d "@$work/ldap.json")
expect 201 "$code" "POST /v1/org/identity/providers/ldap"
ldap_id=$(jq -r .id "$work/out")
jq -e '.kind == "ldap" and .on_login_page' "$work/out" >/dev/null
if grep -q "$BIND_PASSWORD" "$work/out"; then echo "the bind password came back"; exit 1; fi
echo "added the directory as an LDAP provider"

jq -n '{username: "alice", password: env.ALICE_PASSWORD}' >"$work/alice.json"
code=$(api POST "/providers/$ldap_id/test" -d "@$work/alice.json")
expect 200 "$code" "POST .../test (alice)"
if ! jq -e --arg mail "alice@ad.$DOMAIN" '.ok and (.email | ascii_downcase) == $mail' "$work/out" >/dev/null; then
    echo "alice couldn't sign in through the directory:"; cat "$work/out"; echo; exit 1
fi
echo "alice signed in through the directory ($(jq -r .display_name "$work/out"))"
code=$(api POST "/providers/$ldap_id/test" -d '{"username": "alice", "password": "not-her-password"}')
expect 200 "$code" "POST .../test (wrong password)"
jq -e '.ok == false' "$work/out" >/dev/null
echo "a wrong password is refused"

# --- the OpenID Connect provider (Keycloak) ------------------------------------
issuer="$keycloak/realms/acme"
jq -n --arg issuer "$issuer" '{name: "CI Keycloak", issuer: $issuer, client_id: "zitadel",
    client_secret: env.KEYCLOAK_CLIENT_SECRET}' >"$work/oidc.json"
code=$(api POST /providers/oidc -d "@$work/oidc.json")
expect 201 "$code" "POST /v1/org/identity/providers/oidc"
oidc_id=$(jq -r .id "$work/out")
echo "added Keycloak as an OpenID Connect provider"
code=$(api POST "/providers/$oidc_id/test")
expect 200 "$code" "POST .../test (Keycloak)"
kc_host=$(printf '%s' "$keycloak" | sed 's|^https://||; s|[:/].*||')
if ! jq -e --arg host "$kc_host" '.ok and .sign_in_host == $host' "$work/out" >/dev/null; then
    echo "Zitadel couldn't reach Keycloak:"; cat "$work/out"; echo; exit 1
fi
echo "Zitadel reaches Keycloak"

# The admin's test sign-in, as a browser does it: start it with the
# sign-in API, fill in Keycloak's own login form, follow Keycloak back to
# Zitadel and Zitadel back to the Sign-in page, then have the API read
# what the provider said.
code=$(api POST "/providers/$oidc_id/sign-in-test")
expect 200 "$code" "POST .../sign-in-test (Keycloak)"
auth_url=$(jq -r '.auth_url // empty' "$work/out")
jar="$work/cookies"
# shellcheck disable=SC2086
curl -fsS -c "$jar" -b "$jar" $opts "$auth_url" >"$work/form.html"
action=$(tr '\n' ' ' <"$work/form.html" | sed -n 's/.*id="kc-form-login"[^>]*action="\([^"]*\)".*/\1/p' |
    sed 's/&amp;/\&/g')
if [ -z "$action" ]; then
    action=$(tr '\n' ' ' <"$work/form.html" | sed -n 's/.*<form[^>]*action="\([^"]*\)".*/\1/p' |
        sed 's/&amp;/\&/g')
fi
case "$action" in
    "$keycloak"/*) ;;
    *) echo "Keycloak didn't show its login form (form action: $action)"; exit 1 ;;
esac
printf 'username=dana&password=' >"$work/dana.form"
printf '%s' "$DANA_PASSWORD" | jq -sRr @uri | tr -d '\n' >>"$work/dana.form"
# shellcheck disable=SC2086
to_zitadel=$(curl -sS -o /dev/null -w '%{redirect_url}' -c "$jar" -b "$jar" $opts \
    --data "@$work/dana.form" "$action")
case "$to_zitadel" in
    "$auth"/*) ;;
    *) echo "Keycloak didn't send dana back to Zitadel (it went to: ${to_zitadel%%\?*})"; exit 1 ;;
esac
# shellcheck disable=SC2086
done_url=$(curl -sS -o /dev/null -w '%{redirect_url}' $opts "$to_zitadel")
# Read the test sign-in that came back to DONE_URL through PROVIDER_ID,
# with the sign-in API; the answer in $work/out.
finish_test() {
    # Zitadel adds its own parameters and sorts them all by name.
    query="${1#*\?}"
    case "$1" in
        https://*"/app/sign-in?"*) ;;
        *) echo "Zitadel didn't send the test sign-in back to the Sign-in page (it went to: ${1%%\?*})"; exit 1 ;;
    esac
    case "&$query&" in
        *"&idp_test=$2&"*) ;;
        *) echo "the test sign-in came back for another provider than $2"; exit 1 ;;
    esac
    case "&$query&" in
        *"&error="*)
            echo "the test sign-in failed: $(printf '%s' "$query" | tr '&' '\n' | grep '^error' | tr '\n' ' ')"
            exit 1 ;;
    esac
    jq -n --arg q "$query" '$q | split("&") | map(split("=") | {(.[0]): (.[1:] | join("="))}) | add
        | {intent_id: .id, token: .token}' >"$work/finish.json"
    # The values are as Zitadel put them in the address (URL-encoded).
    python3 -c 'import json, sys, urllib.parse as u
d = json.load(open(sys.argv[1]))
d = {k: u.unquote_plus(v or "") for k, v in d.items()}
json.dump(d, open(sys.argv[1], "w"))' "$work/finish.json"
    if ! jq -e '(.intent_id | length) > 0 and (.token | length) > 0' "$work/finish.json" >/dev/null; then
        echo "Zitadel didn't finish the sign-in (it went to: ${1%%\?*})"; exit 1
    fi
    code=$(api POST "/providers/$2/sign-in-test/result" -d "@$work/finish.json")
    expect 200 "$code" "POST .../sign-in-test/result"
}
finish_test "$done_url" "$oidc_id"
if ! jq -e --arg mail "dana@acme.$DOMAIN" '.ok and .email == $mail' \
    "$work/out" >/dev/null; then
    echo "The test sign-in through Keycloak didn't say who signed in:"; cat "$work/out"; echo
    exit 1
fi
echo "dana signed in through Keycloak, and the test sign-in shows her as dana@acme.$DOMAIN"

# --- the SAML provider (the same Keycloak realm) --------------------------------
jq -n --arg url "$keycloak/realms/acme/protocol/saml/descriptor" \
    '{name: "CI Keycloak SAML", metadata_url: $url, binding: "redirect"}' >"$work/saml.json"
code=$(api POST /providers/saml -d "@$work/saml.json")
expect 201 "$code" "POST /v1/org/identity/providers/saml"
saml_id=$(jq -r .id "$work/out")
sp_entity_id=$(jq -r .details.sp_entity_id "$work/out")
sp_acs_url=$(jq -r .details.sp_acs_url "$work/out")
if ! jq -e --arg idp "$keycloak/realms/acme" '.kind == "saml" and .on_login_page
    and .details.idp_entity_id == $idp and .details.binding == "redirect"' "$work/out" >/dev/null; then
    echo "the SAML provider isn't what was added:"; cat "$work/out"; echo; exit 1
fi
case "$sp_acs_url" in
    "$auth"/idps/*/saml/acs) ;;
    *) echo "the ACS address isn't Zitadel's: $sp_acs_url"; exit 1 ;;
esac
echo "added Keycloak as a SAML provider (Zitadel read its metadata)"

# What an org admin registers at its SAML provider: a client whose id is
# Zitadel's entity id, sending its answers to Zitadel's ACS address. Here
# through Keycloak's admin API, with a mapper so the answer carries email.
# shellcheck disable=SC2086
curl -fsS $opts --data-urlencode grant_type=password --data-urlencode client_id=admin-cli \
    --data-urlencode username=admin --data-urlencode "password=$KEYCLOAK_ADMIN_PASSWORD" \
    "$keycloak/realms/master/protocol/openid-connect/token" |
    jq -r '"Authorization: Bearer " + .access_token' >"$kc_header"
jq -n --arg id "$sp_entity_id" --arg acs "$sp_acs_url" '{
    clientId: $id, name: "SwarmForge CI (SAML)", protocol: "saml", enabled: true,
    redirectUris: [$acs], frontchannelLogout: false,
    attributes: {"saml.client.signature": "false", "saml.server.signature": "true",
        "saml.assertion.signature": "true", "saml_force_name_id_format": "true",
        "saml_name_id_format": "persistent", "saml.force.post.binding": "true",
        "saml_assertion_consumer_url_post": $acs},
    protocolMappers: [{name: "email", protocol: "saml", protocolMapper: "saml-user-property-mapper",
        config: {"user.attribute": "email", "attribute.name": "email",
            "attribute.nameformat": "Basic", "friendly.name": "email"}}]}' >"$work/kc-client.json"
# shellcheck disable=SC2086
curl -fsS -o /dev/null -X POST -H "@$kc_header" -H 'Content-Type: application/json' $opts \
    -d "@$work/kc-client.json" "$keycloak/admin/realms/acme/clients"
# shellcheck disable=SC2086
kc_client=$(curl -fsS -H "@$kc_header" $opts -G --data-urlencode "clientId=$sp_entity_id" \
    "$keycloak/admin/realms/acme/clients" | jq -r '.[0].id // empty')
if [ -z "$kc_client" ]; then echo "Keycloak didn't create the SAML client"; exit 1; fi
echo "registered Zitadel's entity id and ACS address at Keycloak"

code=$(api POST "/providers/$saml_id/test")
expect 200 "$code" "POST .../test (Keycloak SAML)"
if ! jq -e --arg host "$kc_host" '.ok and .sign_in_host == $host' "$work/out" >/dev/null; then
    echo "a SAML sign-in doesn't start at Keycloak:"; cat "$work/out"; echo; exit 1
fi
echo "a SAML sign-in starts at Keycloak"

# The whole sign-in as a browser does: Zitadel sends the request to
# Keycloak (redirect binding), dana fills in Keycloak's form, Keycloak's
# page posts the signed answer to Zitadel's ACS address.
code=$(api POST "/providers/$saml_id/sign-in-test")
expect 200 "$code" "POST .../sign-in-test (SAML)"
auth_url=$(jq -r '.auth_url // empty' "$work/out")
case "$auth_url" in
    "$keycloak"/*) ;;
    *) echo "Zitadel didn't send the SAML sign-in to Keycloak: $(jq -c 'keys' "$work/out")"; exit 1 ;;
esac
jar="$work/saml-cookies"
# shellcheck disable=SC2086
curl -fsS -c "$jar" -b "$jar" $opts "$auth_url" >"$work/saml-form.html"
action=$(tr '\n' ' ' <"$work/saml-form.html" |
    sed -n 's/.*id="kc-form-login"[^>]*action="\([^"]*\)".*/\1/p' | sed 's/&amp;/\&/g')
case "$action" in
    "$keycloak"/*) ;;
    *) echo "Keycloak didn't show its login form for the SAML sign-in (form action: $action)"; exit 1 ;;
esac
# shellcheck disable=SC2086
curl -fsS -c "$jar" -b "$jar" $opts --data "@$work/dana.form" "$action" >"$work/saml-post.html"
flat=$(tr '\n' ' ' <"$work/saml-post.html")
acs=$(printf '%s' "$flat" | sed -n 's/.*<form[^>]*action="\([^"]*\)".*/\1/Ip' | sed 's/&amp;/\&/g')
printf '%s' "$flat" | sed -n 's/.*name="SAMLResponse"[^>]*value="\([^"]*\)".*/\1/Ip' >"$work/saml-response"
printf '%s' "$flat" | sed -n 's/.*name="RelayState"[^>]*value="\([^"]*\)".*/\1/Ip' | sed 's/&amp;/\&/g' \
    >"$work/relay-state"
if [ "$acs" != "$sp_acs_url" ] || [ ! -s "$work/saml-response" ]; then
    echo "Keycloak didn't post an answer to Zitadel's ACS address (form action: ${acs%%\?*})"; exit 1
fi
# shellcheck disable=SC2086
done_url=$(curl -sS -o /dev/null -w '%{redirect_url}' $opts \
    --data-urlencode "SAMLResponse@$work/saml-response" \
    --data-urlencode "RelayState@$work/relay-state" "$acs")
finish_test "$done_url" "$saml_id"
if ! jq -e --arg mail "dana@acme.$DOMAIN" '.ok and (.email | ascii_downcase) == $mail' \
    "$work/out" >/dev/null; then
    echo "The test sign-in over SAML didn't say who signed in:"; cat "$work/out"; echo
    exit 1
fi
echo "dana signed in through Keycloak over SAML, and the test sign-in shows her as dana@acme.$DOMAIN"

# --- sign-in settings ----------------------------------------------------------
# Zitadel's lists catch up with a change a moment later, so ask a few times.
for _ in 1 2 3 4 5 6 7 8 9 10; do
    code=$(api GET "")
    expect 200 "$code" "GET /v1/org/identity"
    if jq -e '.login.own_settings and .login.external_login and .login.password_login
        and ([.providers[] | select(.on_login_page)] | length) == 3' "$work/out" >/dev/null; then
        break
    fi
    sleep 2
done
if ! jq -e '([.providers[] | select(.on_login_page)] | length) == 3' "$work/out" >/dev/null ||
    ! jq -e '.login.own_settings and .login.external_login and .login.password_login' \
        "$work/out" >/dev/null; then
    echo "the org's sign-in settings aren't what was set up:"
    jq '{login, providers: [.providers[] | {name, kind, state, on_login_page}]}' "$work/out"
    exit 1
fi
echo "all three are on the org's own login page; passwords still work"
code=$(api PATCH /login -d '{"password_login": false}')
expect 409 "$code" "turning off passwords before signing in through the provider"
jq -e '.detail | test("lock you out")' "$work/out" >/dev/null
echo "passwords can't be turned off by an admin who'd be locked out"

# --- clean up ------------------------------------------------------------------------
for idp in $ldap_id $oidc_id $saml_id; do
    code=$(api DELETE "/providers/$idp")
    expect 204 "$code" "DELETE /v1/org/identity/providers/$idp"
done
ldap_id=""
oidc_id=""
saml_id=""
# shellcheck disable=SC2086
curl -fsS -X DELETE -H "@$kc_header" $opts "$keycloak/admin/realms/acme/clients/$kc_client"
kc_client=""
code=$(api DELETE /login)
expect 200 "$code" "DELETE /v1/org/identity/login"
jq -e '.own_settings == false' "$work/out" >/dev/null
code=$(api GET "")
jq -e '.providers == []' "$work/out" >/dev/null
echo "removed all three and the Keycloak SAML client; the org is back on the default sign-in settings"
echo "organization sign-in works"
