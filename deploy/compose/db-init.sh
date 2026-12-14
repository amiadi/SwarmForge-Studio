#!/bin/sh
# Creates each database named in SWARMFORGE_DATABASES if it doesn't exist
# yet. Connection settings come from the standard PG* variables. Waits for
# Postgres first, so it can start before Postgres is ready. Safe to run
# again: an existing database is left as it is.
set -eu

tries=0
until pg_isready -q; do
  tries=$((tries + 1))
  if [ "$tries" -ge 60 ]; then
    echo "db-init: Postgres at ${PGHOST}:${PGPORT:-5432} did not answer after 2 minutes" >&2
    exit 1
  fi
  sleep 2
done

for db in ${SWARMFORGE_DATABASES}; do
  case "$db" in
    *[!a-z0-9_]*) echo "db-init: refusing unusual database name '$db'" >&2; exit 1 ;;
  esac
  exists=$(psql -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '$db'")
  if [ "$exists" = "1" ]; then
    echo "db-init: database '$db' already exists"
  else
    psql -v ON_ERROR_STOP=1 -d postgres -c "CREATE DATABASE \"$db\""
    echo "db-init: created database '$db'"
  fi
done
