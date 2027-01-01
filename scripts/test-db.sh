#!/usr/bin/env bash
# test-db.sh — the backend tests' own Postgres: one container, one volume, apart from every stack.
#
# The suite (`backend/db/testdb.py`) connects here and nowhere else. It is plain `docker run`, never a Compose
# project, so no compose command on prod, dev, sig or a fork can reach it, and nothing here names their containers.
# One server holds every worktree's test databases. Any checkout may run `up`; pytest never starts it.
#
# Usage:
#   scripts/test-db.sh up       Create it, start it, or confirm it is up; returns once it answers. Safe to re-run.
#   scripts/test-db.sh status   Say whether it answers and how many sessions are connected. Exits 1 when it does not.
#   scripts/test-db.sh stop     Stop it and keep its databases. Refused while a session is connected, or when that
#                               cannot be told.
#   scripts/test-db.sh reset    Delete it WITH every test database, then create it again. Refused as `stop` is.
#                               The suite makes its databases again on the next run.
#
# The port, login and maintenance database are the constants of `backend/db/testdb.py`; change both together. The
# image applies them only to an empty volume, so a change takes a `reset`.
#
# Agent-legible: non-interactive, idempotent, greppable (--> progress, then a last OK: or FAIL: line).

set -euo pipefail

# Windows/Git Bash: stop MSYS from rewriting container paths in docker's arguments. No-op on Linux.
export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'

CONTAINER="alphadeck-test-postgres"
VOLUME="alphadeck_test_pgdata"
IMAGE="postgres:16"
PORT="5599"
DB_USER="alphadeck_test"
DB_PASSWORD="alphadeck_test"
MAINT_DB="alphadeck_test_maint"
# Test data may be lost in a crash, so a commit does not wait for the disk.
SERVER_ARGS=(-c synchronous_commit=off -c max_connections=200)
MEMORY="2g"

# On the volume: this script made it. On the container: the settings it was made with.
LABEL="alphadeck.test-db"
SPEC="$IMAGE port=$PORT user=$DB_USER db=$MAINT_DB memory=$MEMORY ${SERVER_ARGS[*]}"

WAIT_S="${TEST_DB_WAIT_S:-60}"

say()  { echo "--> $*"; }
fail() { echo "FAIL: $*" >&2; exit 1; }

usage() { awk 'NR==1{next} /^#/{sub(/^# ?/,""); print; next} {exit}' "${BASH_SOURCE[0]}"; }

# The container's state (running, exited, created, ...), or nothing when there is none.
state() {
  docker container ls --all --filter "name=^/${CONTAINER}\$" --format '{{.State}}' \
    || fail "Docker did not answer: start Docker Desktop, then run this again"
}

# The server is asked over TCP: during its first start the image runs a temporary one on the local socket only.
answers() {
  docker exec "$CONTAINER" pg_isready -q -h 127.0.0.1 -U "$DB_USER" -d "$MAINT_DB" >/dev/null 2>&1
}

sessions() {
  docker exec "$CONTAINER" psql -h 127.0.0.1 -U "$DB_USER" -d "$MAINT_DB" -tAc \
    "SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()" \
    | tr -d '[:space:]'
}

# A volume of this name that this script did not make belongs to something else: never mounted, never removed.
volume_exists() {
  local label
  label="$(docker volume inspect --format "{{index .Labels \"$LABEL\"}}" "$VOLUME" 2>/dev/null)" || return 1
  [ "$label" = "data" ] || fail "the volume $VOLUME exists and this script did not make it; look at it before going on"
}

# The settings the container was made with. One of this name without the label belongs to something else.
made_with() {
  local label
  label="$(docker container inspect --format "{{index .Config.Labels \"$LABEL\"}}" "$CONTAINER")" \
    || fail "could not read the label of $CONTAINER; nothing was changed"
  [ -n "$label" ] || fail "the container $CONTAINER exists and this script did not make it; nothing was changed"
  echo "$label"
}

# Anything but a clear "no sessions" refuses, a server that does not answer included: a run may be waiting on it.
refuse_while_in_use() {
  local n
  n="$(sessions)" || fail "could not count the sessions on $CONTAINER, so it may be in use; nothing was changed. Once you know no test run is on it, stop it by hand (docker stop $CONTAINER), then run this again"
  [ "$n" = "0" ] || fail "$n session(s) connected to $CONTAINER: a test run is using it; nothing was changed"
}

# A container in one of these states runs no server, so no session can be on it.
at_rest() {
  case "$1" in created|exited|dead) return 0 ;; *) return 1 ;; esac
}

