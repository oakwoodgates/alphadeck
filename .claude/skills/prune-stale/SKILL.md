---
name: prune-stale
description: >-
  Use when asked to prune stale worktrees, branches or test databases, or to tidy the repo. Surveys read-only
  first, then removes merged and superseded ones; the real databases are never dropped.
---

<!-- Generated from .agents/skills/prune-stale/SKILL.md by scripts/sync_agents.py; do not edit by hand. -->

# Prune stale worktrees, branches and test databases

Agent builds and old sessions leave worktrees, branches and per-worktree test databases behind. Survey first
(read-only), then remove. The one irreversible step is `DROP DATABASE`. A dispatched [janitor] follows this skill
under its role file's narrower rules: it removes only what is provably safe, and a worktree only when the brief
names it, and hands back the rest.

## Guardrails

- Drop only test databases: `alphadeck_test_` plus 8 hex characters and an optional `_gw<N>` (`db/testdb.py`).
  Never drop `alphadeck`, `alphadeck_dev`, `alphadeck_sig` or a fork's `alphadeck_<name>`. Why the exact pattern:
  `scripts/fork.sh` now refuses names starting with `test`, but a fork made before that guard (say `testbed`)
  owns a real database `alphadeck_testbed` that `LIKE 'alphadeck_test%'` also matches. `alphadeck_test_maint` on the
  tests' own server matches it too, and is never dropped.
- Plain `DROP DATABASE`, never `WITH (FORCE)`; check `pg_stat_activity` first. A database in use belongs to a
  live run.
- Keep the live worktrees' databases: compute their names before dropping.
- Never remove the worktree you run in or the main checkout, never delete a checked-out branch, never `--force` a
  worktree removal.
- A `fork-<name>` or sig worktree with a live stack: tear the stack down first (the `fork` skill,
  `scripts/fork.sh destroy --yes`), or its containers and volumes stay behind.
- Merged means an ancestor of `origin/main`. A branch that is only inside an open integration branch is not
  merged yet.

## Steps

Survey, read-only:

1. `git fetch origin --prune`, then `git worktree list` and `git branch -vv`.
2. Per branch: `git merge-base --is-ancestor <branch> origin/main && echo MERGED`. An unmerged one may be
   superseded (a re-cut branch) or stale: read its commits before deleting.
3. Per running Postgres container. The tests' own server (`alphadeck-test-postgres`, `scripts/test-db.sh`) holds
   the live ones; prod's can still hold old ones, and so can dev, sig and a fork:
   ```
   for c in $(docker ps --filter name=postgres --format '{{.Names}}'); do u=alphadeck; [ "$c" = alphadeck-test-postgres ] && u=alphadeck_test; echo "$c"; docker exec "$c" psql -U "$u" -d postgres -tAc "SELECT datname FROM pg_database WHERE datname LIKE 'alphadeck_test%'"; done
   ```

Remove:

4. Test databases. A live name is `alphadeck_test_` plus the first 8 hex characters of the sha1 of that worktree's
   `git rev-parse --show-toplevel` output, with `_gw<N>` suffixes (or an `ALPHADECK_TEST_DB` pin):
   `printf %s "$(git -C <worktree> rev-parse --show-toplevel)" | sha1sum | cut -c1-8`. `db/testdb.py` hashes the
   `backend/` path instead when git cannot run; `resolve_test_db_name()` in that worktree's venv prints the exact
   name and opens no connection. Then:
   - Drop the other names that fit the pattern:
     `docker exec alphadeck-test-postgres psql -U alphadeck_test -d postgres -c 'DROP DATABASE "<name>"'` (a stack's
     container takes `-U alphadeck`).
   - **Never drop `alphadeck_test_maint`:** it is the tests' server's maintenance database, and the suite creates
     every other one from it.
   - A feature-named leftover from an old pin (`alphadeck_test_<word>`) is the operator's call.
   - The operator can run `python -m db.drop_test_dbs --dry-run`, then without the flag, for the tests' server. It
     drops every idle database that fits the pattern, live worktrees' included (recreated on their next run), skips
     any in use and lists any other `alphadeck_test...` name as left alone.
   - `--prod-server` does the same on prod's server and exists only to clear the databases made there before the
     tests had their own. A worktree on an older commit still makes them there, so wait until every live branch has
     main.
5. Worktrees:
   - First `git -C <path> status --porcelain --ignored`. The removal deletes gitignored files without asking, so
     a `!!` line that is not a build or cache folder (a note, a data file) may be the only copy: move it out or
     ask before going on.
   - `git worktree remove <path>` (needs a clean tree), then `git worktree prune -v`. A permission prompt on it
     goes to the operator.
   - On Windows a "filename too long" error can stop the file deletion while git still deregisters the worktree.
     Nothing in the folder left behind is the only copy: its tracked files are in git, and the first check read
     its ignored ones. Delete it with a call that takes long paths:
     ```
     python -c 'import shutil, sys; shutil.rmtree("\\\\?\\" + sys.argv[1])' '<absolute Windows path of the folder>'
     ```
6. Branches: `git branch -d` for merged ones, `git branch -D` for superseded ones once read. Merged leftovers on
   the remote: `git push origin --delete <branch>`. The main checkout's `main` trails `origin/main` until the
   operator pulls, so there `git branch -d` refuses a branch that is merged only into `origin/main`. Have git
   check against `origin/main` instead, and never reach for `-D`:
   `git branch --set-upstream-to=origin/main <branch>`, then `git branch -d <branch>`.

## Checks

- `git worktree list` shows only live worktrees; `git branch` shows `main` and live feature branches.
- The database survey lists only live names, and every database dropped matched the pattern.

## Stop and ask when

- A branch is unmerged and not clearly superseded.
- A worktree has uncommitted changes or a running stack, or a prompt asks for `--force`.
- A database has active connections or its name does not fit the pattern.

## Model

[OPERATIONS], "Forks" and "The stacks".

[janitor]: ../../agents/janitor.md
[OPERATIONS]: ../../../docs/OPERATIONS.md
