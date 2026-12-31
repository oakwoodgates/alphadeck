#!/usr/bin/env bash
# deploy.sh — take MERGED code live on the PROD stack, with the procedure's guards built in.
#
# Wraps the deploy skill's prod steps, whose by-hand form stays the fallback: refuse unless it is safe to deploy, take
# a labeled backup, rebuild the named services from the merged main (naming `backend` brings `cron` along: both
# images from one sha; GIT_SHA is read from the checkout, never taken as an argument), apply the
# frontend-restart rule, then VERIFY the real artifact.
#
# Usage:
#   scripts/deploy.sh --label <label> <service>... [--dry-run]
#       services: frontend | backend | cron (one or more). backup -> build -> check again -> recreate ->
#       restart rule -> verify.
#       Naming backend also rebuilds cron from the same sha (the cron's image carries the nightly code, and
#       /admin/status alarms "one image is stale" when the two shas differ), unless --backend-only or --hold-cron.
#   scripts/deploy.sh --label <label> --backend-only backend [--dry-run]
#       the backend ALONE: the cron keeps its image, so the two run different code until the cron is rebuilt too.
#   scripts/deploy.sh --label <label> --hold-cron <service>... [--dry-run]
#       the same build with the cron sidecar HELD STOPPED, for a data change that must land before the nightly
#       runs the new code: services frontend | backend only.
#   scripts/deploy.sh --env-only cron|backend [--label <label>] [--dry-run]
#       an ENV change to ONE service: recreate it with NO build (`up -d --no-deps --no-build <service>` keeps
#       its image). No backup unless --label is given. `backend` (e.g. an LLM seam's provider or model,
#       docs/DATA_FLOW.md) recreates the backend alone: the cron is not recreated, and the frontend is
#       restarted (the restart rule below).
#   scripts/deploy.sh --help
#
#   --label L    names the pre-deploy backup (labeled = prune-exempt). Letters, digits, '.', '_', '-'.
#                REQUIRED for a build.
#   --backend-only  rebuild the backend without the cron: refuses (exit 2) unless backend is named, with `cron`
#                named, and with --env-only or --hold-cron. Prints a warning up front: backend and cron will
#                run different code.
#   --hold-cron  deploy with alphadeck-cron-1 kept STOPPED: refuses (exit 2) with `cron` named or with
#                --env-only, and (exit 3) unless the cron is already stopped (`docker compose -f
#                docker-compose.yml -f docker-compose.prod.yml stop cron`). The build never starts it, and
#                the verification expects it STILL stopped (it fails if it came up) instead of running.
#   --dry-run    runs the LOCAL checks (git, the clock) and prints every stack check, command, and
#                verification; touches no Docker and no endpoint, changes nothing (`git ls-remote`
#                stands in for `git fetch`, so not even a remote-tracking ref moves).
#
# Refuses, changing nothing (exit 3), unless: this is the MAIN checkout (not a worktree) and has its
# .env; the tree is clean; the branch is main; HEAD == origin/main after a fetch (deploy what is merged);
# the America/New_York clock is outside 22:20-22:50 (the 22:30 nightly pass); no pass is running
# (/admin/status) and the call-of-record lock is free (pipeline/run_lock.py); and, whenever the cron will be
# recreated (a build that names cron or backend without --backend-only/--hold-cron, or --env-only cron), the
# editions lock is free (an editions job, the nightly page job or a hand `editions.run cut`, dies with the cron)
# and no vendor share sweep (`pipeline.vendor_share_check`, weekly, about 6 hours, no retry until the next week) is
# in the cron container's process list: the sweep takes no lock and records no run, so its process is the one sign.
# The two locks and the sweep are checked AGAIN just before the containers are recreated, after the backup and the
# build: a refusal there is exit 3 too, with every container as it was (the backup and the built images stay).
#
# Verifies: the backend is healthy; :8080/api/health answers 200 (the /api PROXY); ALPHADECK_IMAGE_SHA
# in each rebuilt backend/cron container equals the sha built (with --env-only: is unchanged from before the
# recreate); the cron container runs and printed its
# boot lines (with --hold-cron: stayed stopped); /admin/status reads, with no new cron.alarms line and no
# quiet -> loud cron.status.
#
# Exit: 0 deployed + verified (or a clean dry-run) · 2 usage · 3 refused (no container changed) ·
#       4 a step failed · 5 deployed but a verification failed. On 4/5: the stack-recovery skill.
# Knobs: DEPLOY_WAIT_S (default 240) bounds each readiness poll; DEPLOY_POLL_S (default 5) is its interval;
#        DEPLOY_RETRY_S (default 1) is the pause before the one retry of a local read at the same address.
#
# Local reads (/admin/status, /api/health) try [::1] then 127.0.0.1 — two tries at each, DEPLOY_RETRY_S
# apart — and fail only when every address fails; the ok: line says which address answered. Never plain
# `localhost`: on this host Docker Desktop's IPv4 loopback forward intermittently resets while [::1]
# answers (MEASURED 2026-10-29: `curl 127.0.0.1:8000` reset, `curl [::1]:8000` 200 in 0.3 s) and
# `localhost` resolves to either. An unreadable status still REFUSES (fail-closed): the fallback adds an
# address to try, never a guess.
#
# Agent-legible by contract: non-interactive, exit-code-clean, greppable (--> progress, ok:/REFUSE:
# lines, a terminal OK:/FAIL: line). Run it from the MAIN checkout, on a clean main; never from a worktree.

set -euo pipefail

