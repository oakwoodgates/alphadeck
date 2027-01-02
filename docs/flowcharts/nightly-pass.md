# Nightly pass flowchart

> **Verified against code, 2027-01-02.** The 59 backend files this chart cites are unchanged since that check (docstrings, comments and whitespace aside).

What one night does, in order, traced from the code: what starts it (the cron sidecar, `backend/scripts/daily_cron.sh`, with its retry and catch-ups), the CLI's guards, the call-of-record lock and the run artifact, every step of `run_daily_pass` in the order it runs, what the sidecar runs after the pass and on its other schedules, and where the operator sees each failure. A step that has its own chart links there instead of repeating it.

Everything after the per-thesis loop is fail-open: a monitor, the self-audit, a late step or a post-pass step that fails leaves a status on the artifact, a status file, a page or a log line, and never the call of record. Read this beside the interactive chart, [nightly-pass.html](./nightly-pass.html), and the owning docs (`docs/FEED_LOOP.md`, `docs/CRON_SIDECAR.md`, `docs/FEED_MONITORS.md`).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [nightly-pass.html](./nightly-pass.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

The cron sidecar fires `python -m pipeline.daily` at `RUN_AT` on every market session, for a target night fixed before it sleeps. The CLI refuses a past or non-session as-of, the catch-up guard skips a night that already ran, and the call-of-record lock lets one pass run at a time. The pass writes a `running` start artifact, refreshes the shared inputs, walks every thesis (refresh, gate, assemble, record, push), runs the monitors and the self-audit, finishes the artifact, sends the health page, then runs the late steps and exits 0, 1 or 3. The sidecar reads that exit (one retry, one partial retry, a page), catches up skipped nights, then backs up, cuts the editions page, prunes, warms the dashboards and audits share counts. Four background schedules run beside it.

- `calls` rows (append-only, one per changed card), pushes to each card's workspace, the newly-armed digest.
- The run artifact `data/cron_runs/<started-at>.json` (running, then finished or crashed, with the late steps' blocks added).
- Pages (health, crash, the shell's failure page), status files in `data/cron_steps`, the nightly backup, the editions page, the warm dashboards cache, the share-count audit.
- Fires: `RUN_AT` (`ALPHADECK_CRON_AT`) in the market zone, sessions only; the target night is fixed before the wait
- Bound: One pass under `timeout RUN_TIMEOUT_S`; the late steps check the same bound
- Exit codes: 0 recorded · 1 no record · 2 refused · 3 newly partial · 4 not a session · 75 lock held
- Fail-open: Everything after the per-thesis loop, and every sidecar step after the pass
- Invariants: #1 No lookahead, #3 Deterministic triggers, #5 Advisory only, #6 Explainability, #7 Inverse loudness, #9 Recall is sacred, #12 Two tenant scopes

## Path

- **1. What starts a night** (scripts/daily_cron.sh · app/routers/admin.py · pipeline/bounded_pass.py)
  - `BOOT` Sidecar Boot: Every start of the `cron` service runs the boot block once: it checks `RUN_AT`, catches up the last expected night, takes the boot backup, then starts the background schedules and the nightly loop.
  - `LOOP` Nightly Loop at RUN_AT: The loop computes the next `RUN_AT` in the container's zone (the market's), fixes the target as-of at that moment, and waits in slices.
  - `ADMIN` Admin Run Daily Now: A steward's button runs the same `run_daily_pass` in a spawned child process, as run kind `manual`, bounded by `Settings.cron_run_timeout_s`.
  - `HAND` Hand-run CLI: The operator can run the same CLI, which stamps `run_kind=manual` by default so a hand run never passes as the nightly record.
  - `DBWAIT` Wait for the Database: Before the boot catch-up and before each scheduled run, the shell probes Postgres with a 5-second connect and polls for up to `DB_WAIT_S`.
  - `SESS` Is the Target a Session?: The shell asks Python's one calendar, Monday to Friday minus the NYSE's full-day closures, whether the target night is a session.
- **2. The CLI's guards, the lock and the start artifact** (pipeline/daily.py::main · pipeline/run_lock.py · pipeline/cron_run_log.py)
  - `CLI` Parse and Refuse: Before anything runs, `main` refuses a hand-typed past as-of and a non-session as-of.
  - `GUARD` Catch-up Guard: On `--catch-up` only: a no-op (exit 0) when the night already has a finished live pass that started at or after its `RUN_AT` and recorded for some thesis.
  - `LOCK` Call-of-record Lock: A Postgres session advisory lock, (ADK, 1), held on its own autocommit connection, so a killed pass releases it.
  - `START` Start Artifact: `run_daily_pass` stamps `started_at`, starts the timings meter and writes `data/cron_runs/<started-at>.json` with status `running` and the run identity.
  - `NOOP` Refused or No-op: A refusal (2), a non-session sidecar run (4), a catch-up no-op (0) or a held lock (75): no artifact, no call row, no page.
  - `CRASH` Crash Page and Marker: Any exception escaping the pass, except the lock refusal, sends one health page naming the crash and re-marks the start artifact `crashed`, then re-raises.
- **3. Before the loop (run_daily_pass)** (pipeline/daily.py::_run_daily_pass_locked · insider_amendment_scan · detect_splits · tape_crosscheck · ingest_benchmarks)
  - `BENCH` Benchmark Tape: A forced re-pull of the SPY and IWM bars on its own connection, before the loop so every read of tonight sees them, and after the grouped day so a close Yahoo lacks is filled from it.
  - `BASE` Baselines from Earlier Artifacts: One lazy, newest-first view of the earlier run artifacts serves every baseline this pass diffs against.
  - `AMEND` Form 4/A Sweep: Applies every Form 4/A that resolves to a definite original and still has no decision, so tonight's calls read the applied state.
  - `SPLITS` Split Detection Start: The pass's one Massive.com split-reference request; each company is then checked inside its own ingest, after its 8-K leg and before its price leg.
  - `GROUPED` Tonight's Grouped Day: Tonight's grouped raw bars, fetched once for the tape cross-check, the stale-row evidence and the price gap fill, the benchmarks' included.
  - `GAPSRC` Gap Fill Context: Builds the price gap fill's source once: tonight's session reads the grouped day, the previous one its re-read file, an older one costs one range read per name, capped a night.
- **4. The per-thesis loop** (pipeline/daily.py::run_daily · ingest_thesis · call_for_thesis · calls_repo · push_policy)
  - `SETUP` Loop Setup: Checks the data tenant, reads what the loop needs once, and lists every thesis in every workspace (archived ones excluded).
  - `SKIP` On-time Row Already Stands?: On a catch-up, a thesis that already holds an on-time call of record for the night (recorded from `RUN_AT` to the next EDGAR open, not reconstructed) is skipped whole; one whose only row is a daytime, late or reconstructed one runs again.
  - `INGEST` Refresh the Thesis's Facts: A fresh recurring-TTL EDGAR client per thesis, then `ingest_thesis` with `force_refresh`: per company the filing legs, split detection and the price leg.
  - `FUND` Fundamentals Refresh: After this thesis's ingest re-pulled tonight's submissions indexes, its members' filing-gated companyfacts refresh runs, one pull per company per pass.
  - `STALE` Feed Recency: Judges each name's newest stored price bar and fund-shares sample against the as-of.
  - `GATE` Recording Gate: No call is assembled when the ingest raised, every name errored, or the pass is `--no-live`.
  - `CALL` Assemble and Record: Assembles the card without writing, reads the latest call of record at or before the as-of to judge a move, then appends with `record_if_changed` and commits.
  - `PUSH` Push the Move: Once the record is committed, the move goes to the card's own workspace destinations under the push policy.
  - `WITHHELD` Withheld: No Record: The thesis joins the results with its reason and no call step.
  - `DIGEST` Newly-armed Digest: After the last thesis, one quiet digest per workspace when a name newly armed or a name is no longer armed, unannounced.
- **5. After the loop: the monitors (each fail-open, before the artifact)** (split_basis · missing_closes · tape_crosscheck · massive_evidence · split_jumps · rename_probe · successor_cik · insider_*_scan)
  - `DIFFS` Stale, Failing and Skipped Diffs: Prints the fundamentals and filing-index lines, then diffs tonight's stale feeds, failing (name, leg) pairs and skipped filings against earlier artifacts.
  - `SPLITSCAN` Split-basis Scan: One windowed read of the basket union's stored tapes for a mixed split basis.
  - `CALLOFF` Split Call-offs: Matches the filings tonight's split detection read with call-off wording against the split list.
  - `MISSING` Missing Closes: Every live basket company with no close for tonight's session, and the previous pass's missing closes re-checked.
  - `XCHECK` Tape Cross-check: What Yahoo answered for tonight against Massive.com's raw bars, and each stale price row whose symbol traded tonight.
  - `MREF` Stale-row Reference Reads: Each open stale price row carries what Massive.com says of its symbol: listed, active, type, delisted date.
  - `JUMPS` Unlisted Split-shaped Jumps: A split-shaped jump the split-night hold released that no source listed.
  - `RENAME` Rename Probe: For each stopped tape marked renamed, and each never-priced name, one vendor fetch per EDGAR-listed candidate, spliced against the stored tape.
  - `ADOPT` Pinned Rename Auto-adopt: A rename the company-list refresh pinned to its old ticker is adopted onto SEC's new ticker when the probe verifies it under the strict rule.
  - `SUCC` Successor-CIK Scan: A stored CIK whose submissions list no tickers while SEC maps our symbol to another CIK: the company now files under a successor.
  - `AMSCAN` Form 4/A Inventory: Every stored Form 4/A owed the steward's decision, diffed so a new one pages once.
  - `HOLDS` Held Insider Rows: Every insider row held because its transaction date cannot be true, diffed so a new one pages once.
- **6. Self-audit, the run artifact and the health page** (pipeline/self_audit.py · pipeline/cron_run_log.py · pipeline/daily.py::assess_health)
  - `AUDIT` Self-audit: After the loop committed, the pass checks its own work through a read-only connection.
  - `COVER` Coverage and Fundamentals: The per-company EDGAR freshness over the theses processed, and the fundamentals refresh judged against earlier artifacts.
  - `ART` Run Artifact Finished: Finalizes this pass's start artifact as `finished` with every thesis's result, the monitors, the audit, the run identity and the timings.
  - `HEALTH` Health Page: One page when the night is frozen, withheld or errored, a benchmark failed, or a monitor found something new.
- **7. Late steps (passengers), then the exit code** (radar/ · pipeline/audit_submissions.py · nightly_extraction.py · vendor_share_evidence.py · daily.py::main)
  - `SHELL` SPAC Shell Sweep: Facts-only blank-check enrichment, before the SPAC radar so tonight's radar sees freshly enriched shells.
  - `SPAC` SPAC Radar: Scans the SEC daily indexes of the last three market sessions for SPAC events.
  - `FRADAR` Fund Launch Radar: The same shape over fund launches, the last three market sessions.
  - `AUDSUB` The Audit's Missing Filings: Caches the complete submission of each filing a steward cited that the share-count audit cannot read from the cache, capped a night.
  - `EXTRACT` Platform-value Extraction, Then the First-load Retry: Background extraction of platform values (share counts, cash and burn) within what is left of the pass's time bound, then a bounded retry of first loads that failed or never finished.
  - `PASS` Passenger Failures: Each late leg that raised or reported per-item errors goes on the artifact as `passenger_failures`.
  - `VSE` Vendor Share Evidence: The pass's last step reads Massive.com's share count for companies in the steward's share-count queue with no fresh reading.
  - `EXIT` Report and Exit: Prints the per-thesis report, the monitors' lines and the skipped-filing lines, then picks the exit code the sidecar reads.
- **8. What the sidecar runs after the pass** (scripts/daily_cron.sh · pipeline/backup.py · editions/nightly.py · db/housekeeping.py · pipeline/warm_dashboards.py · pipeline/share_audit.py)
  - `RETRY` Read the Exit: 0: the heartbeat pings when this is the last expected night. 3: it pings and pages nothing (the pass's own health page already counted the withheld and errored theses), then one `--catch-up --retry-partial --late-ok` after `RETRY_DELAY_S` (default 1200 s).
  - `CATCH` Late-wake Catch-ups: Each session after the target up to the last expected night, read when the run finished, gets its own `--catch-up` pass.
  - `BACKUP` Nightly Database Snapshot: Once per wake that ran a night, or whose catch-up covered a session: an unconditional dump to `data/backups`.
  - `EDITIONS` Editions Nightly Page: The Scoreboard editions' nightly page and catch-up, run only when the newest artifact is a finished nightly pass.
  - `PAGE` Failure Page: Sent by the shell when no pass lived to say so: a run and its retry both failed or never started (another pass held the run lock), or a catch-up night did.
  - `SIGNIN` Sign-in and Issue-log Prune: Deletes expired sign-in rows and old issue-log rows.
  - `CLOG` Change-log Prune: Deletes `security_change` rows older than 24 hours so the dashboards' cache fingerprint stays small.
  - `WARM` Dashboard Warm-up: GETs each heavy dashboard's default view once per workspace from the running API for the last expected night, so the morning visit is a cache hit.
  - `SAUDIT` Share-count Audit: Last: re-reads every share count shown from the EDGAR cache alone and stores the findings for Admin.
- **9. The sidecar's other schedules (background, started at boot)** (scripts/daily_cron.sh · pipeline/onboarding.py · populate_master.py · term_mentions.py · vendor_share_check.py)
  - `ONB` Onboarding Loop: Every `ONBOARD_EVERY_S` after the previous run ends: the staged cold-ingest job for names whose history is still loading.
  - `MASTER` Company-list Refresh: Weekly on `MASTER_REFRESH_DOW` at `MASTER_REFRESH_AT` (Saturday morning by default), plus one run at start when the newest applied refresh is over a week old.
  - `TERMS` Term-mentions Count: Weekly on `TERM_MENTIONS_DOW` at `TERM_MENTIONS_AT`, after the company-list refresh, plus a stale-week run at start.
  - `VSC` Vendor Share Sweep: Weekly on `VENDOR_SHARE_CHECK_DOW` at `VENDOR_SHARE_CHECK_AT`, after the term-mentions count, it reads Massive.com's share count for every company with a share count shown or queued.
- **10. Where the operator sees what happened** (app/routers/admin.py · app/routers/admin_issues.py · pipeline/nightly_issues.py · pipeline/cron_steps.py · notify/)
  - `ISSUES` Issues Tab: Every sidecar step writes a status file, `data/cron_steps/<step>.json`: exit, time, seconds, ran or off.
  - `NIGHTLY` Nightly Issues: What is true now about the nightly, derived on read from the finished live artifacts.
  - `HEALTHUI` Pages and Heartbeat: The health, crash and failure pages and the passenger repeat line reach the env Slack webhook, else the log.
  - `RUNLOG` Run Log and Run History: The pass prints one line per leg and per thesis to the `cron` service's log.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Session check | `python -m pipeline.schedule is-session <target>` exits 0 | Run the night; exit 1: no run; anything else: Monday-to-Friday fallback | `SESS` |
| Database wait | A 5-second connect succeeds | Fire now; else poll, then fire anyway | `DBWAIT` |
| Past as-of | `--asof` older than the last expected night, without `--catch-up`, `--late-ok` or `--no-live` | Refused, exit 2 | `CLI` |
| Not a session | `why_not_a_session(asof)`, without `--no-live` or `--allow-non-session` | The sidecar's shapes exit 4 (recorded for Admin); any other exit 2 | `CLI` |
| Catch-up guard | `--catch-up` and a finished live pass for the as-of started at or after `RUN_AT` and recorded for some thesis | No-op, exit 0 (checked again under the lock) | `GUARD` |
| Partial-retry guard | `--retry-partial`: the newest live pass left no thesis missing | No-op, exit 0; else every thesis with no on-time call of record runs (the catch-up skip) | `GUARD` |
| Call-of-record lock | The advisory lock (ADK, 1) is free | Run; held: exit 75, nothing written; database unreachable: crash page, exit 1 | `LOCK` |
| Catch-up skip | `--catch-up` and the thesis holds an on-time row for the night | Skipped whole | `SKIP` |
| Recording gate | The ingest raised, every name errored, or `--no-live` | Withheld, no call; else record (`ingest_fresh=false` when a name errored, was busy or is onboarding) | `GATE` |
| Record if changed | The thesis already has a row for this night and the card equals it | No row; else append | `CALL` |
| Transition | Against the latest row at or before the as-of: state or verdict differs, a name is newly armed on an Armed card, or it is an Armed first call | Pushed after the commit | `PUSH` |
| Health page | Frozen, withheld, errored, a benchmark failure, or a new monitor item | One page; a healthy night is silent | `HEALTH` |
| Repeat line | A leg failed whole (not per-item errors) on this pass and on the previous finished live pass, and the line was not sent yet | One Slack line | `PASS` |
| Exit code | None recorded / newly partial / otherwise | 1 / 3 / 0 (a partial night missing the same theses as the night before exits 0) | `EXIT` |
| After the exit | 0 / 3 / 4 / anything else | Ping / ping and one partial retry / nothing / one retry, then a page | `RETRY` |
| Post-pass steps | The target is a session and the exit was not 4, or a catch-up day was listed | Backup, editions, prunes, warm-up, audit | `BACKUP` |
| Boot backup gate | The boot pass exited 0 or 3 and the newest run artifact's name changed across the boot block | Dump ungated; else only when the newest complete snapshot is older than the gate | `BOOT` |
| Weekly retry | A company-list or term-mentions run exits 75 | Retry later, a bounded number of times; the vendor sweep never retries | `MASTER` |

## Scenarios

1. A Normal Night: `LOOP [at RUN_AT] -> SESS [session] -> DBWAIT [run_pass] -> CLI -> GUARD [run] -> LOCK [taken] -> START [the pass body] -> BASE -> AMEND -> SPLITS -> GROUPED -> GAPSRC -> BENCH [run_daily] -> SETUP [each] -> SKIP [no] -> INGEST -> FUND -> STALE -> GATE [record] -> CALL [a move] -> PUSH [after the last thesis] -> DIGEST [after the loop] -> DIFFS -> SPLITSCAN -> CALLOFF -> MISSING -> XCHECK -> MREF -> JUMPS -> RENAME -> ADOPT -> SUCC -> AMSCAN -> HOLDS -> AUDIT -> COVER -> ART [then] -> HEALTH [late steps] -> SHELL -> SPAC -> FRADAR -> AUDSUB -> EXTRACT -> PASS -> VSE -> EXIT [exit code] -> RETRY [then] -> CATCH -> BACKUP -> EDITIONS -> SIGNIN -> CLOG -> WARM -> SAUDIT`
2. A Partial Night (Exit 3): `LOOP [at RUN_AT] -> SESS [session] -> DBWAIT [run_pass] -> CLI -> GUARD [run] -> LOCK [taken] -> START [the pass body] -> BASE -> AMEND -> SPLITS -> GROUPED -> GAPSRC -> BENCH [run_daily] -> SETUP [each] -> SKIP [no] -> INGEST -> FUND -> STALE -> GATE [withheld] -> WITHHELD -> CALL [a move] -> PUSH [after the last thesis] -> DIGEST [after the loop] -> DIFFS -> SPLITSCAN -> CALLOFF -> MISSING -> XCHECK -> MREF -> JUMPS -> RENAME -> ADOPT -> SUCC -> AMSCAN -> HOLDS -> AUDIT -> COVER -> ART [then] -> HEALTH [late steps] -> SHELL -> SPAC -> FRADAR -> AUDSUB -> EXTRACT -> PASS -> VSE -> EXIT [exit code] -> RETRY [then] -> CATCH -> BACKUP -> EDITIONS -> SIGNIN -> CLOG -> WARM -> SAUDIT`
3. The Pass Crashes, the Retry Fails Too: `LOOP [at RUN_AT] -> SESS [session] -> DBWAIT [run_pass] -> CLI -> GUARD [run] -> LOCK [taken] -> START [any raise] -> CRASH [exit 1] -> RETRY [retry failed too] -> PAGE [Slack or log] -> HEALTHUI -> ISSUES -> CATCH -> BACKUP -> EDITIONS -> SIGNIN -> CLOG -> WARM -> SAUDIT`
4. The Host Was Off at RUN_AT: `BOOT [boot catch-up] -> DBWAIT [run_pass] -> CLI -> GUARD [run] -> LOCK [taken] -> START [the pass body] -> BASE -> AMEND -> SPLITS -> GROUPED -> GAPSRC -> BENCH [run_daily] -> SETUP [each] -> SKIP [no] -> INGEST -> FUND -> STALE -> GATE [record] -> CALL [a move] -> PUSH [after the last thesis] -> DIGEST [after the loop] -> DIFFS -> SPLITSCAN -> CALLOFF -> MISSING -> XCHECK -> MREF -> JUMPS -> RENAME -> ADOPT -> SUCC -> AMSCAN -> HOLDS -> AUDIT -> COVER -> ART [then] -> HEALTH [late steps] -> SHELL -> SPAC -> FRADAR -> AUDSUB -> EXTRACT -> PASS -> VSE -> EXIT -> ONB`
5. A Rebuild After the Night Already Ran: `BOOT [boot catch-up] -> DBWAIT [run_pass] -> CLI -> GUARD [no-op] -> NOOP -> ONB`
6. A Late Step Fails Two Nights Running: `ART [then] -> HEALTH [late steps] -> SHELL -> SPAC -> FRADAR -> AUDSUB -> EXTRACT -> PASS [Nightly issues] -> NIGHTLY`
7. Admin Run Daily Now: `ADMIN [own child process] -> LOCK [taken] -> START [the pass body] -> BASE -> AMEND -> SPLITS -> GROUPED -> GAPSRC -> BENCH [run_daily] -> SETUP [each] -> SKIP [no] -> INGEST -> FUND -> STALE -> GATE [record] -> CALL [a move] -> PUSH [after the last thesis] -> DIGEST [after the loop] -> DIFFS -> SPLITSCAN -> CALLOFF -> MISSING -> XCHECK -> MREF -> JUMPS -> RENAME -> ADOPT -> SUCC -> AMSCAN -> HOLDS -> AUDIT -> COVER -> ART [then] -> HEALTH [late steps] -> SHELL -> SPAC -> FRADAR -> AUDSUB -> EXTRACT -> PASS -> VSE -> RUNLOG`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| The sidecar: boot block, loop, retries, post-pass steps, background schedules | `backend/scripts/daily_cron.sh` | `run_pass, wait_until, wait_for_db, is_session, catch_up_between, retry_partial, snapshot, note_step, page, onboard_loop, master_refresh_loop, term_mentions_loop, vendor_share_check_loop` | `BOOT` |
| The session calendar the shell asks | `backend/pipeline/schedule.py, backend/domain/trading_days.py` | `main, last_expected_asof, why_not_a_session` | `SESS` |
| CLI, guards, exit codes | `backend/pipeline/daily.py` | `main, _catch_up_is_noop, past_asof_refusal, non_session_refusal, _failed_to_record, _partial_night, partial_exit_code` | `CLI` |
| The pass body | `backend/pipeline/daily.py` | `run_daily_pass, _run_daily_pass_locked, run_daily, _run_daily_loop, assess_health` | `START` |
| The lock | `backend/pipeline/run_lock.py` | `acquire_pass_lock, PassAlreadyRunning, EXIT_ALREADY_RUNNING` | `LOCK` |
| The run artifact and its readers | `backend/pipeline/cron_run_log.py` | `write_run_start, write_cron_run_log, amend_run_block, mark_run_crashed, already_ran_live, night_fully_recorded, RunLogs, list_run_logs` | `ART` |
| Admin's Run daily now | `backend/pipeline/bounded_pass.py, backend/pipeline/daily_job.py` | `run_admin_pass, start_daily_job` | `ADMIN` |
| The late steps | `backend/radar/shell_sweep.py, backend/radar/spac.py, backend/radar/funds.py, backend/pipeline/audit_submissions.py, backend/pipeline/flag_inputs.py, backend/pipeline/nightly_extraction.py, backend/pipeline/onboard_retry.py, backend/pipeline/vendor_share_evidence.py` | `run_shell_sweep, run_spac_radar, run_fund_radar, run, run_nightly_extraction, run_vendor_share_evidence` | `SHELL` |
| Where it shows | `backend/pipeline/nightly_issues.py, backend/pipeline/cron_steps.py, backend/app/routers/admin_issues.py` | `passenger_issues, late_steps_done, read_steps, get_admin_issues` | `NIGHTLY` |
| The shell's failure page | `backend/notify/page.py` | `main` | `PAGE` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| The sidecar's nightly and catch-up passes (`python -m pipeline.daily --run-kind cron`) | The `cron` service, prod only | The call-of-record lock; only prod runs the nightly |
| `POST /admin/run-daily` | Steward | `require_super_admin` on the admin router; one job per process; the call-of-record lock |
| `python -m pipeline.daily` by hand | The operator | The past-as-of and non-session refusals; the lock; rows stamped `manual` |
| `GET /admin/status`, `/admin/runs`, `/admin/issues` | Steward | `require_super_admin` |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_CRON_AT` (the shell's `RUN_AT`) | `backend/scripts/daily_cron.sh`; `Settings.cron_run_at` | Yes (backend, cron) |
| `RETRY_DELAY_S`, `DB_WAIT_S`, `RUN_TIMEOUT_S` | `backend/scripts/daily_cron.sh` | Yes (cron) |
| `ALPHADECK_CRON_RUN_TIMEOUT_S` | `Settings.cron_run_timeout_s` (the Admin pass's bound and the late steps' time check) | Yes (backend, cron) |
| `SLICE_S`, `DB_POLL_S`, `BACKUP_MAX_AGE_H`, `MASTER_REFRESH_RETRY_S`, `MASTER_REFRESH_RETRIES`, `TERM_MENTIONS_RETRY_S`, `TERM_MENTIONS_RETRIES` | `backend/scripts/daily_cron.sh` | No (script defaults) |
| `HEARTBEAT_URL`, `HEARTBEAT_BACKUP_URL` | `backend/scripts/daily_cron.sh` | Yes (cron) |
| `EDITIONS_NIGHTLY`, `EDITIONS_TIMEOUT_S`, `ALPHADECK_WARM_DASHBOARDS`, `WARM_DASHBOARDS_TIMEOUT_S`, `SHARE_AUDIT`, `SHARE_AUDIT_TIMEOUT_S` | `backend/scripts/daily_cron.sh` | Yes (cron) |
| `ONBOARD_EVERY_S`, `ONBOARD_TIMEOUT_S` | `backend/scripts/daily_cron.sh` | Yes (cron) |
| `MASTER_REFRESH*`, `TERM_MENTIONS*`, `VENDOR_SHARE_CHECK*` (switch, day, time, timeout) | `backend/scripts/daily_cron.sh` | Yes (cron) |
| `ALPHADECK_NIGHTLY_WALK_ONCE`, `ALPHADECK_NIGHTLY_FUND_SHARES_AHEAD` | `backend/domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_CRON_STATEMENT_TIMEOUT_S` | `backend/domain/settings.py` | Yes (backend, cron) |
| `tape_stale_days`, `fund_shares_stale_days`, `freeze_completed_floor` | `backend/domain/settings.py` | No |
| `SLACK_WEBHOOK_URL` | `backend/domain/settings.py` | Yes (backend, cron) |

## Known limits

- The chart follows one night; how a card is assembled and recorded is in the `call-assembly` and `record-and-push` charts (being drawn), and each ingest leg is in its SEC or price chart.
- A Yahoo close of zero or less for SPY or IWM is refused like a company's, a benchmark bar's open, high or low that cannot be right is blanked and listed like a company's (`price_range_refused`), and the benchmark leg's rows join the night's skip list beside the theses' (`BenchmarkResult.ingest_skips`). The baseline that makes such a row known reads this kind from the newest pass's own rows, as it does the radars' filings, so a standing benchmark row is new once.
- Only the external heartbeat can tell that the whole box is down: every other signal here needs the box running.
- A catch-up never reaches a night older than the last expected one plus the nights a sleep skipped; an older hole is the operator's, with `pipeline.backfill`.
- The health page is sent before the late steps, so a late step's failure never pages on its first night; it shows on Nightly issues and the run-history row, and a leg that failed whole on two finished live passes running sends one Slack line.
- The previous session's Massive.com file is read again once, right after tonight's; the benchmarks and the per-thesis loop then update the bars stored from it and fill its late symbols, and one quiet line on the run record and in Admin's Record freshness block counts them, a company whose price step failed as skipped. After several missed nights only the latest previous session is read again. A failed second read is that line, never a page, and is not tried again on a later night.
- The Admin Run daily now pass runs every late step except the retry of first loads, and none of the sidecar's post-pass steps: no backup, no editions page, no prunes, no audit; the API asks for its own dashboard warm-up after it.
- The shell runs the nightly dump with no `timeout` around it, unlike every other post-pass step.

## Acceptance questions

1. The scheduled pass exits 1 at 22:41. What does the sidecar do next, and when does the operator hear about it if the retry fails too?
2. A pass exits 3. Which theses does the follow-up re-run, why does nothing page, and when do the backup and the warm-up start?
3. The SPAC radar raises tonight. Is the call of record affected, does the health page mention it, and where does the steward see it?
4. The host was off at `RUN_AT` and boots the next morning before that day's `RUN_AT`. Which night does the boot catch-up run, what stops it re-running a night that already has a live pass, and is the boot backup age-gated?
5. Which steps run when a steward presses Run daily now, and which ones never do?
6. Tonight Yahoo sends no close for SPY and IWM. Where in the pass are the benchmarks pulled, relative to Massive.com's grouped day and the per-thesis loop, what is stored for them, and what changes if the grouped day was not served?
7. Which Massive.com whole-market files does Monday's pass ask for, in what order, and what happens to the night if the second one fails?

## Related

- Interactive flowchart: [nightly-pass.html](./nightly-pass.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Step detail: [price-data.md](./price-data.md) (benchmarks, split detection, the price leg, the monitors on bars), [breakout-to-call.md](./breakout-to-call.md) (what fires a call), [submissions-json.md](./submissions-json.md), [form-4-and-4a.md](./form-4-and-4a.md), [form-8k.md](./form-8k.md), [schedule-13d-13g.md](./schedule-13d-13g.md), [companyfacts-xbrl.md](./companyfacts-xbrl.md), [form-25-and-15.md](./form-25-and-15.md), [daily-index.md](./daily-index.md) (the radars), [periodic-filings.md](./periodic-filings.md) (platform extraction), [sec-ticker-files.md](./sec-ticker-files.md) (the company-list refresh), [sec-efts.md](./sec-efts.md) (term mentions)
- Owning repo docs: `docs/FEED_LOOP.md`, `docs/CRON_SIDECAR.md`, `docs/FEED_MONITORS.md`, `docs/INGEST.md`, `docs/ADMIN.md`, `docs/OPERATIONS.md`
