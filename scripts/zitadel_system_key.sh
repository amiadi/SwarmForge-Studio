#!/usr/bin/env bash
# Generates (once; idempotent) the RSA keypair for a Zitadel System API
# user, used by app/api/zitadel_system.py to add a domain live — see
# that file's docstring for the full design and why this beats storing
# a human admin's password or a hash of it.
#
# Usage:
#   ./scripts/zitadel_system_key.sh
#
# The private key lives only in the "swarmforge-system-key" Docker
# volume (never on the host filesystem, never in this repo) — generated
# directly inside it, owned by the exact uid:gid the api container runs
# as (see Dockerfile), so it can be mounted read-only with no wider
# permissions than that one container needs; nothing else can read it.
# Only the public half (which can verify a signature, not produce one)
# is ever written to disk here, to build the docker-compose env var
# below.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

VOLUME=swarmforge-system-key
CONTAINER_UID=10001
CONTAINER_GID=999
PRIV_IN_VOLUME=/key/zitadel-system-user.pem
PUB_IN_VOLUME=/key/zitadel-system-user.pub
USER_ID="${SWARMFORGE_ZITADEL_SYSTEM_USER_ID:-swarmforge-system-admin}"

docker volume inspect "$VOLUME" >/dev/null 2>&1 || docker volume create "$VOLUME" >/dev/null

if ! docker run --rm -v "$VOLUME:/key" alpine test -f "$PRIV_IN_VOLUME" 2>/dev/null; then
  echo "==> Generating a new system-API keypair in the $VOLUME volume"
  # A fresh named volume starts root-owned; hand it to the container's
  # own uid:gid once, up front, so every key file written into it from
  # here on is owned by exactly that — the same one-time step a
  # Dockerfile's own `USER` line would otherwise do for files baked
  # into the image.
  docker run --rm -v "$VOLUME:/key" alpine chown "$CONTAINER_UID:$CONTAINER_GID" /key
  docker run --rm -v "$VOLUME:/key" --user "$CONTAINER_UID:$CONTAINER_GID" alpine/openssl \
    genrsa -traditional -out "$PRIV_IN_VOLUME" 2048 >/dev/null 2>&1
  docker run --rm -v "$VOLUME:/key" --user "$CONTAINER_UID:$CONTAINER_GID" alpine/openssl \
    rsa -in "$PRIV_IN_VOLUME" -outform PEM -pubout -out "$PUB_IN_VOLUME" >/dev/null 2>&1
  docker run --rm -v "$VOLUME:/key" alpine chmod 400 "$PRIV_IN_VOLUME"
else
  echo "==> Reusing the existing keypair in the $VOLUME volume"
fi

pubkey_b64="$(docker run --rm -v "$VOLUME:/key:ro" alpine base64 -w0 "$PUB_IN_VOLUME")"
sysapi_json=$(python3 - "$USER_ID" "$pubkey_b64" <<'PYEOF'
import json
import sys

user_id, pubkey_b64 = sys.argv[1], sys.argv[2]
print(json.dumps({user_id: {"KeyData": pubkey_b64, "Memberships": [{"MemberType": "System", "Roles": ["SYSTEM_OWNER"]}]}}))
PYEOF
)

cat <<EOF

Export these before "docker compose up" (scripts/dev_stack_up.sh does
this for you automatically once this key exists):

  export SWARMFORGE_ZITADEL_SYSTEM_USER_ID="$USER_ID"
  export SWARMFORGE_ZITADEL_SYSTEMAPIUSERS_JSON='$sysapi_json'

This grants that one system user Zitadel's own "SYSTEM_OWNER" System
API role — the only role Zitadel offers that can add a domain this way;
there's no narrower built-in one for just that. It cannot touch Docker,
any other service, or any human account, and nothing else in this
deployment uses it. See app/api/zitadel_system.py's docstring for the
full reasoning.
EOF
