#!/usr/bin/env bash
# create-readonly-role.sh — create (or re-assert) the READ-ONLY Postgres login `alphadeck_ro` on one stack.
#
# The login an agent's ad hoc query runs under (scripts/prod-sql.sh). What makes it read-only is the DATABASE,
# not the caller: the role is a member of Postgres's built-in `pg_read_all_data` and of nothing else, so it can
# SELECT every table and can INSERT, UPDATE, DELETE, TRUNCATE or run DDL on none. Its sessions also default to
# read-only transactions, with a statement timeout. Full model: docs/OPERATIONS.md §Connections.
#
# Why role membership and not per-table GRANTs: `pg_dump` writes per-table GRANTs into every snapshot, and the
# refresh and restore scripts replay a snapshot with ON_ERROR_STOP, so a GRANT to a role the target stack lacks
# would fail the restore. Role membership and ALTER ROLE settings live in the cluster, never in a dump.
#
# The role has NO password: it can sign in only over the container's own local socket (`docker exec … psql`,
# where pg_hba says trust), never over the published port (scram needs a password it does not have).
#
# Agent-legible by contract: non-interactive, idempotent (safe to re-run; run it again after a restore onto a
# NEW volume), exit-code-clean, greppable (--> progress + a terminal OK:/FAIL: line).
#
# Usage:
#   scripts/create-readonly-role.sh [--stack prod|dev] [--dry-run] [--help]
#
# Creating the role on prod is the operator's (or an agent's on the operator's explicit go): it changes who can
# sign in to the database.

set -euo pipefail
export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'

ROLE="alphadeck_ro"
PGUSER="alphadeck"
STACK="prod"
DRY=0

for arg in "$@"; do
  case "$arg" in
    --stack=*) STACK="${arg#--stack=}" ;;
    --stack) echo "FAIL: use --stack=prod or --stack=dev" >&2; exit 2 ;;
    --dry-run) DRY=1 ;;
    --help|-h) sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "FAIL: unknown argument: $arg" >&2; exit 2 ;;
  esac
done

case "$STACK" in
  prod) PG="alphadeck-postgres-1"; DB="alphadeck" ;;
  dev) PG="alphadeck_dev-postgres-1"; DB="alphadeck_dev" ;;
  *) echo "FAIL: --stack must be prod or dev, not $STACK" >&2; exit 2 ;;
esac

read -r -d '' SQL <<SQL || true
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '$ROLE') THEN
    CREATE ROLE $ROLE LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION INHERIT;
  END IF;
END
\$\$;
ALTER ROLE $ROLE LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION INHERIT PASSWORD NULL;
GRANT pg_read_all_data TO $ROLE;
ALTER ROLE $ROLE SET default_transaction_read_only = on;
ALTER ROLE $ROLE SET statement_timeout = '60s';
ALTER ROLE $ROLE SET lock_timeout = '2s';
ALTER ROLE $ROLE SET idle_in_transaction_session_timeout = '60s';
SQL

echo "create-readonly-role PLAN: role $ROLE on stack $STACK (container $PG, database $DB)"
if [ "$DRY" -eq 1 ]; then
  echo "--> would run as $PGUSER in $PG:"
  printf '%s\n' "$SQL" | sed 's/^/    /'
  echo "OK: dry-run, nothing was changed"
  exit 0
fi

echo "--> creating or re-asserting the role"
printf '%s\n' "$SQL" | docker exec -i "$PG" psql -X -q -U "$PGUSER" -d "$DB" -v ON_ERROR_STOP=1 -f -

echo "--> verify: the role reads"
n="$(docker exec "$PG" psql -X -U "$ROLE" -d "$DB" -tAc 'SELECT count(*) FROM security_master' | tr -d '[:space:]')"
echo "    ok: SELECT count(*) FROM security_master -> $n"

echo "--> verify: the role cannot write (each of these must fail)"
for stmt in \
  "CREATE TABLE _ro_probe (x int)" \
  "SET default_transaction_read_only = off; CREATE TABLE _ro_probe (x int)" \
  "SET default_transaction_read_only = off; UPDATE security_master SET ticker = ticker WHERE false"; do
  if docker exec "$PG" psql -X -q -U "$ROLE" -d "$DB" -v ON_ERROR_STOP=1 -c "$stmt" >/dev/null 2>&1; then
    echo "FAIL: the role was able to run: $stmt" >&2
    exit 1
  fi
  echo "    ok: refused: $stmt"
done

echo "OK: $ROLE exists on $STACK and is read-only"
