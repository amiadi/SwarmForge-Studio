#!/bin/sh
# Creates or upgrades Temporal's two Postgres databases (history and
# visibility). Runs in the temporalio/admin-tools image before the
# Temporal server starts, and is safe to run on every start: an existing
# database is kept, and only schema versions not yet applied are added.
#
# This replaces what the deprecated temporalio/auto-setup image did on
# every start. Settings come from the environment:
#   POSTGRES_SEEDS, DB_PORT, POSTGRES_USER, SQL_PASSWORD,
#   POSTGRES_TLS_ENABLED (true|false), DBNAME, VISIBILITY_DBNAME
set -eu

: "${DB_PORT:=5432}"
: "${POSTGRES_TLS_ENABLED:=false}"
: "${DBNAME:=temporal}"
: "${VISIBILITY_DBNAME:=temporal_visibility}"
export SQL_PASSWORD

SCHEMA=/etc/temporal/schema/postgresql/v12

sqltool() {
    temporal-sql-tool --plugin postgres12 --ep "$POSTGRES_SEEDS" -p "$DB_PORT" \
        -u "$POSTGRES_USER" --tls="$POSTGRES_TLS_ENABLED" "$@"
}

setup() {
    db="$1"
    dir="$2"
    # "create" fails when the database exists; that's the normal case on
    # every start after the first.
    if sqltool --db "$db" create 2>/tmp/create.err; then
        echo "Created database $db"
    elif grep -qi "already exists" /tmp/create.err; then
        echo "Database $db exists"
    else
        cat /tmp/create.err >&2
        return 1
    fi
    sqltool --db "$db" setup-schema -v 0.0
    sqltool --db "$db" update-schema -d "$dir"
}

tries=0
until setup "$DBNAME" "$SCHEMA/temporal/versioned"; do
    tries=$((tries + 1))
    if [ "$tries" -ge 30 ]; then
        echo "Couldn't set up the $DBNAME database" >&2
        exit 1
    fi
    echo "Postgres isn't ready yet, trying again in 5s"
    sleep 5
done
setup "$VISIBILITY_DBNAME" "$SCHEMA/visibility/versioned"
echo "Temporal schema is up to date"
