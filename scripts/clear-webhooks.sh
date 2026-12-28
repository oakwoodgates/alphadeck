# clear-webhooks.sh: sourced by the refresh scripts (refresh-dev.sh, refresh-fork.sh, refresh-sig.sh; fork.sh
# reaches it through refresh-fork.sh). Not run on its own.
#
# A restored prod dump carries every user's Slack webhook (`user_meta.slack_webhook_url`). On a non-prod stack a
# hand `pipeline.daily`, Run daily now or the editions job would post to those real webhooks, so every refresh
# clears them on the TARGET database right after the restore and migrate, and prints how many it cleared. Behind
# the same guards it then empties the copied steward's issue log (`ops_issue`, migration 0240): prod's issue
# history must not show on a non-prod Admin page. It prints that count too.
#
# Fail-closed guards, all before the UPDATE (and the DELETE after it) runs (any one refusing fails the refresh):
#   - the target project and database must be `alphadeck_<name>`, never prod's `alphadeck`;
#   - the Postgres container the UPDATE runs in must carry the Compose project label of the target stack, read
#     from Docker itself (`com.docker.compose.project`), so a container id that resolved to prod's Postgres
#     (project `alphadeck`) is refused even if the caller's own guards were bypassed.
# Both statements run through `docker exec <that container> psql -d <target db>`: the same mechanism the script used
# to restore, so it reaches only that stack's own Postgres and volume.
#
# Usage (from a script that defines say() and fail()):
#   clear_restored_webhooks <postgres container id> <target db> <target compose project> [<pg user>]

clear_restored_webhooks() {
  local pg="$1" db="$2" project="$3" pguser="${4:-alphadeck}"
  local name_re='^alphadeck_[a-z0-9_]+$'
  [ -n "$pg" ] || fail "clear webhooks: no Postgres container given"
  # whole-string matches ([[ =~ ]]): `echo | grep` matches line by line, so a value with a newline would pass
  [[ $db =~ $name_re ]] \
    || fail "clear webhooks: target database '$db' is not alphadeck_<name> (prod's is 'alphadeck') - refusing"
  [[ $project =~ $name_re ]] \
    || fail "clear webhooks: target project '$project' is not alphadeck_<name> (prod's is 'alphadeck') - refusing"
  local label
  label="$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.project" }}' "$pg" | tr -d '\r[:space:]')" \
    || fail "clear webhooks: cannot read the Compose project of container $pg - refusing"
  [ "$label" = "$project" ] \
    || fail "clear webhooks: container $pg belongs to project '${label:-<none>}', not '$project' - refusing"

  local cleared
  cleared="$(docker exec "$pg" psql -U "$pguser" -d "$db" -v ON_ERROR_STOP=1 -tAc \
    "WITH c AS (UPDATE user_meta SET slack_webhook_url = NULL, updated_at = now() WHERE slack_webhook_url IS NOT NULL RETURNING 1) SELECT count(*) FROM c" \
    | tr -d '\r[:space:]')" || fail "clearing the restored Slack webhooks in $db failed - the stack still holds them"
  [[ $cleared =~ ^[0-9]+$ ]] \
    || fail "clearing the restored Slack webhooks in $db printed '$cleared', not a count"
  say "cleared $cleared restored Slack webhook(s) (user_meta.slack_webhook_url) in $db"

  # the copied issue log: same container, same database, same guards (all checked above). A database older than
  # migration 0240 has no such table: the DO block skips the DELETE (PL/pgSQL plans it only when it runs) and the
  # one psql call prints `none` instead of a count. -q: without it psql prints the DO block's command tag (`DO`)
  # ahead of the count, and -t does not suppress that.
  local emptied
  emptied="$(docker exec "$pg" psql -U "$pguser" -d "$db" -v ON_ERROR_STOP=1 -q -tAc \
    "DO \$q\$ DECLARE n bigint; BEGIN IF to_regclass('public.ops_issue') IS NULL THEN PERFORM set_config('alphadeck.emptied', 'none', false); ELSE WITH d AS (DELETE FROM ops_issue RETURNING 1) SELECT count(*) INTO n FROM d; PERFORM set_config('alphadeck.emptied', n::text, false); END IF; END \$q\$; SELECT current_setting('alphadeck.emptied')" \
    | tr -d '\r[:space:]')" || fail "emptying the restored issue log (ops_issue) in $db failed"
  if [ "$emptied" = "none" ]; then
    say "no issue-log table in $db"
    return 0
  fi
  [[ $emptied =~ ^[0-9]+$ ]] \
    || fail "emptying the restored issue log in $db printed '$emptied', not a count"
  say "emptied $emptied restored issue-log row(s) (ops_issue) in $db"
}
