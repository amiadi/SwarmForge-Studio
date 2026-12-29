#!/usr/bin/env bash
# Builds and deploys SwarmForge on this host's k3s, without Docker and
# without root: the images are built and kept inside k3s
# (scripts/k3s/), and the installer deploys them.
#
#   scripts/k3s_deploy.sh build  [git ref]   build and push the images only
#   scripts/k3s_deploy.sh deploy [git ref]   build, back up the databases, deploy
#   scripts/k3s_deploy.sh status             what runs, and from where
#
# With no ref it takes the working tree as it is. With a ref, only the
# images come from it; the installer and chart are the working tree's.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
WORKDIR=${SWARMFORGE_WORKDIR:-$HOME/.swarmforge}
ANSWERS=${SWARMFORGE_K3S_ANSWERS:-$WORKDIR/k3s-answers.json}
export KUBECONFIG=${KUBECONFIG:-$HOME/.kube/config}
# The installer looks for Docker on the host. Point its client nowhere, so
# nothing started from here can reach, let alone change, the host's Docker.
export DOCKER_HOST=unix:///nonexistent/docker.sock
unset DOCKER_CONTEXT

BUILD_NS=swarmforge-build
PUSH=registry:5000        # the registry as the builder sees it
PULL=localhost:5001       # the same registry as the node's containerd sees it
NAMESPACE=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["kubernetes"]["namespace"])' "$ANSWERS")
kb() { kubectl -n "$BUILD_NS" "$@"; }
say() { printf '\n== %s\n' "$*"; }

check_k3s() {
    local versions
    versions=$(kubectl get nodes -o jsonpath='{.items[*].status.nodeInfo.kubeletVersion}')
    [[ $versions == *k3s* ]] ||
        { echo "The current cluster isn't k3s; nothing was done." >&2; exit 1; }
}

TMP=""
SCALED=""
cleanup() {
    [ -z "$SCALED" ] || kb scale deploy/builder --replicas=0 >/dev/null || true
    [ -z "$TMP" ] || rm -rf "$TMP"
}
trap cleanup EXIT

build() {
    local ref=${1:-} src=$ROOT pod role
    TMP=$(mktemp -d)
    if [ -n "$ref" ]; then
        src=$TMP/src
        mkdir "$src"
        git -C "$ROOT" archive "$ref" | tar -xf - -C "$src"
    fi
    TAG=$(cd "$src" && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$src" python3 -c \
        'from pathlib import Path; from installer.targets.base import source_hash; print(source_hash(Path(".")))')
    say "Images $TAG from ${ref:-the working tree}"
    kubectl apply -f "$ROOT/scripts/k3s/registry.yaml" -f "$ROOT/scripts/k3s/builder.yaml" >/dev/null
    kb rollout status deploy/registry --timeout=180s
    if have api && have worker; then
        echo "Already built."
        return
    fi
    SCALED=1
    kb scale deploy/builder --replicas=1 >/dev/null
    kb rollout status deploy/builder --timeout=300s
    pod=$(kb get pod -l app=builder --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}')
    kb exec "$pod" -- sh -c 'rm -rf /tmp/src && mkdir /tmp/src'
    # Only what the images are made of leaves the checkout.
    tar -C "$src" --exclude=node_modules --exclude=dist --exclude=__pycache__ --exclude=deploy/helm -cf - \
        .dockerignore Dockerfile pyproject.toml alembic.ini app migrations deploy web |
        kb exec -i "$pod" -- tar -xf - -C /tmp/src
    for role in api worker; do
        say "Building $role"
        kb exec "$pod" -- buildctl build --progress=plain --frontend dockerfile.v0 \
            --local context=/tmp/src --local dockerfile=/tmp/src --opt target=$role \
            --output "type=image,name=$PUSH/swarmforge/$role:$TAG,push=true,registry.insecure=true" \
            >"$TMP/$role.log" 2>&1 || { tail -40 "$TMP/$role.log" >&2; exit 1; }
        have $role || { echo "The $role image isn't in the registry." >&2; exit 1; }
        echo "$PULL/swarmforge/$role:$TAG"
    done
}

have() {
    curl -fsS -o /dev/null -m 10 \
        -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
        "http://$PULL/v2/swarmforge/$1/manifests/$TAG" 2>/dev/null
}

backup() {
    local file
    mkdir -p "$WORKDIR/backups"
    file=$WORKDIR/backups/pre-$TAG-$(date +%Y%m%d-%H%M%S).sql.gz
    say "Backing up the databases"
    # shellcheck disable=SC2016  # expanded inside the pod
    (umask 077; kubectl -n "$NAMESPACE" exec postgres-0 -- \
        sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" pg_dumpall -U "${POSTGRES_USER:-postgres}"' | gzip >"$file")
    zcat "$file" | grep -c '^-- PostgreSQL database cluster dump complete' >/dev/null ||
        { echo "The backup is incomplete; nothing was deployed." >&2; exit 1; }
    echo "$file"
}

deploy() {
    build "${1:-}"
    backup
    say "Deploying"
    cp -p "$ANSWERS" "$TMP/answers.json"
    python3 - "$TMP/answers.json" "$PULL/swarmforge" "$TAG" <<'PY'
import json, sys
path, prefix, tag = sys.argv[1:]
answers = json.load(open(path))
answers["target"] = "k3s"
answers["images"] = {"source": "registry", **{r: f"{prefix}/{r}:{tag}" for r in ("api", "worker")}}
json.dump(answers, open(path, "w"), indent=2)
PY
    "$ROOT/install.sh" --workdir "$WORKDIR" --answers "$TMP/answers.json" --non-interactive
    cp -p "$TMP/answers.json" "$ANSWERS"
    status
}

status() {
    say "Running now"
    kubectl -n "$NAMESPACE" get deploy api worker \
        -o custom-columns=NAME:.metadata.name,READY:.status.readyReplicas,IMAGE:.spec.template.spec.containers[0].image
    kb get deploy
}

check_k3s
case ${1:-} in
    build) build "${2:-}" ;;
    deploy) deploy "${2:-}" ;;
    status) status ;;
    *) sed -n '2,13p' "$0"; exit 2 ;;
esac