# --- constants ---------------------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PROD=(-f docker-compose.yml -f docker-compose.prod.yml)   # relative -f names; we cd to REPO_ROOT (the MSYS-path dodge, refresh-dev.sh)
BACKEND_C="alphadeck-backend-1"
CRON_C="alphadeck-cron-1"
FRONTEND_C="alphadeck-frontend-1"
# Every local READ of the stack tries these addresses in turn, never `localhost` (see the header). IPv6 first:
# it is the one that answered when Docker Desktop's IPv4 loopback forward reset (2026-10-29).
LOOPBACKS=('[::1]' '127.0.0.1')
ADMIN_PATH=":8000/admin/status"
PROXY_PATH=":8080/api/health"
LOOPBACK_TRIES=2   # per address: the first try plus ONE short retry
WINDOW_FROM=2220   # HHMM America/New_York, inclusive both ends: the nightly pass fires at 22:30
WINDOW_TO=2250
WAIT_S="${DEPLOY_WAIT_S:-240}"
POLL_S="${DEPLOY_POLL_S:-5}"
RETRY_S="${DEPLOY_RETRY_S:-1}"
RECOVERY="see the stack-recovery skill (.agents/skills/stack-recovery/SKILL.md); the by-hand steps are the deploy skill (.agents/skills/deploy/SKILL.md)"

# GIT_SHA is a provenance claim stamped on every call-of-record row: it comes from `git rev-parse HEAD`
# below and nowhere else, so a stale value exported in the caller's shell must not leak into a build.
unset GIT_SHA

# Read /admin/status's JSON in the backend's own Python (the host may have no jq or python). Fail-closed:
# the caller accepts only a known cron.status. `running` = the verdict says so, OR the newest run artifact
# is still running inside its timeout: the verdict ranks unhealthy/stale/gappy ABOVE running, so a pass in
# flight on an alarmed stack reads `unhealthy` and only unfinished_run shows it. Single quotes only: this
# string crosses MSYS into docker.exe on Windows.
STATUS_PY="import json,sys; d=json.load(sys.stdin); c=d.get('cron') or {}; u=d.get('unfinished_run') or {}; run=c.get('status')=='running' or (u.get('status')=='running' and not u.get('past_timeout')); print('status=%s' % c.get('status')); print('running=%d' % run); [print('alarm=' + ' '.join(str(a).split())) for a in (c.get('alarms') or [])]"

# Is an advisory lock held in the pass-lock namespace (pipeline/run_lock.py)? $1 names the lock id constant:
# LOCK_ID_CALL_OF_RECORD (a daily pass, an Admin "Run daily now", or a backfill) or LOCK_ID_EDITIONS (the nightly
# editions page job, or a hand `editions.run cut`: both take it through acquire_editions_lock). A READ of
# pg_locks that never takes the lock, so it cannot make a pass starting in that instant refuse itself. Prints
# `free` or `held: <who>`.
lock_py() {
  printf '%s' "from db.session import connect; from pipeline.run_lock import LOCK_NAMESPACE as k1, LOCK_ID_$1 as k2, describe_holder; c=connect(); n=c.execute('SELECT count(*) AS n FROM pg_locks WHERE locktype = %s AND granted AND classid = %s AND objid = %s AND objsubid = 2 AND database = (SELECT oid FROM pg_database WHERE datname = current_database())', ('advisory', k1, k2)).fetchone()['n']; print(('held: ' + (describe_holder(c, lock_id=k2) or 'an unnamed session')) if n else 'free'); c.close()"
}
LOCK_PY="$(lock_py CALL_OF_RECORD)"
EDITIONS_LOCK_PY="$(lock_py EDITIONS)"

# --- helpers -----------------------------------------------------------------------------------------
say()  { echo "--> $*"; }
ok()   { echo "    ok: $*"; }
usage() { awk 'NR==1{next} /^#/{sub(/^# ?/,""); print; next} {exit}' "${BASH_SOURCE[0]}"; }
usage_refuse() { echo "REFUSE: $*" >&2; echo >&2; usage >&2; exit 2; }
step_fail() { echo "FAIL: $* — $RECOVERY" >&2; exit 4; }
trap 'echo "FAIL: unexpected error near line $LINENO — $RECOVERY" >&2; exit 4' ERR

REFUSED=0
refuse() { echo "REFUSE: $*" >&2; REFUSED=$((REFUSED + 1)); }
VFAILED=0
vfail() { echo "    FAIL: $*" >&2; VFAILED=$((VFAILED + 1)); }

# Windows/Git Bash: no MSYS path rewriting of docker's arguments (a /path argument would reach docker.exe as
# C:/Program Files/Git/path). Scoped to docker on purpose, NOT exported: curl.exe is native too and must keep
# its normal conversion. A no-op on Linux.
docker() { MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' command docker "$@"; }

# Print a command, then run it; under --dry-run only print it.
run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "    would run: $*"
    return 0
  fi
  echo "+ $*"
  "$@"
}

has() { # is $1 among the requested services?
  local s
  for s in ${SERVICES[@]+"${SERVICES[@]}"}; do [ "$s" = "$1" ] && return 0; done
  return 1
}

# The wall clock in America/New_York, whatever the host's TZ, as "YYYY-mm-dd HH:MM EST|EDT". The IANA
# name first (Linux, any host with tzdata). Git for Windows ships NO zoneinfo, so there
# `TZ=America/New_York date` SILENTLY prints UTC labeled "GMT" (MEASURED 2026-10-17 on the deploy host,
# 05:56 GMT for 01:56 EDT): hence the zone check, and the fallback to the POSIX rule for US Eastern since
# 2007 (DST from the second Sunday of March to the first Sunday of November), which needs no zoneinfo at
# all. Neither yields EST/EDT -> non-zero, and the caller refuses: the window cannot be checked.
ny_clock() {
  local tz out
  for tz in America/New_York 'EST5EDT,M3.2.0,M11.1.0'; do
    out="$(TZ="$tz" date '+%Y-%m-%d %H:%M %Z' 2>/dev/null || true)"
    if [[ "$out" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}\ [0-9]{2}:[0-9]{2}\ E[SD]T$ ]]; then
      echo "$out"
      return 0
    fi
  done
  return 1
}

