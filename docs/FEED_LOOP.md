# Feed loop: the nightly pass

The nightly pass refreshes the shared platform facts for every company on a live card and appends each
thesis's call of record to the immutable `calls` log. The machine runs it: the cron sidecar fires
`python -m pipeline.daily` after the close on every market session ([CRON_SIDECAR](CRON_SIDECAR.md)), and a
steward can start the same pass from the Admin page. Read this doc before you change `pipeline/daily.py`,
`calls_repo.record_if_changed`, the run locks or the push policy. The per-company ingest legs are in
[INGEST](INGEST.md); the monitors, pages and the run artifact are in [FEED_MONITORS](FEED_MONITORS.md). No
model runs on this path (invariant 3): every fact is a filing or a price bar.

## Code

| Piece | Module |
|---|---|
| CLI, exit codes, the past-as-of refusal, the catch-up guard | `pipeline/daily.py` (`main`) |
| The pass under the lock: pre-legs, loop, monitors, artifact, page, passengers | `pipeline/daily.py` (`run_daily_pass`) |
| The per-thesis loop | `pipeline/daily.py` (`run_daily`) |
| Walk each company once per pass | `pipeline/walk_memo.py` |
| The Admin "Run daily now" job and its bounded child process | `pipeline/daily_job.py`, `pipeline/bounded_pass.py` |
| Recording | `repositories/calls_repo.py` (`record_if_changed`, `_canonical`) |
| Locks | `pipeline/run_lock.py`, `db/write_lock.py` |
| Push policy, digest and destinations | `notify/policy.py`, `pipeline/push_policy.py`, `notify/__init__.py` |
| Run artifact and the catch-up guards | `pipeline/cron_run_log.py` (`already_ran_live`, `night_fully_recorded`) |
| On-time window and lateness | `pipeline/night_coverage.py` |
| Missed-night reconstruction | `pipeline/backfill.py` |

## How it works

### The pass, in order

`run_daily_pass` takes the call-of-record lock, writes a `running` start artifact, then runs these legs:

