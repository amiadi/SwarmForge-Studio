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
# If ./scripts/zitadel_system_key.sh has been run (see its header — a
# one-time setup step, not needed just to reach this stack from more
# than one address), this also brings up the admin "add a domain"
# action at /admin/deployment with no restart at all — see that
# script's own output for the two env vars to export first.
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

# The key itself lives only in the swarmforge-system-key Docker volume
# (see scripts/zitadel_system_key.sh), not on the host filesystem — this
# just checks whether that volume exists yet.
if docker volume inspect swarmforge-system-key >/dev/null 2>&1; then
	if [ -n "${SWARMFORGE_ZITADEL_SYSTEMAPIUSERS_JSON:-}" ]; then
		echo "==> Found a system-API key — enabling live domain-adding at /admin/deployment"
		export SWARMFORGE_ZITADEL_SYSTEM_USER_ID="${SWARMFORGE_ZITADEL_SYSTEM_USER_ID:-swarmforge-system-admin}"
	else
		echo "==> Found the swarmforge-system-key volume but SWARMFORGE_ZITADEL_SYSTEMAPIUSERS_JSON isn't set" >&2
		echo "    — re-run ./scripts/zitadel_system_key.sh and export what it prints, or" >&2
		echo "    live domain-adding stays off this run (everything else still works)." >&2
	fi
fi

# Where deploy/ensure_members_account.py writes the member-management
# token (mounted read-only into the api container). Created empty here
# so Docker mounts a directory, not a missing file.
mkdir -p .swarmforge-dev/zitadel-members
chmod 755 .swarmforge-dev/zitadel-members
mkdir -p .swarmforge-dev/admin-api
chmod 755 .swarmforge-dev/admin-api

# A secrets key ring for the API and worker (saved model credentials,
# connector tokens, and the encryption of everything handed to Temporal).
# Generated once and kept in .swarmforge-dev/ (git-ignored), so stored
# values stay readable across restarts. An already-exported
# SWARMFORGE_SECRETS_KEYS or SWARMFORGE_SECRETS_KEY wins.
if [ -z "${SWARMFORGE_SECRETS_KEYS:-}" ] && [ -z "${SWARMFORGE_SECRETS_KEY:-}" ]; then
	keys_file=".swarmforge-dev/secrets_keys"
	if [ ! -s "$keys_file" ]; then
		echo "==> Generating a dev secrets key in $keys_file (back it up: stored keys need it)"
		mkdir -p .swarmforge-dev
		chmod 700 .swarmforge-dev
		if command -v python3 >/dev/null 2>&1; then
			(umask 077 && python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())' >"$keys_file")
		else
			(umask 077 && openssl rand -base64 32 | tr '+/' '-_' >"$keys_file")
		fi
	fi
	SWARMFORGE_SECRETS_KEYS="$(grep -v '^#' "$keys_file" | tr '\n' ',' | sed 's/,*$//')"
	export SWARMFORGE_SECRETS_KEYS
fi

# Member invitations: emailed once ./scripts/smtp_setup.sh has set up a
# mail server in Zitadel (it leaves .swarmforge-dev/smtp/enabled),
# otherwise handed back as a link. An exported SWARMFORGE_MEMBER_INVITES
# wins.
if [ -z "${SWARMFORGE_MEMBER_INVITES:-}" ]; then
	if [ -e .swarmforge-dev/smtp/enabled ]; then
		SWARMFORGE_MEMBER_INVITES="email"
	else
		SWARMFORGE_MEMBER_INVITES="link"
	fi
fi
export SWARMFORGE_MEMBER_INVITES
echo "==> Member invitations: $SWARMFORGE_MEMBER_INVITES"

# Where links in invitations point. Zitadel's ExternalDomain stays
# localhost, so without this an invitation opens http://localhost:8081,
# which works only on this machine. SWARMFORGE_PUBLIC_HOST picks the
# address; otherwise the first one given after localhost.
public_host="${SWARMFORGE_PUBLIC_HOST:-}"
if [ -z "$public_host" ] && [ "${#domains[@]}" -gt 1 ]; then
	public_host="${domains[1]}"
fi
if [ -n "$public_host" ]; then
	export SWARMFORGE_ZITADEL_PUBLIC_URL="http://$public_host:8081"
	echo "==> Invitation links open on $SWARMFORGE_ZITADEL_PUBLIC_URL"
fi

echo "==> Starting the rest of the stack (ExternalDomain stays $primary; API trusts: ${domains[*]})"
export SWARMFORGE_EXTERNAL_HOST="$primary"
export SWARMFORGE_ZITADEL_EXTRA_ISSUERS="$extra_issuers"
docker compose up -d --build

echo "==> Applying database migrations"
tries=0
until docker compose run --rm --no-deps api alembic upgrade head; do
	tries=$((tries + 1))
	if [ "$tries" -gt 10 ]; then
		echo "migrations failed — check 'docker compose logs postgres'" >&2
		exit 1
	fi
	echo "    retrying in 3s"
	sleep 3
done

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

if [ ! -s .swarmforge-dev/zitadel-members/members.pat ]; then
	cat <<EOF

Org member management (/v1/members) needs a Zitadel service account
token once. With an instance admin's token (./scripts/get_admin_token.sh):
  ZITADEL_SEED_PAT=<token> python -m deploy.ensure_members_account \\
      --out .swarmforge-dev/zitadel-members/members.pat --world-readable
EOF
fi

if [ ! -s .swarmforge-dev/admin-api/zitadel-admin.pat ]; then
	cat <<EOF

The system admin API's Zitadel settings (/v1/admin/identity, /v1/admin/mail)
need their own service account token once, made the same way:
  ZITADEL_SEED_PAT=<token> python -m deploy.ensure_members_account --account admin \\
      --out .swarmforge-dev/admin-api/zitadel-admin.pat --world-readable
EOF
fi