# Every URL a local read tries ("http://[::1]<path> or http://127.0.0.1<path>"), for the messages.
urls_for() {
  local a out=""
  for a in "${LOOPBACKS[@]}"; do out+="${out:+ or }http://${a}$1"; done
  echo "$out"
}
ADMIN_URLS="$(urls_for "$ADMIN_PATH")"
PROXY_URLS="$(urls_for "$PROXY_PATH")"
TRY_NOTE="tried in turn, ${LOOPBACK_TRIES} tries each"

# GET http://<address><path> ($1; curl's other args follow) at each LOOPBACKS address in turn: LOOPBACK_TRIES
# tries at each, RETRY_S apart, stopping at the first curl that exits 0. Succeeds with G_ADDR = the address
# that answered and G_OUT = that curl's output. Fails, only when EVERY address failed, with G_ERR = each
# address's last output line ("; "-joined) and G_OUT = the last failure's output. It only walks addresses:
# whether an answer is usable (a parsable status, a 200) is the caller's call, and an unusable one refuses
# there (fail-closed) instead of falling through to the next address. The error is curl's 56 ("Recv failure:
# Connection was reset", 2026-10-29), which comes AFTER the connect, so curl's own `localhost` fallback
# (a refused connect only) never ran: hence explicit addresses.
G_OUT="" ; G_ADDR="" ; G_ERR="" ; G_401=0
loopback_get() {
  local path="$1" addr n last
  shift
  G_OUT="" ; G_ADDR="" ; G_ERR="" ; G_401=0
  for addr in "${LOOPBACKS[@]}"; do
    for ((n = 1; n <= LOOPBACK_TRIES; n++)); do
      if G_OUT="$(curl "$@" "http://${addr}${path}" 2>&1)"; then
        G_ADDR="$addr"
        G_ERR=""
        return 0
      fi
      # A 401 is an ANSWER (the login door, docs/AUTH.md): the API is up and refused the credential. Retrying
      # or walking to the next address cannot change it, so stop here and let the caller name the fix.
      case "$G_OUT" in
        *"returned error: 401"*) G_ADDR="$addr" ; G_401=1 ; G_ERR="${addr}: 401" ; return 1 ;;
      esac
      if [ "$n" -lt "$LOOPBACK_TRIES" ]; then sleep "$RETRY_S"; fi
    done
    last="${G_OUT//$'\r'/}"
    last="${last##*$'\n'}"
    G_ERR+="${G_ERR:+; }${addr}: ${last}"
  done
  return 1
}

# Read /admin/status into S_STATUS (one cron.status word), S_RUNNING (0|1) and S_ALARMS (one line each),
# with S_ADDR = the address that answered and S_WHERE = the URL(s) to name in a message.
# Non-zero, with S_ERR, when it cannot be read or parsed into a known verdict (fail-closed).
S_STATUS="" ; S_RUNNING="" ; S_ALARMS=() ; S_ERR="" ; S_ADDR="" ; S_WHERE="$ADMIN_URLS"
# The login door (docs/AUTH.md): /admin/status is steward-only, so the probe sends a super admin's API token,
# ALPHADECK_OPS_TOKEN from .env (minted with `python -m pipeline.users token create --email <admin> --name ops`).
# Read as one line from .env, never sourced; never printed (a dry-run names only whether it is set).
OPS_TOKEN=""
if [ -f "$REPO_ROOT/.env" ]; then
  OPS_TOKEN="$(sed -n 's/^[[:space:]]*ALPHADECK_OPS_TOKEN=//p' "$REPO_ROOT/.env" | tail -n 1 | tr -d '\r')"
  OPS_TOKEN="${OPS_TOKEN#[\"\']}" ; OPS_TOKEN="${OPS_TOKEN%[\"\']}"
fi
OPS_AUTH=()
if [ -n "$OPS_TOKEN" ]; then
  OPS_AUTH=(-H "Authorization: Bearer ${OPS_TOKEN}")
  OPS_NOTE="with Authorization: Bearer <ALPHADECK_OPS_TOKEN from .env>"
else
  OPS_NOTE="with NO Authorization header (.env sets no ALPHADECK_OPS_TOKEN, so /admin/status will answer 401)"
fi
OPS_FIX="/admin/status answered 401 (the login door, docs/AUTH.md): mint a super admin's token with \`python -m pipeline.users token create --email <admin> --name ops\` and put it in .env as ALPHADECK_OPS_TOKEN"
read_status() {
  local json parsed line
  S_STATUS="" ; S_RUNNING="" ; S_ALARMS=() ; S_ERR="" ; S_ADDR="" ; S_WHERE="$ADMIN_URLS"
  if ! loopback_get "$ADMIN_PATH" -fsS -g --connect-timeout 5 --max-time 60 ${OPS_AUTH[@]+"${OPS_AUTH[@]}"}; then
    S_ERR="$G_ERR"
    if [ "$G_401" -eq 1 ]; then S_ERR="$OPS_FIX"; S_WHERE="http://${G_ADDR}${ADMIN_PATH}"; fi
    return 1
  fi
  json="$G_OUT"
  S_ADDR="$G_ADDR"
  S_WHERE="http://${S_ADDR}${ADMIN_PATH}"
  if ! parsed="$(printf '%s' "$json" | docker exec -i "$BACKEND_C" python -c "$STATUS_PY" 2>&1)"; then
    S_ERR="parse: ${parsed##*$'\n'}"
    return 1
  fi
  while IFS= read -r line; do
    line="${line%$'\r'}"
    case "$line" in
      status=*)  S_STATUS="${line#status=}" ;;
      running=*) S_RUNNING="${line#running=}" ;;
      alarm=*)   S_ALARMS+=("${line#alarm=}") ;;
    esac
  done <<< "$parsed"
  case "$S_STATUS" in
    healthy|stale|never_ran|unhealthy|gappy|running) ;;
    *) S_ERR="unrecognized cron.status '${S_STATUS}'"; return 1 ;;
  esac
  case "$S_RUNNING" in
    0|1) ;;
    *) S_ERR="unrecognized running flag '${S_RUNNING}'"; return 1 ;;
  esac
}