| Order | Leg | Code | On a fault |
|---|---|---|---|
| a | Baselines read from earlier artifacts | `cron_run_log.previous_*` | Fail-open |
| b | Form 4/A sweep: a system decision for every resolvable amendment that has none | `insider_amendment_scan.run_amendment_sweep` | Fail-open, printed |
| c | Split detection start (one Massive.com request), then tonight's grouped bars for the tape cross-check (one Massive.com read), the previous session's file read again (one more), and the price gap fill's context built from both | `pipeline/detect_splits.py`, `tape_crosscheck.fetch_grouped`, `fetch_reread`, `daily.build_gap_source` | Fail-open, a status on the artifact; a gap-fill fault is no fill |
| d | Benchmark tape (SPY, IWM), a close Yahoo lacks tonight filled, and the previous session's Massive.com close updated, from leg c's two files | `pipeline/ingest_benchmarks.py` | Fail-open; counted on the artifact and paged |
| e | The per-thesis loop (next section), after the fund-shares fetch-ahead starts (a live pass only), then one digest per workspace | `run_daily`, `pipeline/fund_shares_ahead.py` | Per thesis; a fetch-ahead fault leaves the leg reading in line |
| f | The monitors | [FEED_MONITORS](FEED_MONITORS.md) | Each fail-open |
| g | The self-audit | `pipeline/self_audit.py` | A failed check pages; the pass goes on |
| h | Artifact finalized as `finished` | `cron_run_log.write_cron_run_log` | Fail-open |
| i | The health page | `assess_health` | Fail-open |
| j | Passenger legs: shell sweep, SPAC radar, fund radar, the audit's missing filings, the data flags' inputs | `radar/shell_sweep.py`, `radar/spac.py`, `radar/funds.py`, `pipeline/audit_submissions.py`, `pipeline/flag_inputs.py` | Fail-open; failures go on the artifact (`passenger_failures`) |
| k | Platform-value extraction | `pipeline/nightly_extraction.py` | Fail-open; its block is added to the finished artifact, and an error block counts in `passenger_failures` |
| k2 | First loads that failed or never finished, tried again (the cron's live pass only) | `pipeline/onboard_retry.py` | Fail-open; its block is added to the finished artifact; a name that failed again or an early stop counts in `passenger_failures` |
| l | Massive.com share counts for the steward's share-count queue, then the filing search, last | `pipeline/vendor_share_evidence.py` | Fail-open; one quiet report line each |

Leg d, the shell sweep and the two radars of leg j, and leg l run on a live pass only. On a `--no-live` pass
the audit's missing filings and leg k fetch nothing and write a skipped block onto the artifact, and the data flags'
inputs are not checked.
Leg k2's bounds are [INGEST](INGEST.md)'s ("Cold names (onboarding)").
Each fail-open leg uses its own connection, so its fault cannot reach the per-thesis counters or the
recording gate. Leg k budgets against what is left of the pass's time limit ([PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md), "The nightly step"); the fund radar is
[FUND_RADAR](FUND_RADAR.md)'s.

The audit's missing filings: for each share count shown that a steward set, whose cited filing the share-count
audit cannot read from the cache, one request caches the filing's complete submission
(`forms/<accession>/<accession>.txt`), at most `MAX_FETCHES_PER_NIGHT` (25) a night through the recurring client,
by accession with last pass's failures last. It stops with under leg l's 600-second reserve left or after three
failed fetches in a row; the rest wait for the next night. A body larger than the audit reads is not cached and
not asked for again. Its block
(`audit_submissions`) goes on the artifact; a failed fetch or a stop is a `passenger_failures` entry.

The data flags' inputs: the flag reader's own reads run once over every active card's companies, from disk and the
database only, and what could not be read goes on the artifact (`flag_inputs`: rows per kind, each marked new when the
check before did not have it). Admin's Skipped filings card shows it ([ADMIN](ADMIN.md)). An unread input is a row,
never a failure; only a check that could not run is a `passenger_failures` entry.

Leg l reads Massive.com's share count for companies in the steward's share-count queue that have no stored
reading in the last `vendor_share_evidence_fresh_days` days (7), and stores each reading
([VENDOR_SHARE_CHECK](VENDOR_SHARE_CHECK.md), "When it runs"). It sits after leg k so a company whose share
count leg k flagged tonight is in the queue it reads. Its caps (20 companies a night), time-limit check, stop
rule and closing filing search are [VENDOR_SHARE_CHECK](VENDOR_SHARE_CHECK.md)'s ("How it works"). It is off
without `MASSIVE_API_KEY`, on a `--no-live` pass and at a cap of 0. A reading is steward evidence: never a platform
value, never on the artifact, never paged, never read by the call path.

#### The per-thesis loop

For each thesis in `thesis_repo.list_all` (every workspace; archived theses are skipped):

| Step | What | Rule |
|---|---|---|
| 1 | Refresh facts: `ingest_thesis` with a recurring EDGAR client and `force_refresh`, walking only the companies no earlier thesis walked cleanly this pass | [INGEST](INGEST.md); [Walk each company once](#walk-each-company-once). A thesis-level raise is captured on the thesis |
| 1b | Refresh its members' fundamentals (filing-gated `companyfacts`), pulling the due documents on a pool first | Live passes only; [The fundamentals prefetch](#the-fundamentals-prefetch). A fault lands on `fundamentals_error`, never `error`, so it never withholds the call; failures: [FEED_MONITORS](FEED_MONITORS.md), "The run artifact" |
| 2 | Assemble the call without writing: `call_for_thesis(record=False)` at the as-of, `known_at` now | The same assembler every read uses (invariant 13) |
| 3 | Detect a transition | Against the latest call of record at or before this as-of: the state or verdict moved, a card Armed on both gained a newly armed name, or there is no such row and the card is Armed. The event is built here; its enrichment read sits in a savepoint |
| 4 | Record with `record_if_changed` | Gated ([Recording the call](#recording-the-call)); committed per thesis |
| 5 | Push the transition | Only after step 4's commit and outside any open transaction, to the thesis's workspace destinations under the push policy ([Notifications](#notifications)). A record that fails sends no push; a push that fails never touches the record |

One thesis's failure is captured on its `ThesisRunResult` and never stops the loop. Step 3's baseline is the
row `record_if_changed` compares against: `asof <=` this as-of, never `<`. A second pass on the same day
therefore never re-announces a move, "unchanged card, no row" and "unchanged card, no page" stay one rule,
and a catch-up for a past night compares against that night's own row, never a later one.

#### Walk each company once

Theses share companies: measured on prod in December 2026, 67 theses held 2,599 basket memberships over 1,768
distinct companies. Step 1 therefore walks each company once per pass (`pipeline/walk_memo.py`). The pass keeps
the clean walks it has made. A later thesis's member whose company is among them, and is not in that thesis's
onboarding windows, is not walked again: `ingest_thesis` gets `only_security_ids` with the rest, and the thesis's
result list is rebuilt in basket order with one row per resolved basket row, as a full walk returns it.

- **A reused row** is a copy of the first walk (`NameResult.reused` is true). It carries the state facts a second
  walk would report again: the tape and fund-shares edges, the stop and rename facts, the standing skips and
  holds, and the EDGAR coverage facts (`edgar_cik`, `edgar_completed`). It zeroes the events only the first walk
  did: appends, re-versions, new holds, acceptance set-asides, fills, first-night split stamps and the lock wait.
  Every count, report line and artifact key therefore reads as it did when the company was walked twice.
- **Clean** means no error or leg error, no busy company lock, not onboarding, no failed filing index or gap
  fill, no vendor 404, no 13D/G filer identity read that failed, and no unparseable Form 4 the previous pass did not
  also skip. Anything else is walked again by the next thesis, as before. A thesis whose ingest raised adds
  nothing, and the memo is filled before the expected-404 excuse.
- **A thesis whose every company is reused** makes no ingest call and no EDGAR fetch of its own. It still
  records, with `ingest_fresh` true; the freeze rules read the pass-level sum and the per-company union, which
  the earlier thesis's walk already covers.
- **One quiet line** counts the reused rows; nothing prints when there are none.

Accepted differences, each picked up by the next pass: a company on a later thesis no longer gets a second walk
minutes after its first, so within one pass it loses a second Yahoo pull that could catch a late close, a
re-version of an 8-K, 13D or fund-shares row that changed mid-pass, a filing accepted mid-pass on a daytime
manual run, and a bar withheld before the settle time that a later walk would store. Where a later thesis's
second walk could itself fail or meet a busy lock and stamp that thesis `ingest_fresh=false`, the thesis now
rests on the first, clean walk. `ALPHADECK_NIGHTLY_WALK_ONCE=false` turns reuse off: every thesis walks its
whole basket, the loop exactly as before.

#### The fundamentals prefetch

Step 1b used to pull each due `companyfacts` document (about 1.7 MB) one after another on the writer: measured on
prod in December 2026, 355 s a night for 692 live requests. Now, once `ingest_thesis` has returned (so every
member's submissions index is on disk), the step lists the companies it is about to read: each member's current
CIK, minus those the pass memo already holds (predecessors are read in line, as before). It asks the client, with no request, whether each read
would go to the network now (`EdgarClient.would_fetch`). The due ones are pulled on a pool of
`ALPHADECK_INGEST_FETCH_CONCURRENCY` workers through the same per-thesis client, so they count in the thesis's
`edgar_fetches` and draw on the global SEC budget; each body is written to the cache and dropped. The serial step
then runs as before: the parse, the company lock and every write on the writer.

- **A pull that succeeded** is read from the copy just written, by a cache-only reader. Without that the 24 h
  grace would make the fresh copy due again and pull it twice.
- **A pull that failed** (a 404, a timeout, any error) hands its exception to the name's read, which raises it
  once in place of a request, so the result, the error text and `known_absent` are what the serial read gives.
- **A company the gate leaves alone** is read from the cache, as before.
- **A busy company lock** takes no outcome; a failed pull's 404 marker is restored, so the later thesis that
  retries the name asks again, as the serial step would (one extra request).

Fail-open: a failed planning read means no prefetch. The pool is always shut down before the serial step.
`ALPHADECK_NIGHTLY_FUNDAMENTALS_PREFETCH=false` or `ALPHADECK_INGEST_FETCH_CONCURRENCY=1` turns it off. The CLI
`pipeline.ingest_fundamentals` and onboarding have no pool.

#### Fetch fund share counts ahead

With a Massive.com key the fund-shares source paces live requests one per 13 s (`ingest/funds/polygon.py`, a
free-tier limit). Measured on prod in December 2026: 154 s a night in the fund-shares leg, 145 s of it the writer
asleep for 34 requests. The spacing stays; `pipeline/fund_shares_ahead.py` moves the sleeping off the writer. On a
live pass, before the loop, `run_daily` lists the distinct tickers of the ETF members the leg applies to, in walk
order and without the catch-up's skipped theses. One background thread calls the real source's `get_snapshot` for
each and keeps the snapshot or the exception. `ingest_thesis` gets a wrapping `fund_source`: the first read of a
ticker waits for its future and returns the snapshot or re-raises the same exception object; any other read goes
to the real source in line. The thread never touches the database, and `run_daily` cancels what has not started
and waits for the read in flight before it returns.

Nothing stored changes. Accepted differences: the source's "Massive.com leg failed" warning prints from the
background thread, so it can appear under another thesis's section of the log; another Massive.com read in the
pass (split reference, gap fill) can wait an extra 13 s slot behind the thread; a prefetched ticker no walk
consumes costs one request; a fund is sampled near the start of the pass. `ALPHADECK_NIGHTLY_FUND_SHARES_AHEAD=false`,
or a `--no-live` pass, reads in line as before.

### Tenancy

The ingest legs and master reads use the DATA tenant (`domain.scopes.DATA_TENANT_ID`). The call reads through
`PointInTimeData(data_tenant=..., workspace=thesis.tenant_id)` and the call of record appends under the
thesis's workspace. The pass refuses to start without a valid data tenant (`scopes.assert_data_tenant`). Rules:
[TENANT_SCOPES](TENANT_SCOPES.md), invariant 12.

### Recording the call

`calls` is immutable (a `no_update` trigger) and its `(thesis_id, asof)` index is not unique, so an upsert is
impossible. `record_if_changed` reads, compares, then appends:

- It compares the card with the latest row for `(thesis, asof)`. No row, or a different card, appends exactly
  one row; an identical card appends nothing.
- `_canonical` sorts dict keys and list elements and rounds floats, so a reorder or a jsonb round trip never
  reads as a change.
- `ingest_fresh`, `ingest_errors`, `reconstructed`, `config_hash`, `code_sha` and `run_kind` ride the write
  outside the compare. A deploy or a dial edit alone never re-records an unchanged card; the stamps belong to
  the run that first recorded that card.
- The recording gate (`withheld_reason`): a `--no-live` pass, an ingest that raised, or a thesis whose every
  name errored skips assemble, notify and record. A partial failure records with `ingest_fresh=false`, and so
  does a thesis with a name another writer held past the lock wait or a name still onboarding.
- `run_kind` is `cron` only when the sidecar passes `--run-kind cron`; the CLI default is `manual` and
  `pipeline.backfill` writes `backfill`. It is a flag, never an env var: the sidecar and the operator type the
  same command, so only the flag tells them apart. `code_sha` is the image's `ALPHADECK_IMAGE_SHA`, `NULL` when
  unknown, never invented.

**Adding a CallCard field.** The prior row is parsed through the current model before the compare, so an old
row reads the new field as its default and only cards where the field is not its default re-record. A new
as-of always appends, so the churn that matters is a same-as-of re-run across the deploy: ship card changes
after a clean nightly. Rollback hazard: `DomainModel` is `extra="forbid"` (`domain/base.py`), so once a row
carrying the new field is recorded, older code cannot parse it and the log cannot be rewritten. Roll back past
such a change by keeping the field in the model, never by reverting it wholesale.

### Notifications

Step 5's destination is per user of the thesis's workspace (`notify.notifier_for_workspace`, fed once per pass
by `user_meta_repo.webhooks_by_workspace`): every enabled user's own webhook from the Settings page,
deduplicated; else the env `SLACK_WEBHOOK_URL` only when the workspace holds an enabled super admin; else the
log. A plain user's workspace never reaches the env channel. After each armed-call push (loud or quiet) and each
digest POST to a user's own webhook returns, the pass records it as that user's last delivery (`user_meta`'s
`slack_last_*`, migration 0239; shown on the Settings page, [AUTH](AUTH.md) "The Settings page"): every enabled user
who saved that URL in that workspace, in its own short commit on the pass connection, and only when that connection is idle, so it
never runs inside a thesis's record transaction or holds a lock during a POST. A failure to record is logged and
never costs the push or the pass. Not in that record: the env channel (not the user's webhook), the SPAC radar's
announced page, and the health, crash and editions pages. Health and crash pages always use the env notifier
and carry counts and labels, never a card name; the labels name companies from every workspace's cards by ticker, or by id when there is none (failed names, stale tapes, split defects, successor CIKs).

The push policy (`notify/policy.py`, pure; inverse loudness, invariant 7):

An event (`push_policy.pushable`) is a state or verdict move, a name newly armed on a card Armed on both rows,
or an Armed first call, each against the row at or before the as-of: a second pass the same night never
re-announces.

| Move | Push |
|---|---|
| Into Armed from any other state, or a first call that is Armed | Loud |
| Out of Armed, save to Managing | Never pushed; a digest line naming the names it held armed and why |
| Armed to Managing (the user took the trade) | Recorded, never pushed, not in the digest |
| A name de-armed on a card that stayed Armed, with no event built | Never pushed; a digest line ("still armed") naming it and why |
| Any other move short of Armed | Recorded, never pushed |
| Armed to Armed, grade or armed-name count rose and nothing fell | Loud upgrade |
| Armed to Armed, something fell and nothing rose | Quiet downgrade, naming the names no longer armed and why |
| Armed to Armed, moves in opposite directions or neither moved | Quiet, both stated |
| Names newly armed inside a thesis that stayed Armed, not listed by a loud push | The digest (one quiet message per workspace per pass), first-time arms before re-arms (`push_policy._EVER_ARMED_SQL`) |

A push is sent only after its record commits, so a process that dies between the two, or a push that still fails
after its one retry, loses that push: the record and the Board are the truth, the push is a courtesy.

A message that was due on Slack and did not go is counted in the steward's issue log by message kind and reason,
never a card name (`notify.FailureHook`; Admin, Issues, Last 7 days): a failed post on either channel, a text that
could not be built, a digest line or a whole digest that failed, and the start-of-pass webhook read failing, which
sends every workspace to the log. A push that went out without its company names, because their read failed, is
counted too. After an upgrade the digest still lists the newly armed names; a card entering Armed has no digest
line, so no message names its companies. A process that dies before the send records nothing, and a failure while
Postgres is down reaches only the container log.

Every push lists names (the ticker, else the company name, else the security id), never a count. A push for a
past or late night says so in its header (`TransitionEvent.timing`). The SPAC radar sends one push per
announced company per workspace. `pipeline.backfill` imports no notifier.

### Missed and late nights

- **Never re-run a past night with `pipeline.daily --asof <past>`.** It would assemble that night with today's
  knowledge and append a scored row, so the CLI refuses it (exit 2, `past_asof_refusal`). The tool for a hole
  is `python -m pipeline.backfill --asof <night>`, with `--dry-run` first. It reconstructs the night on the
  public clock (invariant 1), marks every row `reconstructed`, never ingests and never pushes. It skips a thesis
  created after the night and reads the roster from `basket_snapshot` where one exists. The Scoreboard reports
  reconstructed rows and never scores them ([SCOREBOARD](SCOREBOARD.md)).
- `--catch-up` is the sidecar's guarded run. It is a no-op when a finished, live pass for that as-of started at
  or after the night's `RUN_AT` and recorded for at least one thesis (`already_ran_live`). A `running` or
  `crashed` artifact never counts, nor does a pass started before `RUN_AT`. `main` re-checks the guard under
  the lock.
- `--catch-up --retry-partial` is the sidecar's one follow-up to an exit 3. Its guard is stricter
  (`cron_run_log.night_fully_recorded`): a no-op only when, in the newest such pass, every thesis that was not
  skipped has a record or a `no-live` withhold. It skips only theses with an on-time row, so it also
  re-ingests and re-assembles a thesis whose existing row for the night is not on time (unchanged on the first
  pass over a daytime row), and every thesis when the first pass recorded after 06:00. An unchanged card
  writes no row and sends no push (`record_if_changed`); a card that changed since appends one, as any pass.
- A catch-up skips every thesis that already holds an on-time, non-reconstructed row for the night (no
  ingest, no assemble, no write) and records only the missing ones. The on-time window runs from the night's
  `RUN_AT` to EDGAR's next open, 06:00 market time on the next weekday (`night_coverage.on_time_window`). The
  scheduled run and "Run daily now" never skip: they re-version on purpose.
- A row recorded after that window is late (`night_coverage.is_late`, derived from `recorded_at`, never
  stamped). The pass writes it like any row, and the Scoreboard sets it aside by default. A Friday night's
  window runs to Monday 06:00, so a weekend catch-up is on time.
- A deploy never backfills older holes: the sidecar's catch-ups cover the last expected night at boot and walk
  forward from the target after a wake ([CRON_SIDECAR](CRON_SIDECAR.md)).

## Contracts

### CLI and exit codes

`python -m pipeline.daily` takes `--asof`, `--no-live`, `--catch-up`, `--retry-partial` (only with `--catch-up`),
`--late-ok`, `--allow-non-session` and `--run-kind`; see `--help`.

| Exit | Meaning |
|---|---|
| 0 | The night has a call of record and no thesis is missing: a quiet unchanged night, an empty roster, a `--no-live` pass, or a `--catch-up` no-op |
| 1 | The night has no record: the pass crashed, or every thesis was withheld or errored for a real reason. The sidecar retries on it |
| 2 | Refused before anything ran: an empty or malformed `--asof` (never read as today), a past `--asof` without `--catch-up`, `--late-ok` or `--no-live`, a non-session as-of (given or today's) without `--no-live` or `--allow-non-session` (the sidecar's runs exit 4 instead), or a malformed setting |
| 3 | A NEW partial night: some thesis recorded (or was skipped on time), some thesis not skipped has no record for a reason other than `--no-live`, and one of those was not missing on the previous night's final pass (or that pass cannot say; `partial_exit_code`). The same theses missing again exit 0. The sidecar pings and runs one `--catch-up --retry-partial` |
| 4 | Not a session: a `--catch-up` or a scheduled `--run-kind cron --late-ok` for an as-of Python's calendar says is not a session. One line, before the lock, the guard and the artifact; nothing written. The sidecar neither pings nor retries |
| 75 | Did not run: another process holds the call-of-record lock. Nothing written, nothing paged |

Per-thesis errors print and page through the health page either way (`_failed_to_record`, `_partial_night`).

### Concurrency and locks

Every lock is a Postgres session-level advisory lock, so a killed holder's lock dies with its connection. The
run-lock namespace is `0x41444B`:

| Id | Lock | Taken by |
|---|---|---|
| 1 | Call of record | The pass, start to finish; a real `pipeline.backfill` run; every fact repair, before lock 2 |
| 2 | Fact-writer gate | Shared by every company writer; exclusive for a repair (`run_lock.acquire_repair_lock`) |
| 3 | Onboarding job | `pipeline.onboarding` |
| 4 | Editions nightly | `editions.run` |
| 5 | Company-list refresh | `pipeline.populate_master --apply`; the steward's company-list rename and its undo (a transaction try-lock) |
| 6 | Term mentions | `pipeline.term_mentions --apply` |
| 7 | Platform-value backfill | `pipeline.extract_values --apply` |

The company lock is `(0x414443, the first 32 bits of security_id)`, exclusive, taken with lock 2 shared
(`db/write_lock.py`). Lock order, the deadlock rule: call of record, then the gate, then one company; never the
reverse, never two companies at once. Every acquisition is a try or a bounded poll of tries, so no session
blocks inside Postgres. Pinned by `tests/db/test_write_lock.py` and `tests/pipeline/test_ingest_write_lock.py`.

Locks 3 to 7 only probe lock 1 (`run_lock.call_of_record_holder`) and never take it, so they can never make a pass
exit 75. A probe that fails answers unknown (`UNKNOWN_HOLDER`), never free: onboarding, the hand-run extraction, the
value backfill, the audit findings' raise, the company-list refresh, the term mentions and the editions jobs refuse or
stop as if a pass held it, say they could not tell, and file one issue-log line (`pass_lock_unread`, by job, at most one
an hour per process). The scheduled share audit and the dashboard warm-up write no row and go ahead.
`describe_holder` only words a refusal. The Workbench and CLI ingests write facts, never `calls`: they take the gate and a company lock only.
A batch writer waits `ingest_lock_wait_s` for a held company, the Workbench price pull waits
`ingest_lock_request_wait_s` then answers 409, and a repair waits `repair_lock_wait_s` for writers to drain then
exits 75. Every pass connection carries `cron_statement_timeout_s`.

Writers left unserialized: the boot demo seed (one transaction, first boot only), the steward's stored-fact
and Form 4/A decisions, the pass's Form 4/A sweep (decisions only, under lock 1), the SPAC and fund radars'
`fact_spac_*` and `fact_fund_*` tables and the business corpus's tables. Each of those has one writer at a time
by convention, the nightly leg or an operator's CLI run; the CLIs take no lock, so nothing stops a hand run
overlapping the nightly. The deploy wrapper checks lock 1 only.

### Idempotency

Every ingest leg is incremental and every write reads, compares and appends, so a re-run appends nothing.
Tests count the table, never the read, because the bitemporal read hides a duplicate
(`test_daily_idempotent_end_to_end_count_the_table`).

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| `python -m pipeline.daily` | Machine (the sidecar); the operator by hand | Shell access to the stack; the refusals and locks below |
| "Run daily now": `POST /admin/run-daily`, `GET /admin/run-daily/jobs/{job_id}` | Steward | `require_super_admin` on the admin router (`app/main.py`); `tests/app/test_auth_gate.py` |
| `GET /admin/status`, `GET /admin/runs` | Steward | Same |
| `python -m pipeline.backfill --asof <night>` | The operator | Shell access; refuses tonight and later |
| `PUT /account/notifications/slack-webhook` (the caller's own webhook) | Any signed-in user | `require_user` on the account router; `tests/app/test_auth_gate.py` |

"Run daily now" runs the same `run_daily_pass` in a child process bounded by `Settings.cron_run_timeout_s`. It
answers 409 while another process holds the call-of-record lock or another "Run daily now" job is running,
and on a day that is not a market session: no pass is expected, so the detail points to the boot catch-up and
`pipeline.backfill`.

## Settings

| Knob | Owner | Passed by compose to cron? |
|---|---|---|
| `ALPHADECK_CRON_AT` (`cron_run_at`) | `domain/settings.py` | Yes |
| `ALPHADECK_MARKET_TZ` (`market_tz`) | `domain/settings.py` | Yes |
| `ALPHADECK_CRON_RUN_TIMEOUT_S` | `domain/settings.py` | Yes |
| `ALPHADECK_CRON_STATEMENT_TIMEOUT_S` | `domain/settings.py` | Yes, and to the backend |
| `ALPHADECK_INGEST_LOCK_WAIT_S`, `ALPHADECK_INGEST_LOCK_REQUEST_WAIT_S`, `ALPHADECK_REPAIR_LOCK_WAIT_S` | `domain/settings.py` | No |
| `ALPHADECK_NIGHTLY_WALK_ONCE` (`nightly_walk_once`, default true; false is the kill switch) | `domain/settings.py` | Yes, and to the backend |
| `ALPHADECK_NIGHTLY_FUNDAMENTALS_PREFETCH` (`nightly_fundamentals_prefetch`, default true; false is the kill switch) | `domain/settings.py` | Yes, and to the backend |
| `ALPHADECK_NIGHTLY_FUND_SHARES_AHEAD` (`nightly_fund_shares_ahead`, default true; false is the kill switch) | `domain/settings.py` | Yes, and to the backend |
| `SLACK_WEBHOOK_URL` | `domain/settings.py` | Yes |
| `ALPHADECK_VENDOR_SHARE_EVIDENCE_MAX_NAMES`, `ALPHADECK_VENDOR_SHARE_EVIDENCE_FRESH_DAYS`, `ALPHADECK_VENDOR_SHARE_FILING_SEARCH_MAX_NAMES` | `domain/settings.py` | Yes, and to the backend |

## Known gaps

- A night with no record stays a hole until someone acts. The sidecar retries a failed run once and catches up
  only the last expected night at boot, so a multi-night outage leaves older holes; Admin lists them
  (`gappy`), and the tool is `pipeline.backfill`.
- Some members' closes, mostly OTC, are not at the vendor yet at `RUN_AT`. That night's call rests on a
  slightly incomplete tape and the next pass appends the late bars; accepted rather than moving the pass to the
  morning.
- `python -m pipeline.run` appends a `calls` row unconditionally (`call_for_thesis(record=True)`), outside the
  call-of-record lock, with `run_kind` `manual` and no `reconstructed` mark. Whether it should write at all is
  open.
- The prior read (`calls_repo.latest_at_or_before`) includes reconstructed rows, so a catch-up of a night that already holds a reconstructed
  row compares its transition against that row.

## Related

[INGEST](INGEST.md), [FEED_MONITORS](FEED_MONITORS.md), [CRON_SIDECAR](CRON_SIDECAR.md),
[DATA_FLOW](DATA_FLOW.md), [CALL_LOGIC](CALL_LOGIC.md), [SCOREBOARD](SCOREBOARD.md), [ADMIN](ADMIN.md),
[INVARIANTS](INVARIANTS.md). The repair and backfill CLIs: the `data-repair` skill.
