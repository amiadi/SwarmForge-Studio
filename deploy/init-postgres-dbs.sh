#!/bin/sh
# Runs once, on first startup of the shared `postgres` container in
# docker-compose.yml (mounted into /docker-entrypoint-initdb.d/, which
# Postgres's own image only executes when the data directory is empty).
# Creates one database per service so they stay logically separate even
# though they share a single Postgres instance — fewer containers to run
# and keep healthy than one Postgres per service, which is the whole
# point: this app, Temporal, and Zitadel each only need a database, not
# dedicated tuning, so splitting databases (not containers) is enough
# isolation for local/single-node use.
set -e

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" <<-EOSQL
    CREATE DATABASE temporal;
    CREATE DATABASE zitadel;
EOSQL