print_alarms() {
  local a
  for a in ${S_ALARMS[@]+"${S_ALARMS[@]}"}; do echo "        alarm: $a"; done
}

is_quiet() { case "$1" in healthy|never_ran|running) return 0 ;; esac; return 1; }

# Poll a predicate until it holds or DEPLOY_WAIT_S passes (always at least one try).
poll() {
  local deadline=$((SECONDS + WAIT_S))
  while :; do
    "$@" && return 0
    [ "$SECONDS" -lt "$deadline" ] || return 1
    sleep "$POLL_S"
  done
}
LAST=""
backend_healthy() {
  LAST="$(docker inspect --format '{{.State.Health.Status}}' "$BACKEND_C" 2>&1)" || true
  LAST="${LAST//$'\r'/}"
  [ "$LAST" = "healthy" ]
}
PROXY_ADDR=""
proxy_200() { # sets PROXY_ADDR when an address answered 200; else LAST says what each answered
  local code
  PROXY_ADDR=""
  if ! loopback_get "$PROXY_PATH" -fsS -g --max-time 10 -w '\n%{http_code}'; then
    LAST="$G_ERR" # -f makes an HTTP error a failure, so a 502 on every address lands here, as '<addr>: 502'
    return 1
  fi
  code="${G_OUT##*$'\n'}"
  code="${code//$'\r'/}"
  LAST="${G_ADDR}: ${code}"
  [ "$code" = "200" ] || return 1
  PROXY_ADDR="$G_ADDR"
}
CRON_LOGS=""
cron_up() {
  LAST="$(docker inspect --format '{{.State.Status}}' "$CRON_C" 2>&1)" || true
  LAST="${LAST//$'\r'/}"
  [ "$LAST" = "running" ]
}
cron_booted() { # running AND the sidecar printed its second boot line (it does so before any DB wait)
  cron_up || return 1
  CRON_LOGS="$(docker logs --tail 60 "$CRON_C" 2>&1)" || true
  [[ "$CRON_LOGS" == *"daily-cron: each pass bounded at"* ]]
}
image_sha() { # ALPHADECK_IMAGE_SHA inside container $1 ("" when unset or unreadable)
  local v
  v="$(docker exec "$1" printenv ALPHADECK_IMAGE_SHA 2>/dev/null)" || v=""
  v="${v//$'\r'/}"
  echo "${v%%$'\n'*}"
}

# Is the vendor share sweep running in the cron container? Sets SWEEP to `none: <why>`, `running` or
# `unknown: <what was read>` (the caller refuses on anything but none). A container that is stopped, restarting or
# absent holds no process. A process list without the sidecar's own script is not a readable answer.
SWEEP=""
read_sweep() {
  local procs
  cron_up || true
  case "$LAST" in
    running|paused) ;;
    exited|created|dead|restarting) SWEEP="none: $CRON_C is '$LAST'"; return 0 ;;
    *[Nn]"o such object"*) SWEEP="none: there is no $CRON_C container"; return 0 ;;
    *) SWEEP="unknown: $CRON_C's state read gave '${LAST##*$'\n'}'"; return 0 ;;
  esac
  if ! procs="$(docker top "$CRON_C" -eo pid,args 2>&1)"; then
    procs="${procs//$'\r'/}"
    SWEEP="unknown: docker top $CRON_C failed: ${procs##*$'\n'}"
    return 0
  fi
  case "$procs" in
    *pipeline.vendor_share_check*) SWEEP="running" ;;
    *daily_cron.sh*) SWEEP="none: not among $CRON_C's processes" ;;
    *) SWEEP="unknown: docker top $CRON_C did not list daily_cron.sh" ;;
  esac
}

# The checks that find work a recreate would break: the call-of-record lock, and when the cron is recreated the
# editions lock and the vendor share sweep. Run before anything changes and again just before the containers are
# recreated, because the backup and the build between them take minutes. Each failure is one refuse().
check_busy() {
  local lock
  if lock="$(docker exec "$BACKEND_C" python -c "$LOCK_PY" 2>&1)"; then
    lock="${lock//$'\r'/}"
    lock="${lock##*$'\n'}"
    case "$lock" in
      free)   ok "the call-of-record lock is free" ;;
      held:*) refuse "the call-of-record lock is ${lock} — a daily pass or a backfill is writing calls; wait for it to finish" ;;
      *)      refuse "the call-of-record lock read gave '${lock}' — a running pass cannot be ruled out" ;;
    esac
  else
    refuse "cannot read the call-of-record lock (${lock##*$'\n'}) — a running pass or backfill cannot be ruled out"
  fi
  if [ "$RECREATES_CRON" -eq 1 ]; then
    # Read like the call-of-record lock: both editions jobs (the nightly page job, `editions.run cut`) take
    # LOCK_ID_EDITIONS, and recreating the cron container kills whichever is running in it.
    if lock="$(docker exec "$BACKEND_C" python -c "$EDITIONS_LOCK_PY" 2>&1)"; then
      lock="${lock//$'\r'/}"
      lock="${lock##*$'\n'}"
      case "$lock" in
        free)   ok "the editions lock is free" ;;
        held:*) refuse "the editions lock is ${lock} — an editions job (the nightly page job or a hand editions cut) is running, and recreating the cron would kill it; wait for it to finish" ;;
        *)      refuse "the editions lock read gave '${lock}' — a running editions job cannot be ruled out" ;;
      esac
    else
      refuse "cannot read the editions lock (${lock##*$'\n'}) — a running editions job cannot be ruled out, and recreating the cron would kill it"
    fi
    read_sweep
    case "$SWEEP" in
      none:*)  ok "no vendor share sweep is running (${SWEEP#none: })" ;;
      running) refuse "the weekly vendor share sweep (pipeline.vendor_share_check) is running in $CRON_C — recreating the cron would kill it, and it has no retry until next week; wait for it to finish (a full sweep takes about 6 hours), or leave the cron alone: --backend-only backend, or frontend by itself" ;;
      *)       refuse "cannot tell whether the vendor share sweep is running (${SWEEP#unknown: }) — a running sweep cannot be ruled out, and recreating the cron would kill it" ;;
    esac
  fi
}

