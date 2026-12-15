#!/usr/bin/env bash
# Sets up the dev stack's Zitadel to send email through Gmail (or any
# SMTP server), so member invitations from /v1/members arrive by email
# instead of coming back as a link. See docs/deployment/email.md.
#
#   ./scripts/smtp_setup.sh --gmail you@gmail.com --set-password
#       asks for the Gmail app password (typing is hidden) and keeps it in
#       .swarmforge-dev/smtp/password (mode 0600, git-ignored). Run this
#       part yourself, in a terminal: nobody else needs to see it.
#
#   ./scripts/smtp_setup.sh --gmail you@gmail.com [--test-to someone@example.com]
#       configures and activates the mail server in Zitadel (sending a
#       test email first if asked), then marks the dev stack to email
#       invitations. Re-run ./scripts/dev_stack_up.sh afterwards.
#
#   ./scripts/smtp_setup.sh --disable
#       turns the mail server off; invitations come back as links again.
#
# Other servers: --host smtp.example.com:587 --user LOGIN --sender ADDRESS.
# Options: --sender-name NAME, --reply-to ADDRESS, --zitadel-host HOST
# (the address Zitadel was registered with; default localhost).
#
# The admin credential is an instance admin's token: ZITADEL_SEED_PAT if
# set, otherwise this runs ./scripts/get_admin_token.sh (a device login
# you approve in the browser). The token and the password reach the
# setup step on its standard input, never on a command line or in a log.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

dir=".swarmforge-dev/smtp"
password_file="$dir/password"
marker="$dir/enabled"
zitadel_host="localhost"
set_password=false
disable=false
args=()

while [ $# -gt 0 ]; do
	case "$1" in
	--set-password) set_password=true ;;
	--disable) disable=true ;;
	--zitadel-host)
		zitadel_host="$2"
		shift
		;;
	--gmail | --host | --user | --sender | --sender-name | --reply-to | --test-to)
		args+=("$1" "$2")
		shift
		;;
	-h | --help)
		sed -n '2,27p' "$0"
		exit 0
		;;
	*)
		echo "unknown option: $1 (see --help)" >&2
		exit 2
		;;
	esac
	shift
done

mkdir -p "$dir"
chmod 700 "$dir"

if $set_password; then
	if [ ! -t 0 ]; then
		echo "--set-password needs a terminal: run it yourself so the password is typed, not passed." >&2
		exit 1
	fi
	read -rsp "Mail password (for Gmail: the 16-letter app password; typing is hidden): " pw
	echo
	if [ -z "$pw" ]; then
		echo "Nothing typed; the password file is unchanged." >&2
		exit 1
	fi
	(umask 077 && printf '%s\n' "$pw" >"$password_file.tmp")
	mv "$password_file.tmp" "$password_file"
	unset pw
	echo "Saved in $password_file (only you can read it)."
	[ ${#args[@]} -eq 0 ] && exit 0
fi

if ! $disable; then
	if [ ${#args[@]} -eq 0 ]; then
		echo "give --gmail ADDRESS (or --host/--user/--sender); see --help" >&2
		exit 2
	fi
	if [ ! -s "$password_file" ]; then
		echo "No password yet. In a terminal, run:" >&2
		echo "  ./scripts/smtp_setup.sh --set-password" >&2
		exit 1
	fi
fi

token_file="$(mktemp)"
trap 'shred -u "$token_file" 2>/dev/null || rm -f "$token_file"' EXIT
chmod 600 "$token_file"
if [ -n "${ZITADEL_SEED_PAT:-}" ]; then
	printf '%s\n' "$ZITADEL_SEED_PAT" >"$token_file"
else
	echo "==> Getting an admin token (approve the sign-in in your browser)" >&2
	# Shows the script's output except its last line, which is the token.
	held=""
	have=false
	while IFS= read -r line; do
		if $have; then
			case "$held" in "Paste this"*) ;; *) printf '%s\n' "$held" >&2 ;; esac
		fi
		held="$line"
		have=true
	done < <(./scripts/get_admin_token.sh "$zitadel_host")
	printf '%s\n' "$held" >"$token_file"
	unset held
fi

run_setup() {
	docker compose run --rm --no-deps -T \
		-e ZITADEL_SEED_ISSUER=http://zitadel:8080 \
		-e "ZITADEL_SEED_HOST=$zitadel_host:8081" \
		--entrypoint sh api -c \
		'IFS= read -r ZITADEL_SEED_PAT; IFS= read -r SWARMFORGE_SMTP_PASSWORD || true;
		 export ZITADEL_SEED_PAT SWARMFORGE_SMTP_PASSWORD;
		 exec python -m deploy.ensure_smtp "$@"' smtp "$@"
}

if $disable; then
	cat "$token_file" | run_setup --disable
	rm -f "$marker"
	echo "==> Invitations come back as links again after ./scripts/dev_stack_up.sh."
	exit 0
fi

cat "$token_file" "$password_file" | run_setup "${args[@]}"
touch "$marker"
cat <<EOF

==> Zitadel now sends email. Re-run ./scripts/dev_stack_up.sh (with the same
    addresses as before) so the API emails member invitations instead of
    returning a link.
EOF
