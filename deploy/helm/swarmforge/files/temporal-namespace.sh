#!/bin/sh
# Registers Temporal's "default" namespace (the one SwarmForge uses) once
# the Temporal server answers. Runs in the temporalio/admin-tools image;
# safe to run on every start, since an existing namespace is left as it is.
# Settings: TEMPORAL_ADDRESS, NAMESPACE (default), NAMESPACE_RETENTION (24h).
set -eu

: "${NAMESPACE:=default}"
: "${NAMESPACE_RETENTION:=24h}"

tries=0
until temporal operator cluster health --address "$TEMPORAL_ADDRESS" >/dev/null 2>&1; do
    tries=$((tries + 1))
    if [ "$tries" -ge 90 ]; then
        echo "The Temporal server at $TEMPORAL_ADDRESS isn't answering" >&2
        exit 1
    fi
    sleep 2
done

if temporal operator namespace describe --namespace "$NAMESPACE" --address "$TEMPORAL_ADDRESS" >/dev/null 2>&1; then
    echo "Namespace $NAMESPACE exists"
    exit 0
fi
temporal operator namespace create --namespace "$NAMESPACE" --retention "$NAMESPACE_RETENTION" \
    --description "SwarmForge workflows" --address "$TEMPORAL_ADDRESS"
echo "Registered namespace $NAMESPACE"
