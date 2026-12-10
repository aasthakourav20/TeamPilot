#!/bin/bash
# Creates the read-only role the agent's SQL tool connects with.
# Runs once, after 01_schema.sql, inside the postgres container.
set -euo pipefail

: "${READONLY_USER:=hr_readonly}"
: "${READONLY_PASSWORD:=readonly_pw}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    CREATE ROLE ${READONLY_USER} LOGIN PASSWORD '${READONLY_PASSWORD}';

    -- Belt and braces: every session of this role is read-only and short-lived.
    ALTER ROLE ${READONLY_USER} SET default_transaction_read_only = on;
    ALTER ROLE ${READONLY_USER} SET statement_timeout = '5s';
    ALTER ROLE ${READONLY_USER} SET idle_in_transaction_session_timeout = '30s';
    ALTER ROLE ${READONLY_USER} CONNECTION LIMIT 20;

    REVOKE ALL ON SCHEMA public FROM PUBLIC;
    GRANT USAGE ON SCHEMA public TO ${READONLY_USER};

    -- HR data only. Documents and pending actions are reached through other tools.
    GRANT SELECT ON
        departments, employees, leave_types, leave_balances,
        leave_requests, attendance, holidays, leave_balance_summary
    TO ${READONLY_USER};
EOSQL

echo "Read-only role '${READONLY_USER}' created."
