#!/bin/bash
# Provision the bot as an isolated, non-superuser database owner.
set -euo pipefail
if [ -z "${LKM_BOT_DB_PASSWORD:-}" ]; then
    exit 0
fi
psql -X --set=ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d postgres \
    --set=bot_password="$LKM_BOT_DB_PASSWORD" <<'SQL'
SELECT 'CREATE ROLE lkm_bot LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='lkm_bot')
\gexec
ALTER ROLE lkm_bot PASSWORD :'bot_password';
SELECT 'CREATE DATABASE lkm_bot OWNER lkm_bot'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname='lkm_bot')
\gexec
SQL
