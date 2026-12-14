#!/usr/bin/env bash
# Brings up docker-compose.yml (the local dev stack) reachable from every
# address given, all at once, API calls included — not just Zitadel's own
# console. Usage:
#
#   ./scripts/dev_stack_up.sh                        # localhost only
#   ./scripts/dev_stack_up.sh 192.168.1.50            # + this LAN IP
#   ./scripts/dev_stack_up.sh 192.168.1.50 my.domain  # + both
#
# Equivalently, set SWARMFORGE_EXTRA_DOMAINS (comma-separated) instead of
# passing arguments.
#
# Why this needs a script and not just `docker compose up -d`: Zitadel
# resolves itself by the exact Host header a request used, and only
# recognizes hosts it has been told about — but each one only gets
# registered by *restarting* zitadel with that host set as
# ZITADEL_EXTERNALDOMAIN (see docker-compose.yml's comments). Restarting
# again with a different host doesn't un-register the previous one — it
# adds to the list. This script does that restart once per address given,
# automatically, then starts everything else pointed at all of them, so
# nobody has to do the restart dance by hand (as earlier versions of this
# stack required).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

domains=("localhost")
add_domain() {
	local d="$1"
	for existing in "${domains[@]}"; do
		[ "$existing" = "$d" ] && return
	done
	domains+=("$d")
}

if [ -n "${SWARMFORGE_EXTRA_DOMAINS:-}" ]; then
	IFS=',' read -ra extra <<<"$SWARMFORGE_EXTRA_DOMAINS"
	for d in "${extra[@]}"; do
		d="$(echo "$d" | xargs)"
		[ -n "$d" ] && add_domain "$d"
	done
fi
for d in "$@"; do
	add_domain "$d"
done

zitadel_healthy() {
	local status
	status="$(docker compose ps -q zitadel | xargs -r docker inspect -f '{{.State.Health.Status}}' 2>/dev/null || true)"
	[ "$status" = "healthy" ]
}

for d in "${domains[@]}"; do
	echo "==> Registering Zitadel domain: $d"
	SWARMFORGE_EXTERNAL_HOST="$d" docker compose up -d zitadel
	echo -n "    waiting for zitadel to come up healthy on $d"
	tries=0
	until zitadel_healthy; do
		tries=$((tries + 1))
		if [ "$tries" -gt 90 ]; then
			echo
			echo "zitadel never became healthy for domain $d — check 'docker compose logs zitadel'" >&2
			exit 1
		fi
		echo -n "."
		sleep 2
	done
	echo " done"
done

# The API needs to accept a token's `iss` claim from every registered
# domain, not just the last one Zitadel was restarted with.
primary="${domains[0]}"
extra_issuers=""
for d in "${domains[@]:1}"; do
	extra_issuers="${extra_issuers:+$extra_issuers,}http://$d:8081"
done

echo "==> Starting the rest of the stack (ExternalDomain stays $primary; API trusts: ${domains[*]})"
export SWARMFORGE_EXTERNAL_HOST="$primary"
export SWARMFORGE_ZITADEL_EXTRA_ISSUERS="$extra_issuers"
docker compose up -d --build

cat <<EOF

Reachable now, all at once:
EOF
for d in "${domains[@]}"; do
	cat <<EOF
  $d
    Zitadel console:  http://$d:8081
    API:              http://$d:8000
    Temporal UI:      http://$d:8080
EOF
done