wait_until_it_answers() {
  local deadline=$((SECONDS + WAIT_S))
  until answers; do
    if [ "$SECONDS" -ge "$deadline" ]; then
      docker logs --tail 20 "$CONTAINER" >&2 || true
      fail "$CONTAINER did not answer within ${WAIT_S}s (its last log lines are above)"
    fi
    sleep 0.5
  done
}

up() {
  local now made
  now="$(state)"
  if [ -n "$now" ]; then
    made="$(made_with)"
    [ "$made" = "$SPEC" ] || fail "$CONTAINER was made with other settings ($made); run: bash scripts/test-db.sh reset"
    if [ "$now" != "running" ]; then
      say "starting $CONTAINER (it was $now)"
      docker start "$CONTAINER" >/dev/null || fail "$CONTAINER did not start (is port $PORT taken?)"
    fi
  else
    if ! volume_exists; then
      docker volume create --label "$LABEL=data" "$VOLUME" >/dev/null || fail "could not create the volume $VOLUME"
    fi
    say "creating $CONTAINER on port $PORT"
    docker run --detach --name "$CONTAINER" --label "$LABEL=$SPEC" --restart unless-stopped --memory "$MEMORY" \
      --publish "127.0.0.1:$PORT:5432" --publish "[::1]:$PORT:5432" \
      --volume "$VOLUME:/var/lib/postgresql/data" \
      --env "POSTGRES_USER=$DB_USER" --env "POSTGRES_PASSWORD=$DB_PASSWORD" --env "POSTGRES_DB=$MAINT_DB" \
      "$IMAGE" "${SERVER_ARGS[@]}" >/dev/null \
      || [ "$(state)" = "running" ] \
      || fail "$CONTAINER was not created (is port $PORT taken?)"   # running: another checkout's `up` came first
  fi
  wait_until_it_answers
  echo "OK: $CONTAINER answers on localhost:$PORT"
}

status() {
  local now
  now="$(state)"
  [ "$now" = "running" ] || fail "$CONTAINER is ${now:-not there}; run: bash scripts/test-db.sh up"
  answers || fail "$CONTAINER is running but does not answer"
  echo "OK: $CONTAINER answers on localhost:$PORT, $(sessions) session(s) connected"
}

stop() {
  local now
  now="$(state)"
  if [ -z "$now" ]; then echo "OK: there is no $CONTAINER"; return; fi
  made_with >/dev/null
  if ! at_rest "$now"; then
    refuse_while_in_use
    docker stop "$CONTAINER" >/dev/null || fail "$CONTAINER did not stop"
  fi
  echo "OK: $CONTAINER is stopped and its databases are kept"
}

reset() {
  local now has_volume=0
  now="$(state)"
  if volume_exists; then has_volume=1; fi
  if [ -n "$now" ]; then
    made_with >/dev/null
    at_rest "$now" || refuse_while_in_use
    say "removing $CONTAINER"
    docker rm --force "$CONTAINER" >/dev/null || fail "$CONTAINER was not removed"
  fi
  if [ "$has_volume" = 1 ]; then
    say "removing its volume $VOLUME"
    docker volume rm "$VOLUME" >/dev/null || fail "the volume $VOLUME was not removed"
  fi
  up
}

[ "$#" -eq 1 ] || { usage; exit 2; }
case "$1" in
  up)     up ;;
  status) status ;;
  stop)   stop ;;
  reset)  reset ;;
  -h|--help) usage ;;
  *)      echo "FAIL: unknown command: $1" >&2; usage; exit 2 ;;
esac
