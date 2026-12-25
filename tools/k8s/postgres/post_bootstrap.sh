#!/bin/bash
set -euo pipefail
: "${LKM_DB_PASSWORD:?LKM_DB_PASSWORD required}"
export PGHOST=/var/run/postgresql PGUSER=postgres PGDATABASE=postgres

# psql variables are expanded in stdin scripts, not in a -c SQL argument.
# \gexec handles idempotent role creation without swallowing database failures.
psql -X --set=ON_ERROR_STOP=1 --set=pwd="$LKM_DB_PASSWORD" <<'SQL'
SELECT 'CREATE ROLE lkm LOGIN SUPERUSER'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lkm')
\gexec
ALTER ROLE lkm PASSWORD :'pwd';
SELECT format('CREATE DATABASE %I OWNER lkm', name)
FROM (VALUES ('lkm'), ('lkm_auth')) AS databases(name)
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = name)
\gexec
SQL

if [ -n "${LKM_BOT_DB_PASSWORD:-}" ]; then
    POSTGRES_USER=postgres bash /etc/patroni/04-bot-db.sh
fi

psql -X --set=ON_ERROR_STOP=1 --dbname=lkm \
    -c 'CREATE EXTENSION IF NOT EXISTS timescaledb'
# Do not wait for S3 or stanza creation during database bootstrap. The backup
# sidecar retries stanza-create after minio-init has created the repository bucket.
