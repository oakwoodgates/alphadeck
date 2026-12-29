# Cron sidecar: schedules, catch-up and backups

`backend/scripts/daily_cron.sh` is the scheduler: a POSIX shell loop in the compose `cron` service that fires
the nightly pass ([FEED_LOOP](FEED_LOOP.md)) after the close on every market session, runs the jobs that follow
it, and runs four background schedules. It is the machine's; the operator changes it through compose settings
and a cron deploy. The full-stack `docker compose up` starts it; the DB-only dev loop
(`infra/docker-compose.yml`), the dev override and the test suite never do. Read this doc before you change the
schedule, the wake order, the catch-up rules or backup retention. The script's own comments carry the detailed
reasons.

## Code

| Piece | Module |
|---|---|
| The loop, the boot block, the schedules | `backend/scripts/daily_cron.sh` |
| The session calendar the shell asks | `pipeline/schedule.py` (`is-session`), `domain/trading_days.py` |
| The crash page, sent with no database | `notify/page.py` |
| Snapshots and retention | `pipeline/backup.py`; the Admin button's job: `pipeline/backup_job.py` |
| The service, its env and its bind mounts | `docker-compose.yml` (`cron`) |

## How it works

### Schedules

| Schedule | Fires | Command | Off switch |
|---|---|---|---|
| Nightly | `RUN_AT` in the market TZ on each session | `pipeline.daily --run-kind cron --late-ok --asof <target>`, then the wake order below | None; scale the service to zero |
| Onboarding | `ONBOARD_EVERY_S` after the previous run ends | `pipeline.onboarding --run-kind cron` ([INGEST](INGEST.md), cold names) | `ONBOARD_EVERY_S=0` |
| Company-list refresh | Weekly, `MASTER_REFRESH_DOW` at `MASTER_REFRESH_AT` | `pipeline.populate_master --live --apply --run-kind cron` ([DATA_SOURCES](DATA_SOURCES.md), the company list) | `MASTER_REFRESH=0` |
| Term mentions | Weekly, `TERM_MENTIONS_DOW` at `TERM_MENTIONS_AT`, after the company-list refresh | `pipeline.term_mentions --weekly --apply --run-kind cron` (the module docstring; [narrative-adoption](dashboards/narrative-adoption.md)) | `TERM_MENTIONS=0` |
| Vendor share sweep | Weekly, `VENDOR_SHARE_CHECK_DOW` at `VENDOR_SHARE_CHECK_AT` (Saturday 12:00), after the term-mentions count | `pipeline.vendor_share_check --apply` ([VENDOR_SHARE_CHECK](VENDOR_SHARE_CHECK.md)) | `VENDOR_SHARE_CHECK=0` |

The four background schedules start after the boot block, so a boot catch-up never shares the box with them,
and the nightly loop never waits for them. Each job refuses inside the nightly window and yields to a running
pass on its own (the first three also when they cannot read whether one is running); the loop only fires it, bounds it with `timeout` and logs its exit. A company-list or
term-mentions run that succeeds is followed by the dashboard cache warm-up (`warm_dashboards` for the last
expected night). A company-list or term-mentions run refused with exit 75 is retried hourly a few times, then waits for the next week. The
term-mentions count is a no-op until someone runs its first backfill by hand.

The vendor share sweep reads Massive.com about once every 13 seconds, so every company (about 1,700) takes about
6 hours; each run is bounded at 8 hours, which ends before the nightly window opens. It takes no lock, refuses
inside the nightly window and checks the window again before every read. It has no retry and no run at boot: a
run that is refused (exit 75), stops after three failed reads in a row (exit 1), fails or times out is one log line and
waits for the next week. Why: a second run on a later market day would read every company again. The readings
it stored are kept. `scripts/deploy.sh` refuses to recreate the cron while the sweep runs, checking twice
([OPERATIONS](OPERATIONS.md), "The deploy script"). A run ends with the filing search for the counts that differ
([VENDOR_SHARE_CHECK](VENDOR_SHARE_CHECK.md), "When it runs"), which never changes the exit code. It records no run kind. Like every job here it writes a step status file
(`note_step vendor_share_check`), so Admin's Issues tab shows a failure or a run more than nine days old as open
and a refusal as a fact ([ADMIN](ADMIN.md), "Issues"). Its record is the readings and the CSV it writes under
`data/vendor_share_check`.