# check_busy again, just before a recreate: any refusal stops here, with every container as it was.
recheck_busy() {
  local kept="$1"
  if [ "$RECREATES_CRON" -eq 1 ]; then
    say "the two locks and the share sweep again, just before the recreate"
  else
    say "the call-of-record lock again, just before the recreate"
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    print_busy_reads
    return 0
  fi
  REFUSED=0
  check_busy
  if [ "$REFUSED" -gt 0 ]; then
    echo "FAIL: refused — $REFUSED check(s) failed just before the recreate (the REFUSE: lines above); no container was changed${kept}. Run the same deploy again once they clear" >&2
    exit 3
  fi
}

print_busy_reads() { # the dry-run lines of check_busy
  echo "    would read: docker exec $BACKEND_C python -c <pg_locks read> — refuse if the call-of-record lock is held (pipeline/run_lock.py)"
  if [ "$RECREATES_CRON" -eq 1 ]; then
    echo "    would read: docker exec $BACKEND_C python -c <pg_locks read> — refuse if the editions lock is held (LOCK_ID_EDITIONS: the nightly editions job or a hand editions cut; recreating the cron kills it)"
    echo "    would read: docker inspect --format '{{.State.Status}}' $CRON_C, then docker top $CRON_C -eo pid,args — refuse if the vendor share sweep is running (pipeline.vendor_share_check; recreating the cron kills it)"
  fi
}

# --- args --------------------------------------------------------------------------------------------
LABEL=""
ENV_ONLY=0
HOLD_CRON=0
BACKEND_ONLY=0
DRY_RUN=0
SERVICES=()
while [ $# -gt 0 ]; do
  case "$1" in
    --label)   [ $# -ge 2 ] || usage_refuse "--label needs a value"; LABEL="$2"; shift ;;
    --label=*) LABEL="${1#--label=}" ;;
    --env-only) ENV_ONLY=1 ;;
    --hold-cron) HOLD_CRON=1 ;;
    --backend-only) BACKEND_ONLY=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --help|-h) usage; exit 0 ;;
    -*)        usage_refuse "unknown option: $1" ;;
    frontend|backend|cron) SERVICES+=("$1") ;;
    *)         usage_refuse "unknown service '$1' — the services are frontend, backend, cron" ;;
  esac
  shift
done

