#!/usr/bin/env bash
# prod-sql.sh — run ONE read-only SQL query on a stack's database as the read-only login `alphadeck_ro`.
#
# The one sanctioned way to read a real database outside pytest (AGENTS.md, safety rules). It signs in as
# `alphadeck_ro` (scripts/create-readonly-role.sh), a role the database itself stops from writing, over the
# Postgres container's local socket. It never uses DATABASE_URL, the app's login or the published port.
# Full model: docs/OPERATIONS.md §Connections.
#
# Usage:
#   scripts/prod-sql.sh [--stack=prod|dev] [--csv] [--operator-override] "SELECT …"
#   scripts/prod-sql.sh [--stack=prod|dev] [--csv] [--operator-override] -f query.sql
#   echo "SELECT …" | scripts/prod-sql.sh [--stack=prod|dev] [--csv] [--operator-override] -
#
# Refusals (exit 3, nothing run):
#   - prod inside the nightly window, from 22:15 New York time on a weekday, while tonight's cron wake is still
#     working. The window ends when the wake has finished: the newest run record (/data/cron_runs) started
#     tonight and reads `finished`, and the sidecar has since printed its `daily-cron: next run` line (the pass,
#     its backup and the editions nightly are all behind it). If that cannot be shown, the window ends at 00:05
#     the next morning (the pass starts at 22:30 and is bounded at 5400 s). The clock is read from Postgres,
#     because Git for Windows ships no zoneinfo and `TZ=America/New_York date` silently prints UTC there
#     (scripts/deploy.sh). A clock that cannot be read refuses too.
#     `--operator-override` reads inside the window anyway. It is the operator's: an agent passes it only when
#     the operator asked for that read in the conversation, never on its own judgment. The read is still
#     read-only; the cost is contention with a pass that owns the database.
#   - a query that names a sign-in or secret table or column (below): accounts, tokens, sessions, OAuth rows and
#     webhook addresses stay unread, and so does the steward's issue log (`ops_issue`: it names users beside
#     failure kinds). No flag lifts this one.
#     This is a courtesy filter, not a security boundary; the boundary is that the role cannot write.
#
# Results can hold a user's private workspace (thesis names, baskets, decisions): never paste them into a PR,
# a commit or a tracked doc. Keep a query cheap: the role's statement timeout is 60 s.

set -euo pipefail
export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'

ROLE="alphadeck_ro"
STACK="prod"
CSV=0
OVERRIDE=0
SQL=""
# ops_issue: the steward's issue log names users beside failure kinds (migration 0240); the Admin page reads it.
SECRET_TABLES='app_user|api_token|user_session|oauth_client|oauth_consent|oauth_grant|oauth_code|oauth_access_token|oauth_refresh_token|user_meta|ops_issue|password_hash|token_hash|slack_webhook_url|notify_webhook'

while [ "$#" -gt 0 ]; do
  case "$1" in
    --stack=*) STACK="${1#--stack=}" ;;
    --csv) CSV=1 ;;
    --operator-override) OVERRIDE=1 ;;
    --help|-h) sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -f) shift; [ "$#" -gt 0 ] || { echo "FAIL: -f needs a file" >&2; exit 2; }; SQL="$(cat "$1")" ;;
    -) SQL="$(cat)" ;;
    --*) echo "FAIL: unknown argument: $1" >&2; exit 2 ;;
    *) SQL="$1" ;;
  esac
  shift
done

case "$STACK" in
  prod) PG="alphadeck-postgres-1"; DB="alphadeck"; BACKEND="alphadeck-backend-1"; CRON="alphadeck-cron-1" ;;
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

# Has tonight's cron wake finished? Prints the pass's finish time (UTC) and returns 0 only when the newest run
# record started after the window opened and reads `finished`, AND the sidecar printed `daily-cron: next run`
# after that finish (so the backup and the editions nightly behind the pass are done too). Anything unreadable
# returns 1: the caller refuses.
wake_finished() {
  local since fin logs
  since="$(docker exec "$PG" psql -X -q -U "$ROLE" -d "$DB" -tAc "SELECT to_char(((date_trunc('day', (now() AT TIME ZONE 'America/New_York') - interval '22 hours 15 minutes') + interval '22 hours 15 minutes') AT TIME ZONE 'America/New_York') AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS')" 2>/dev/null | tr -d '\r' || true)"
  [[ "$since" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}$ ]] || return 1
  fin="$(docker exec "$BACKEND" python -c '
import glob, json, sys
since = sys.argv[1]
files = sorted(glob.glob("/data/cron_runs/*.json"))
if not files:
    sys.exit(1)
doc = json.load(open(files[-1]))
started = str(doc.get("started_at") or "")
finished = str(doc.get("finished_at") or "")
if doc.get("status") != "finished" or not finished.endswith("+00:00") or not started.endswith("+00:00"):
    sys.exit(1)
if started[:19] < since:
    sys.exit(1)
print(finished[:19] + "Z")
' "$since" 2>/dev/null | tr -d '\r' || true)"
  [[ "$fin" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || return 1
  logs="$(docker logs --since "$fin" "$CRON" 2>&1 || true)"
  grep -q 'daily-cron: next run' <<<"$logs" || return 1
  printf '%s\n' "$fin"
}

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
    if [ "$OVERRIDE" -eq 1 ]; then
      echo "OVERRIDE: reading prod inside the nightly window on the operator's word (now ${ny##* } New York time)" >&2
    elif fin="$(wake_finished)"; then
      echo "note: inside the nightly window, but tonight's cron wake has finished (pass finished $fin); reading" >&2
    else
      echo "REFUSED: prod is off limits from 22:15 New York time on a weekday until tonight's cron wake has finished, or 00:05 (the nightly pass); now ${ny##* }. The operator can lift this with --operator-override" >&2
      exit 3
    fi
  fi
fi

args=(-X -q -U "$ROLE" -d "$DB" -v ON_ERROR_STOP=1 -P pager=off)
[ "$CSV" -eq 1 ] && args+=(--csv)

printf '%s\n' "$SQL" | docker exec -i "$PG" psql "${args[@]}" -f -