### The nightly wake order

On a session, or a wake whose catch-up covered a session:

1. Wait for the database, then the scheduled pass (`run_pass`, bounded by `RUN_TIMEOUT_S`), with the heartbeat
   start ping before it. It always fires, even when someone ran that night by hand, and re-versions.
2. On a non-zero exit, one retry `RETRY_DELAY_S` later as `--catch-up`; if it fails too, the shell pages. Exit 3
   (a newly partial night; a thesis missing again from the night before exits 0) is recorded: the heartbeat
   pings, nothing pages, and one `--catch-up --retry-partial` `RETRY_DELAY_S` later records the missing theses
   ([FEED_LOOP](FEED_LOOP.md), "Missed and late nights", says what it re-does). Steps 4 to 9 then start that
   much later: the delay plus the retry's run time. Exit 4 (not a session by Python's calendar) records
   nothing: no ping, no retry, and steps 4 to 9 are skipped unless the shell's calendar listed a catch-up day.
3. Catch-ups for every session strictly after the target up to the last expected night when the run finished.
4. One database snapshot (`pipeline.backup`), unconditional.
5. The editions nightly (`editions.run nightly --apply`, bounded by `EDITIONS_TIMEOUT_S`; owner:
   [EDITIONS](EDITIONS.md)).
6. The housekeeping prune: expired sign-in rows and old issue-log rows (`db.housekeeping --prune`; the cuts:
   [AUTH](AUTH.md), "Housekeeping").
7. The dashboards' change-log prune (`db.change_stamp --prune`).
8. The dashboard cache warm-up (`pipeline.warm_dashboards --night <last expected night>`; owner:
   [DASHBOARDS](DASHBOARDS.md) rule 7).
