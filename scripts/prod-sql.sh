#!/usr/bin/env bash
# prod-sql.sh — run ONE read-only SQL query on a stack's database as the read-only login `alphadeck_ro`.
#
# The one sanctioned way to read a real database outside pytest (CLAUDE.md, safety rules). It signs in as
# `alphadeck_ro` (scripts/create-readonly-role.sh), a role the database itself stops from writing, over the
# Postgres container's local socket. It never uses DATABASE_URL, the app's login or the published port.
# Full model: docs/OPERATIONS.md §Connections.
#
# Usage:
#   scripts/prod-sql.sh [--stack=prod|dev] [--csv] "SELECT …"
#   scripts/prod-sql.sh [--stack=prod|dev] [--csv] -f query.sql
#   echo "SELECT …" | scripts/prod-sql.sh [--stack=prod|dev] [--csv] -
#
# Refusals (exit 3, nothing run):
#   - prod from 22:15 New York time on a weekday until 00:05 the next morning: the nightly pass owns the
#     database then (it starts at 22:30 and is bounded at 5400 s). The clock is read from Postgres, because Git
#     for Windows ships no zoneinfo and `TZ=America/New_York date` silently prints UTC there (scripts/deploy.sh).
#     A clock that cannot be read refuses too.
#   - a query that names a sign-in or secret table or column (below): accounts, tokens, sessions, OAuth rows and
#     webhook addresses stay unread.
#     This is a courtesy filter, not a security boundary; the boundary is that the role cannot write.
#
# Results can hold a user's private workspace (thesis names, baskets, decisions): never paste them into a PR,
# a commit or a tracked doc. Keep a query cheap: the role's statement timeout is 60 s.

set -euo pipefail
export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'

ROLE="alphadeck_ro"
STACK="prod"
CSV=0
SQL=""
SECRET_TABLES='app_user|api_token|user_session|oauth_client|oauth_consent|oauth_grant|oauth_code|oauth_access_token|oauth_refresh_token|user_meta|password_hash|token_hash|slack_webhook_url|notify_webhook'

while [ "$#" -gt 0 ]; do
  case "$1" in
    --stack=*) STACK="${1#--stack=}" ;;
    --csv) CSV=1 ;;
    --help|-h) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -f) shift; [ "$#" -gt 0 ] || { echo "FAIL: -f needs a file" >&2; exit 2; }; SQL="$(cat "$1")" ;;
    -) SQL="$(cat)" ;;
    --*) echo "FAIL: unknown argument: $1" >&2; exit 2 ;;
    *) SQL="$1" ;;
  esac
  shift
done

case "$STACK" in
  prod) PG="alphadeck-postgres-1"; DB="alphadeck" ;;
  dev) PG="alphadeck_dev-postgres-1"; DB="alphadeck_dev" ;;
  *) echo "FAIL: --stack must be prod or dev, not $STACK" >&2; exit 2 ;;
esac

if [ -z "${SQL//[[:space:]]/}" ]; then
  echo "FAIL: no query given (see --help)" >&2
  exit 2
fi

if printf '%s' "$SQL" | grep -Eiqw "$SECRET_TABLES"; then
  echo "REFUSED: the query names a sign-in or secret table or column ($SECRET_TABLES); those stay unread" >&2
  exit 3
fi

if [ "$STACK" = "prod" ]; then
  # "D HHMM": ISO weekday (1 = Monday) and the wall clock in New York, from Postgres's own zoneinfo
  ny="$(docker exec "$PG" psql -X -q -U "$ROLE" -d "$DB" -tAc     "SELECT to_char(now() AT TIME ZONE 'America/New_York', 'ID HH24MI')" 2>/dev/null | tr -d '\r' || true)"
  if ! [[ "$ny" =~ ^[1-7]\ [0-9]{4}$ ]]; then
    echo "REFUSED: the New York clock could not be read from $PG, so the nightly window cannot be checked" >&2
    exit 3
  fi
  dow="${ny%% *}"
  hm="$((10#${ny##* }))"
  # Mon-Fri from 22:15, and the first five minutes of the morning after (Tue-Sat)
  if { [ "$dow" -le 5 ] && [ "$hm" -ge 2215 ]; } || { [ "$dow" -ge 2 ] && [ "$dow" -le 6 ] && [ "$hm" -lt 5 ]; }; then
    echo "REFUSED: prod is off limits from 22:15 New York time on a weekday until 00:05 (the nightly pass); now ${ny##* }" >&2
    exit 3
  fi
fi

args=(-X -q -U "$ROLE" -d "$DB" -v ON_ERROR_STOP=1 -P pager=off)
[ "$CSV" -eq 1 ] && args+=(--csv)

printf '%s\n' "$SQL" | docker exec -i "$PG" psql "${args[@]}" -f -
