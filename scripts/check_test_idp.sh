#!/bin/sh
# Checks the test identity providers (answers "test_idp",
# docs/deployment/test-idp.md) on a compose install:
#
# - Samba AD answers LDAP on the stack's private network: a test user
#   binds with the right password and not with a wrong one, and the user's
#   group shows in memberOf;
# - neither Samba nor Keycloak publishes a port on the host;
# - Keycloak's test realm is served through the proxy at its public name,
#   and, on the private network, at the same name (the proxy's alias) with
#   the certificate signed by the CA Zitadel is given.
#
#   SAMBA_PASSWORD=<alice's password> SAMBA_DOMAIN=ad.swarmforge.internal \
#     scripts/check_test_idp.sh KEYCLOAK_URL CA_DIR [curl options...]
#
# KEYCLOAK_URL is https://keycloak.<domain>[:port]; CA_DIR the work
# directory's test-idp/ca. Meant for CI and test installs: used by
# .github/workflows/deploy.yml.
set -eu
# The curl options are split into words on purpose; never glob them ("*").
set -f

keycloak="$1"
ca_dir="$2"
shift 2
: "${SAMBA_PASSWORD:?set SAMBA_PASSWORD to the password of the test user alice}"
: "${SAMBA_DOMAIN:?set SAMBA_DOMAIN to the test domain, e.g. ad.swarmforge.internal}"
opts="$*"
network=swarmforge_internal
samba_image=swarmforge/test-samba:local
upn="alice@$SAMBA_DOMAIN"
base_dn="DC=$(echo "$SAMBA_DOMAIN" | sed 's/\./,DC=/g')"

fail() {
	echo "check_test_idp: $*" >&2
	exit 1
}

healthy() {
	docker inspect -f '{{.State.Health.Status}}' "swarmforge-$1-1" 2>/dev/null
}

for service in samba keycloak; do
	i=0
	until [ "$(healthy "$service")" = healthy ]; do
		i=$((i + 1))
		[ "$i" -le 60 ] || fail "$service isn't healthy: $(healthy "$service")"
		sleep 5
	done
	ports=$(docker port "swarmforge-$service-1")
	[ -z "$ports" ] || fail "$service publishes host ports: $ports"
	echo "ok: $service is healthy and publishes no host port"
done

# Passwords go in on stdin, never on a command line.
whoami=$(printf '%s' "$SAMBA_PASSWORD" | docker run --rm -i --network "$network" \
	--entrypoint ldapwhoami "$samba_image" -x -H ldap://samba -D "$upn" -y /dev/stdin)
printf '%s\n' "$whoami" | grep -q '\\alice$' || fail "alice's LDAP bind gave: $whoami"
printf 'ok: alice binds over LDAP on the private network (%s)\n' "$whoami"

if printf 'wrong-password' | docker run --rm -i --network "$network" \
	--entrypoint ldapwhoami "$samba_image" -x -H ldap://samba -D "$upn" -y /dev/stdin \
	>/dev/null 2>&1; then
	fail "a wrong password was accepted"
fi
echo "ok: a wrong password is refused"

entry=$(printf '%s' "$SAMBA_PASSWORD" | docker run --rm -i --network "$network" \
	--entrypoint ldapsearch "$samba_image" -x -H ldap://samba -D "$upn" -y /dev/stdin \
	-LLL -b "$base_dn" "(sAMAccountName=alice)" mail memberOf)
printf '%s\n' "$entry" | grep -qi "^memberOf: CN=swarmforge-admins," || fail "alice's groups: $entry"
printf '%s\n' "$entry" | grep -qi "^mail: alice@" || fail "alice's mail: $entry"
echo "ok: alice's mail and group (swarmforge-admins) are in the directory"

issuer="$keycloak/realms/acme"
# shellcheck disable=SC2086 # $opts holds several curl options
got=$(curl -fsS $opts "$issuer/.well-known/openid-configuration" | jq -r .issuer)
[ "$got" = "$issuer" ] || fail "the realm's issuer through the proxy is '$got', not $issuer"
echo "ok: Keycloak's test realm is served through the proxy ($issuer)"

[ -s "$ca_dir/ca.crt" ] || fail "no CA for Zitadel in $ca_dir"
# Zitadel reaches it on its own small network (idp-test), the one private
# network Zitadel may call; on the stack's internal network the name
# isn't there at all.
got=$(docker run --rm --network swarmforge_idp-test -v "$ca_dir:/ca:ro" curlimages/curl:8.17.0 \
	-fsS --cacert /ca/ca.crt "$issuer/.well-known/openid-configuration" | jq -r .issuer)
[ "$got" = "$issuer" ] || fail "on the idp-test network the issuer is '$got', not $issuer"
echo "ok: on the idp-test network the same name reaches Keycloak with the CA Zitadel trusts"
echo "check_test_idp: all checks passed"