9. The share-count audit (`pipeline.share_audit`, bounded by `SHARE_AUDIT_TIMEOUT_S`; owner:
   [VALUE_FLAGS](VALUE_FLAGS.md#audit-findings)): every share count shown, checked from the EDGAR cache alone,
   report only, stored for Admin (`data/share_audit/latest.json`). Exit 75 (a pass holds the call-of-record lock;
   a lock it cannot read does not stop it) is a refusal; exit 1 (a crash, or the live-fetch backstop: its client cannot
   fetch, so a cache miss is listed as could not be checked) a failure; neither stores anything. The pass before it
   caches the filings stewards cited that the audit could not read ([FEED_LOOP](FEED_LOOP.md), leg j).

Steps 4 to 9 are fail-open: a failure is logged (a failed backup also pages) and the loop goes on. They sit in
this scheduling layer and never inside `run_daily_pass`, so "Run daily now" from Admin never dumps, cuts pages,
warms caches or audits, and nothing about them can cost the call of record. The warm-up is the last step that moves
a dashboard's cache, so the cache it fills is the one the morning visit reads; the audit after it writes no row.

### Getting the right night

- **Sessions come from Python.** `is_session` asks `python -m pipeline.schedule is-session D`, the one calendar
  the call path and Admin use. If that check fails for any other reason it logs one loud line and falls back to
  Monday to Friday, so a broken check can never stop the nightly; at worst it fires on a holiday.
- **The target is fixed at schedule time.** The as-of is computed before the wait and passed as `--asof`; it is
  never re-read after waking, so a late wake still records the intended night. `--late-ok` lets the pass accept
  a target that a long suspend made late.
- **Waits are sliced.** `wait_until` sleeps at most `SLICE_S` at a time and re-reads the wall clock. Why: on
  Docker Desktop with WSL2 the VM's monotonic clock stops while the host sleeps, so one long `sleep` overshoots by
  the whole suspend.
- **Three catch-ups, each a `--catch-up` pass** (a no-op when the night already has a live pass;
  [FEED_LOOP](FEED_LOOP.md), "Missed and late nights"):
  - at boot, one pass for the last expected night, so a host that was off at `RUN_AT` records it when it comes
    back;
  - after the boot block, the nights that became expected while it ran;
  - after each scheduled run, the sessions a long sleep skipped, walking forward from the target.

  None of them reaches an older night: a deploy never silently backfills history. Older holes are the
  operator's, with `pipeline.backfill`.
- The shell's `date` runs in the container TZ, which compose sets from `ALPHADECK_MARKET_TZ`, the same zone
  `market_today()` reads. Keep the two in step.

### Failure handling

| Failure | What the shell does |
|---|---|
| `RUN_AT` is not a valid `HH:MM` (hours 00 to 23, minutes 00 to 59) or `date` cannot parse it | At boot: one loud line, one page, then 22:30, exported as `ALPHADECK_CRON_AT` too so every pass reads the same time; never an exit, which would crash-loop the container. Admin's Nightly issues says so while the setting stays bad |
| `date` cannot compute the next run in the loop | One log line, one slice of sleep, then it computes again; never a pass with an empty as-of |
| Database not up at boot or at `RUN_AT` | Polls a cheap connect for up to `DB_WAIT_S`, then fires anyway |
| Pass exits non-zero (the night has no record) | One retry after `RETRY_DELAY_S`, as `--catch-up` |
| Pass exits 75 (it did not run: another pass held the call-of-record lock) | The same one retry, a no-op when the other pass recorded the night. If the retry cannot run either, a page headed DID NOT RUN says the lock was held and the night may have no record; it reads FAILED only when one of the two did fail. A catch-up night has no retry, so its 75 sends that page at once |
| Pass exits 4 (not a session by Python's calendar: the shell's check fell back to Mon to Fri) | One log line; no ping, no retry, no page; Admin's Nightly issues shows it for seven days |
| Pass exits 3 (newly partial: some theses recorded, some did not) | The heartbeat pings and nothing pages. The scheduled run and the boot catch-up get one `--catch-up --retry-partial --late-ok` after `RETRY_DELAY_S`; its failure or another 3 is one log line and the shell does not page; the retry pass sends its own health page if theses are still missing. A retry or a late-wake catch-up that exits 3 pings and is not retried |
| Pass hangs | `timeout` stops it at `RUN_TIMEOUT_S` (exit 124; 137 for a kill), which flows into the same retry |
| Retry, boot catch-up retry, or a catch-up night fails; a backup fails | `python -m notify.page`: no database, never raises, sends through the env notifier, names a date and an exit code, never a thesis; `--not-run` heads it DID NOT RUN. Its own exit code says whether Slack got it (0 also when no webhook is set) and goes in the `failure_page` status file, which a later delivered page does not overwrite; Admin's Issues tab shows a lost one for seven days |
| The whole box is down | Only the external heartbeat can tell |
| A background job or post-pass step fails | One log line; the loop goes on |

The heartbeat is the shell's, never the app's. After a pass exits 0 or 3 for the night that is the last expected
night at that moment, the shell sends one GET to `HEARTBEAT_URL`; a pass that landed an older night holds the
ping until the newest night lands. It pings `HEARTBEAT_URL/start` before the scheduled run, and
`HEARTBEAT_BACKUP_URL` after each successful backup. Both are optional; unset is silent. A ping URL is a
credential: the shell never logs it and its boot line says only on or off. The external service's schedule
lives outside the repo.

The image sets `PYTHONUNBUFFERED=1` and compose caps the service's log, so output lands as it happens.

No log line carries a webhook URL (a credential). `python -m notify.page` runs the root logger at INFO, where
`httpx` would log each request's full URL, so `notify/logsafe.py` holds `httpx` and `httpcore` at WARNING and
redacts webhook-shaped URLs in every log record as it is created (the record factory), so the redaction holds
whatever handler emits the line, uvicorn's included; the backend and the stdio MCP server call it too. A webhook
that an earlier log already holds is rotated by the operator.

### Backups

- **Nightly:** one unconditional `pipeline.backup` per wake that ran a night, after the pass and its catch-ups.
  Unconditional because its job is to capture the run that just finished, which no earlier dump holds.
- **At boot:** `pipeline.backup --if-older-than-h BACKUP_MAX_AGE_H`, after the boot catch-up. It dumps only when
  the newest COMPLETE snapshot, labeled or not, is that old, so a crash-looping container dumps about once a day
  and a deploy's own labeled dump spares the boot a second one. When the boot recorded a night it dumps
  ungated: the boot pass exited 0 or 3 and the newest file name in the run artifacts directory (`CRON_RUNS_DIR`,
  `data/cron_runs`) changed across the boot block. A real pass writes an artifact there; a no-op catch-up
  writes none. Complete means non-empty, carrying `pg_dump`'s
  completion trailer in its tail, and at least half the median size of the three complete dumps before it; a file
  that fails any test leaves the gate due, and a `.tmp` never counts. `pipeline.backup --newest` prints the newest
  complete snapshot, and a failed backup's page appends that line (or says "NO complete snapshot"). The nightly
  call stays ungated. The Admin age alarm (`backup_stale_hours`) reads the same rule: the newest complete
  snapshot, labeled or not, and it names a newer incomplete file.
- **Format:** a plain-SQL `pg_dump --no-owner` with no DROP statements, written atomically to `data/backups`
  (`/data/backups` in the container; the same host directory is bound on `backend` and `cron`, so it can be
  copied off the box). It replays only into an empty database. The password reaches `pg_dump` through its
  environment only, and every backup error message is redacted.
- **Staged, then published:** `pg_dump` writes to `/data/backups_staging` on the Linux-side `appdata` volume, never
  straight through the Windows bind mount, where a 2 GB write failed with ENOMEM on a VM low on free memory. The
  finished dump is copied to `/data/backups`; an ENOMEM write is retried up to four times (5, 15, 30 and 60 s),
  and the copy is checked by size and tail before it is renamed into place. A copy that still fails keeps the
  dump in staging and fails the backup: the page and `--newest` name the kept file, and the age alarm keeps
  counting, because the host has no new dump. Staged leftovers older than a day go after the next good publish.
- **Retention** (after a successful dump only; a failed dump never prunes): the newest `backup_keep` unlabeled
  snapshots stay. A labeled snapshot is deleted only when it is both older than `backup_labeled_max_age_days`
  and outside the newest `backup_labeled_keep` labeled ones. `python -m pipeline.backup --prune-dry-run` lists
  what the next prune would delete and removes nothing.
- **Restore** is CLI-only, destructive and human-gated: the `backup-restore` skill.

## Contracts

- Every invocation of a job that records a run kind passes `--run-kind cron` (the vendor share sweep records
  none), and only this script may: the CLI defaults to `manual`, and a
  flag is the one thing that tells the nightly record from a hand run of the same command. Never turn it into
  an env var, or a `docker exec` into this container would stamp `cron` falsely.
- The shell reads only the exit code of `pipeline.daily`: 0 means the night has a record, 3 a new partial
  record worth one retry of the missing theses, 4 not a session (nothing recorded, nothing to retry), anything
  else a miss worth one retry ([FEED_LOOP](FEED_LOOP.md), "CLI
  and exit codes"). `timeout` adds 124 for a stopped pass and 137 for a killed one.
- A heartbeat ping means "the last expected night is recorded", never "a pass ran".
- The background jobs own their rules (the window, the yield, their locks); the loop only fires them.

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| The sidecar's schedules | Machine | The compose `cron` service |
| Changing a schedule or a setting | The operator | Compose env and a cron deploy (`scripts/deploy.sh`) |
| "Back up now": `POST /admin/backup`, `GET /admin/backup/jobs/{job_id}`; `GET /admin/backups` | Steward | `require_super_admin` on the admin router (`app/main.py`); `tests/app/test_auth_gate.py` |
| `python -m pipeline.backup` (`--label`, `--prune-dry-run`, `--if-older-than-h`, `--newest`) | The operator | Shell access |
| Restore | The operator, by hand | No route exists |

## Settings

Script defaults are in `daily_cron.sh`; the compose names are in `docker-compose.yml` under `cron`.

| Script variable | Compose variable | Passed by compose? |
|---|---|---|
| `RUN_AT`, `TZ` | `ALPHADECK_CRON_AT`, `ALPHADECK_MARKET_TZ` | Yes |
| `RETRY_DELAY_S`, `DB_WAIT_S`, `RUN_TIMEOUT_S` | `ALPHADECK_CRON_RETRY_DELAY_S`, `ALPHADECK_CRON_DB_WAIT_S`, `ALPHADECK_CRON_RUN_TIMEOUT_S` | Yes |
| `HEARTBEAT_URL`, `HEARTBEAT_BACKUP_URL` | Same names | Yes |
| `ONBOARD_EVERY_S`, `ONBOARD_TIMEOUT_S` | `ALPHADECK_ONBOARD_EVERY_S` (the backend too, for the Issues tab), `ALPHADECK_ONBOARD_TIMEOUT_S` | Yes |
| `EDITIONS_NIGHTLY`, `EDITIONS_TIMEOUT_S` | `ALPHADECK_EDITIONS_NIGHTLY`, `ALPHADECK_EDITIONS_TIMEOUT_S` | Yes |
| `ALPHADECK_WARM_DASHBOARDS`, `WARM_DASHBOARDS_TIMEOUT_S` | `ALPHADECK_WARM_DASHBOARDS`, `ALPHADECK_WARM_DASHBOARDS_TIMEOUT_S` | Yes |
| `MASTER_REFRESH`, `_DOW`, `_AT`, `_TIMEOUT_S`; the same four for `TERM_MENTIONS` | The `ALPHADECK_`-prefixed names | Yes |
| `VENDOR_SHARE_CHECK`, `_DOW`, `_AT`, `_TIMEOUT_S` | The `ALPHADECK_`-prefixed names | Yes |
| `SHARE_AUDIT` (0 = off), `SHARE_AUDIT_TIMEOUT_S` (3600) | `ALPHADECK_SHARE_AUDIT`, `ALPHADECK_SHARE_AUDIT_TIMEOUT_S` | Yes |
| `SLICE_S`, `DB_POLL_S`, `BACKUP_MAX_AGE_H`, `CRON_RUNS_DIR`; `_RETRY_S` and `_RETRIES` of the company-list and term-mentions jobs | None | No (script defaults) |
| `backup_keep`, `backup_labeled_keep`, `backup_labeled_max_age_days` | `ALPHADECK_BACKUP_KEEP`, `ALPHADECK_BACKUP_LABELED_*` | No (`domain/settings.py`) |

The editions nightly is on in prod.

## Known limits

- One retry per night. A night whose retry also fails pages and stays a hole until someone acts; a partial
  night whose retry is partial again keeps its missing theses until the next pass.
- A multi-night outage catches up only the last expected night at boot; older holes need `pipeline.backfill`.
- The external heartbeat expects a ping on weekdays; on a market holiday no pass runs, so it alerts unless its
  schedule knows the holiday.
- A suspend that spans `RUN_AT` still fires late, within one slice of waking.

## Related

[FEED_LOOP](FEED_LOOP.md), [FEED_MONITORS](FEED_MONITORS.md), [INGEST](INGEST.md), [ADMIN](ADMIN.md),
[OPERATIONS](OPERATIONS.md), [VENDOR_SHARE_CHECK](VENDOR_SHARE_CHECK.md). Restore: the `backup-restore` skill. Health checks: the `cron-health` skill.