# Canonical order, duplicates dropped.
_want=()
for _s in frontend backend cron; do has "$_s" && _want+=("$_s"); done
SERVICES=(${_want[@]+"${_want[@]}"})
[ ${#SERVICES[@]} -gt 0 ] || usage_refuse "name at least one service: frontend, backend, cron"

if [ "$BACKEND_ONLY" -eq 1 ]; then
  [ "$ENV_ONLY" -eq 0 ] \
    || usage_refuse "--backend-only cannot be combined with --env-only: --env-only names its one service (--env-only backend already leaves the cron alone)"
  [ "$HOLD_CRON" -eq 0 ] \
    || usage_refuse "--backend-only cannot be combined with --hold-cron: --hold-cron already deploys without the cron (and keeps it stopped)"
  has backend \
    || usage_refuse "--backend-only needs backend named — it opts out of the cron that a backend deploy brings along"
  if has cron; then
    usage_refuse "--backend-only keeps the cron out of the deploy, so it cannot also deploy cron — drop --backend-only to rebuild both from one sha"
  fi
fi
if [ "$HOLD_CRON" -eq 1 ]; then
  [ "$ENV_ONLY" -eq 0 ] \
    || usage_refuse "--hold-cron cannot be combined with --env-only: --env-only cron recreates (starts) the cron, and --env-only backend leaves it as it is"
  if has cron; then
    usage_refuse "--hold-cron keeps the cron stopped, so it cannot also deploy cron — name frontend and/or backend (start the cron later with scripts/deploy.sh --label <label> cron)"
  fi
fi
if [ "$ENV_ONLY" -eq 1 ]; then
  [ "${SERVICES[*]}" = "cron" ] || [ "${SERVICES[*]}" = "backend" ] \
    || usage_refuse "--env-only recreates ONE service, cron or backend (scripts/deploy.sh --env-only cron, or --env-only backend); a frontend change, or more than one service, is a build"
else
  [ -n "$LABEL" ] \
    || usage_refuse "a build needs --label <label> — the pre-deploy backup is not optional (e.g. --label pre-deploy-pr123)"
fi
if [ -n "$LABEL" ] && ! [[ "$LABEL" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]]; then
  usage_refuse "--label '$LABEL' must be letters, digits, '.', '_', '-' (start alphanumeric, at most 64): pipeline.backup slugs anything else, and a label with no letters or digits makes an UNLABELED, prunable dump"
fi

# A backend deploy brings the cron: the cron image carries the nightly code, and /admin/status alarms when its last
# pass ran a different sha than the backend. Not with --backend-only (the explicit opt-out) or --hold-cron (the cron
# stays stopped); not for --env-only (no build). The cron is last in the canonical order, so appending keeps it.
CRON_WITH_BACKEND=0
if [ "$ENV_ONLY" -eq 0 ] && [ "$HOLD_CRON" -eq 0 ] && [ "$BACKEND_ONLY" -eq 0 ] && has backend && ! has cron; then
  SERVICES+=(cron)
  CRON_WITH_BACKEND=1
fi
# Will this deploy recreate the cron container? (A build naming it, or --env-only, whose one service is the cron.)
# A recreate kills a running editions job or vendor share sweep, so both are checked exactly then.
RECREATES_CRON=0
if has cron; then RECREATES_CRON=1; fi

cd "$REPO_ROOT" || step_fail "cannot cd to the repo root: $REPO_ROOT"

ENV_SVC=""   # with --env-only: the one service recreated (cron or backend)
if [ "$ENV_ONLY" -eq 1 ]; then
  ENV_SVC="${SERVICES[0]}"
  what="$ENV_SVC (env-only: recreate with no build; the image is kept)"
else
  what="${SERVICES[*]} (rebuild)"
  if [ "$HOLD_CRON" -eq 1 ]; then what+=" (cron held stopped)"; fi
fi
if [ "$DRY_RUN" -eq 1 ]; then
  echo "deploy PLAN for $what — DRY RUN: no backup, no build, no restart, no Docker or endpoint touched"
else
  echo "deploy $what — PROD, from $REPO_ROOT"
fi
if [ "$CRON_WITH_BACKEND" -eq 1 ]; then
  echo "    note: cron rebuilt with the backend: one sha for both images; /admin/status alarms on a mismatch (--backend-only opts out)"
fi
if [ "$BACKEND_ONLY" -eq 1 ]; then
  echo "    warning: --backend-only rebuilds the backend alone: backend and cron will run different code, and /admin/status alarms \"one image is stale\" once a cron pass runs after the backend starts, until the cron is rebuilt from the same commit"
fi

# ===================================== CHECKS (nothing changes) ======================================
say "local checks"

if [ -d .git ]; then
  ok "the main checkout (.git is a directory)"
else
  refuse "this is a linked worktree (its .git is a file) — deploy runs from the MAIN checkout, never a worktree (docs/OPERATIONS.md)"
fi

if [ -f .env ]; then
  ok ".env present (compose auto-loads it)"
else
  refuse "no .env at $REPO_ROOT — a recreate without it drops the containers' secrets (Anthropic key, Slack webhook, heartbeat URLs)"
fi

if ! dirty="$(git status --porcelain 2>&1)"; then
  refuse "git status failed: ${dirty##*$'\n'}"
elif [ -n "$dirty" ]; then
  refuse "the tree is dirty — a build copies what is on disk, so deploy only a clean checkout:"
  { printf '%s\n' "$dirty" | head -n 10 | sed 's/^/        /'; } >&2 || true # || true: a long list SIGPIPEs printf
else
  ok "tree clean"
fi

branch="$(git symbolic-ref --quiet --short HEAD 2>/dev/null)" || branch=""
if [ "$branch" = "main" ]; then
  ok "on main"
else
  refuse "on ${branch:-a detached HEAD}, not main — deploy from main: git checkout main && git pull --ff-only origin main"
fi

head_sha="$(git rev-parse HEAD 2>/dev/null)" || head_sha=""
remote_sha=""
if [ "$DRY_RUN" -eq 1 ]; then
  how="per git ls-remote; a dry-run fetches nothing"
  ls_out="$(git ls-remote origin refs/heads/main 2>/dev/null)" || ls_out=""
  remote_sha="${ls_out%%[[:space:]]*}"
else
  how="after git fetch origin main"
  if git fetch --quiet origin main; then
    remote_sha="$(git rev-parse origin/main 2>/dev/null)" || remote_sha=""
  fi
fi
if [ -z "$head_sha" ] || [ -z "$remote_sha" ]; then
  refuse "could not read HEAD and origin/main ($how) — cannot prove HEAD is what is merged"
elif [ "$head_sha" != "$remote_sha" ]; then
  refuse "HEAD ${head_sha:0:12} != origin/main ${remote_sha:0:12} ($how) — deploy only what is merged: if behind, git pull --ff-only origin main; if ahead, those commits are not merged"
else
  ok "HEAD == origin/main = ${head_sha:0:12} ($how)"
fi

if now_ny="$(ny_clock)"; then
  hhmm=$((10#${now_ny:11:2}${now_ny:14:2}))
  if [ "$hhmm" -ge "$WINDOW_FROM" ] && [ "$hhmm" -le "$WINDOW_TO" ]; then
    refuse "it is $now_ny — inside 22:20-22:50 America/New_York, around the 22:30 nightly pass; deploy after 22:50"
  else
    ok "outside 22:20-22:50 America/New_York (now $now_ny)"
  fi
else
  refuse "cannot read the America/New_York clock (neither TZ=America/New_York nor the EST5EDT rule gave EST/EDT) — the 22:20-22:50 window cannot be checked"
fi

PRE_STATUS=""
PRE_ALARMS=0
ENV_SHA_BEFORE=""
if [ "$DRY_RUN" -eq 1 ]; then
  say "stack checks — a dry-run touches no stack; the real run makes these READS before it changes anything:"
  echo "    would read: curl -fsS -g --connect-timeout 5 --max-time 60 $ADMIN_URLS $OPS_NOTE ($TRY_NOTE; refuse only if every address fails) | docker exec -i $BACKEND_C python -c <parse> — refuse if a pass is running (cron.status running, or unfinished_run running inside its timeout)"
  print_busy_reads
  if [ "$HOLD_CRON" -eq 1 ]; then
    echo "    would read: docker inspect --format '{{.State.Status}}' $CRON_C — refuse unless it is stopped (--hold-cron)"
  fi
elif [ "$REFUSED" -gt 0 ]; then
  say "stack checks skipped — a local check already refused"
else
  say "stack checks (read-only)"
  if read_status; then
    PRE_STATUS="$S_STATUS"
    PRE_ALARMS=${#S_ALARMS[@]}
    if [ "$S_RUNNING" = 1 ]; then
      refuse "a pass is running (cron.status=$S_STATUS) — never rebuild under a pass; wait for it to finish (/admin/status)"
    else
      ok "no pass running (cron.status=$S_STATUS · ${PRE_ALARMS} alarm(s) before the deploy) — /admin/status answered at $S_ADDR"
      print_alarms
    fi
  else
    refuse "cannot read cron.status from $S_WHERE ($S_ERR) — a running pass cannot be ruled out. If the backend is down this is a recovery, not a deploy: $RECOVERY"
  fi
  check_busy
  if [ "$HOLD_CRON" -eq 1 ]; then
    cron_up || true
    case "$LAST" in
      exited|created|dead) ok "$CRON_C is '$LAST' (held stopped by --hold-cron)" ;;
      running|restarting|paused)
        refuse "$CRON_C is '$LAST' — --hold-cron deploys with the cron held stopped; stop it first: docker compose ${PROD[*]} stop cron" ;;
      *) refuse "cannot read $CRON_C's state ('${LAST##*$'\n'}') — --hold-cron needs the cron stopped, and that cannot be confirmed" ;;
    esac
  fi
fi

if [ "$REFUSED" -gt 0 ] && [ "$DRY_RUN" -eq 0 ]; then
  echo "FAIL: refused — $REFUSED check(s) failed (the REFUSE: lines above); nothing was changed" >&2
  exit 3
fi

# ============================ ACTIONS (a dry-run prints them, changes nothing) =========================
SHA="$head_sha"

say "backup"
if [ -n "$LABEL" ]; then
  run docker compose "${PROD[@]}" exec -T backend python -m pipeline.backup --label "$LABEL" \
    || step_fail "the pre-deploy backup failed — nothing was rebuilt"
else
  echo "    skipped: --env-only without --label (an env recreate keeps every image and writes no data)"
fi

if [ "$ENV_ONLY" -eq 1 ]; then
  if [ "$DRY_RUN" -eq 0 ]; then
    ENV_SHA_BEFORE="$(image_sha "alphadeck-$ENV_SVC-1")"
  fi
  recheck_busy ""
  say "recreate $ENV_SVC with its new env (no build: it keeps its image)"
  run docker compose "${PROD[@]}" up -d --no-deps --no-build "$ENV_SVC" \
    || step_fail "the $ENV_SVC recreate failed"
else
  say "build ${SERVICES[*]} at ${SHA:0:12} (GIT_SHA from git rev-parse HEAD)"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "    would run: GIT_SHA=$SHA docker compose ${PROD[*]} build ${SERVICES[*]}"
  else
    echo "+ GIT_SHA=$SHA docker compose ${PROD[*]} build ${SERVICES[*]}"
    GIT_SHA="$SHA" docker compose "${PROD[@]}" build "${SERVICES[@]}" \
      || step_fail "the image build failed (docker compose build); no container was changed"
  fi
  recheck_busy " (the backup was taken and the new images are built, but nothing runs them yet)"
  say "recreate ${SERVICES[*]} on the images just built"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "    would run: GIT_SHA=$SHA docker compose ${PROD[*]} up -d --no-deps --no-build ${SERVICES[*]}"
  else
    echo "+ GIT_SHA=$SHA docker compose ${PROD[*]} up -d --no-deps --no-build ${SERVICES[*]}"
    GIT_SHA="$SHA" docker compose "${PROD[@]}" up -d --no-deps --no-build "${SERVICES[@]}" \
      || step_fail "the recreate failed (docker compose up)"
  fi
fi

say "frontend restart rule"
if has backend && ! has frontend; then
  echo "    backend recreated WITHOUT frontend: nginx cached the old backend IP, so every /api call 502s until it restarts"
  run docker restart "$FRONTEND_C" || step_fail "the frontend restart failed"
elif has backend; then
  echo "    not needed: the frontend was recreated with the backend (nginx re-resolved it)"
else
  echo "    not needed: the backend was not recreated"
fi

# ==================================== VERIFY (the real artifact) =====================================
recreated_cron="$RECREATES_CRON"

if [ "$DRY_RUN" -eq 1 ]; then
  say "verify (each check would poll up to ${WAIT_S}s where it waits on startup)"
  echo "    would verify: docker inspect --format '{{.State.Health.Status}}' $BACKEND_C -> healthy"
  echo "    would verify: curl -fsS -g --max-time 10 -w '\\n%{http_code}' $PROXY_URLS ($TRY_NOTE) -> 200 (the /api proxy, not just :8000)"
  for svc in backend cron; do
    if [ "$ENV_ONLY" -eq 1 ] && [ "$svc" = "$ENV_SVC" ]; then
      echo "    would verify: docker exec alphadeck-$svc-1 printenv ALPHADECK_IMAGE_SHA -> unchanged from before the recreate"
    elif [ "$HOLD_CRON" -eq 1 ] && [ "$svc" = "cron" ]; then
      echo "    would skip:   docker exec $CRON_C printenv ALPHADECK_IMAGE_SHA (held stopped by --hold-cron)"
    elif has "$svc"; then
      echo "    would verify: docker exec alphadeck-$svc-1 printenv ALPHADECK_IMAGE_SHA -> $SHA"
    else
      echo "    would show:   docker exec alphadeck-$svc-1 printenv ALPHADECK_IMAGE_SHA (not rebuilt; informational)"
    fi
  done
  if [ "$recreated_cron" -eq 1 ]; then
    echo "    would verify: docker inspect --format '{{.State.Status}}' $CRON_C -> running, and docker logs --tail 60 $CRON_C shows its boot lines"
  elif [ "$HOLD_CRON" -eq 1 ]; then
    echo "    would verify: docker inspect --format '{{.State.Status}}' $CRON_C -> NOT running (held by --hold-cron; fail if it came up), and the log tail is shown"
  else
    echo "    would verify: docker inspect --format '{{.State.Status}}' $CRON_C -> running (the log tail is shown)"
  fi
  echo "    would verify: curl -fsS -g --connect-timeout 5 --max-time 60 $ADMIN_URLS $OPS_NOTE ($TRY_NOTE) -> cron.status + cron.alarms: no new alarm, no quiet -> loud status"
  if [ "$REFUSED" -gt 0 ]; then
    echo "FAIL: dry-run — the real run would REFUSE: $REFUSED check(s) failed (the REFUSE: lines above); nothing was changed" >&2
    exit 3
  fi
  echo "OK: dry-run — every local check passed; nothing was changed (the real run reads the stack before changing anything)"
  exit 0
fi

say "verify"

if poll backend_healthy; then
  ok "$BACKEND_C is healthy"
else
  vfail "$BACKEND_C health is '${LAST}', not healthy, after ${WAIT_S}s"
fi

if poll proxy_200; then
  ok "http://${PROXY_ADDR}${PROXY_PATH} -> 200 (the /api proxy) — answered at $PROXY_ADDR"
else
  vfail "$PROXY_URLS: no 200 after ${WAIT_S}s — ${LAST} (a 502 is the stale-backend-IP trap: docker restart $FRONTEND_C)"
fi

backend_sha=""
cron_sha=""
for svc in backend cron; do
  c="alphadeck-$svc-1"
  if [ "$HOLD_CRON" -eq 1 ] && [ "$svc" = "cron" ]; then
    echo "    info: $c is held stopped by --hold-cron (not rebuilt; no sha to read)"
    continue
  fi
  got="$(image_sha "$c")"
  if [ "$svc" = "backend" ]; then backend_sha="$got"; else cron_sha="$got"; fi
  if [ "$ENV_ONLY" -eq 1 ] && [ "$svc" = "$ENV_SVC" ]; then
    if [ -z "$ENV_SHA_BEFORE" ]; then
      echo "    note: $c ALPHADECK_IMAGE_SHA=${got:-<unset>} — no sha was readable before the recreate, so 'the image was kept' cannot be checked"
    elif [ "$got" = "$ENV_SHA_BEFORE" ]; then
      ok "$c ALPHADECK_IMAGE_SHA=$got (unchanged: the env-only recreate kept the image)"
    else
      vfail "$c ALPHADECK_IMAGE_SHA=${got:-<unset>}, was $ENV_SHA_BEFORE before the env-only recreate"
    fi
  elif has "$svc"; then
    if [ "$got" = "$SHA" ]; then
      ok "$c ALPHADECK_IMAGE_SHA=$got (the sha just built)"
    else
      vfail "$c ALPHADECK_IMAGE_SHA=${got:-<unset>}, expected $SHA (the sha just built)"
    fi
  else
    echo "    info: $c ALPHADECK_IMAGE_SHA=${got:-<unset>} (not rebuilt by this deploy)"
  fi
done
if [ -n "$backend_sha" ] && [ -n "$cron_sha" ] && [ "$backend_sha" != "$cron_sha" ]; then
  echo "    note: backend and cron run different code (${backend_sha:0:12} vs ${cron_sha:0:12}) — /admin/status alarms \"one image is stale\" once a cron pass runs after the backend's start; rebuild the cron from the same commit (docs/OPERATIONS.md §What a deploy changes)"
fi

if [ "$recreated_cron" -eq 1 ]; then
  if poll cron_booted; then
    ok "$CRON_C is running and printed its boot lines"
  elif [ "$LAST" != "running" ]; then
    vfail "$CRON_C is '${LAST}', not running, after ${WAIT_S}s"
  else
    vfail "$CRON_C never printed its boot line ('daily-cron: each pass bounded at') within ${WAIT_S}s"
  fi
elif [ "$HOLD_CRON" -eq 1 ]; then
  if cron_up; then
    vfail "$CRON_C is 'running', but --hold-cron holds it stopped until the data change is done — it came up during the deploy; stop it: docker compose ${PROD[*]} stop cron"
  else
    ok "$CRON_C is stopped (held by --hold-cron)"
  fi
  CRON_LOGS="$(docker logs --tail 60 "$CRON_C" 2>&1)" || true
else
  if cron_up; then
    ok "$CRON_C is running (not recreated by this deploy)"
  else
    vfail "$CRON_C is '${LAST}', not running (not recreated by this deploy: it was down before or went down since)"
  fi
  CRON_LOGS="$(docker logs --tail 60 "$CRON_C" 2>&1)" || true
fi
echo "    cron log tail:"
{ printf '%s\n' "$CRON_LOGS" | tail -n 8 | sed 's/^/      /'; } || true

if poll read_status; then
  echo "    cron.status=$S_STATUS · ${#S_ALARMS[@]} alarm(s) (before: ${PRE_STATUS} · ${PRE_ALARMS})"
  print_alarms
  if [ "${#S_ALARMS[@]}" -gt "$PRE_ALARMS" ]; then
    vfail "cron.alarms grew from $PRE_ALARMS to ${#S_ALARMS[@]} during the deploy (the lines above)"
  elif is_quiet "$PRE_STATUS" && ! is_quiet "$S_STATUS"; then
    vfail "cron.status went $PRE_STATUS -> $S_STATUS during the deploy"
  elif ! is_quiet "$S_STATUS"; then
    ok "/admin/status reads; cron.status=$S_STATUS was already $PRE_STATUS before the deploy (not caused by it) — answered at $S_ADDR"
  else
    ok "/admin/status reads; cron.status=$S_STATUS — answered at $S_ADDR"
  fi
else
  vfail "cannot read cron.status from $S_WHERE after the deploy ($S_ERR)"
fi

if [ "$VFAILED" -gt 0 ]; then
  echo "FAIL: deployed ${SHA:0:12} ($what) but $VFAILED verification check(s) failed (the FAIL: lines above) — $RECOVERY" >&2
  exit 5
fi
echo "OK: deployed ${SHA:0:12} to prod: $what — every verification passed"
