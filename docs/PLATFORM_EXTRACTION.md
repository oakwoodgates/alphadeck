# Background extraction of platform values

Background extraction keeps every company's share count and cash/burn current without a click: it runs the
deterministic filing extractor on each company that is due and hands the result to the machine writer
([PLATFORM_VALUES](PLATFORM_VALUES.md)). The machine runs it in the nightly pass and in the onboarding job; the
operator runs the backfill by hand; the steward runs it for one company with Extract now. Read this before you
change when a company is extracted, the run order, the attempt record or the backfill. How the extractor reads a
filing is [EXTRACTOR](EXTRACTOR.md). Nothing here is a call input: no module of the call,
replay or editions engine names it
(`tests/platform_values/test_extraction_run.py::test_no_call_path_module_names_the_background_extraction`).

## Code

| Piece | Module |
|---|---|
| The gate (`inputs_key`, `due`), the work list, one company (`extract_one`), a run (`run_extraction`) | `platform_values/extraction.py` |
| The attempt store | `repositories/platform_extraction_repo.py` |
| The nightly step and its hand run | `pipeline/nightly_extraction.py` |
| The onboarding job's step | `pipeline/onboarding.py` (`_extraction_step`) |
| The backfill CLI | `pipeline/extract_values.py` |
| Run files in `data/extraction_runs/` | `pipeline/extraction_run_log.py` |
| The verify kit (snapshot, compare, audit) and its CLI | `platform_values/verify.py`, `platform_values/audit.py`, `pipeline/verify_values.py` |

The code lives under `platform_values/`, not `domain/`, so it never moves the editions fingerprint; the extractor's
dials (`ExtractorConfig` in `domain/config.py`) do.

## Who runs it

| Caller | `run_kind` | Who | Enforced by |
|---|---|---|---|
| The nightly step, late in the nightly pass | `nightly` | machine (cron sidecar) | the pass's lock |
| The onboarding job's step | `onboarding` | machine (the sidecar's `onboard_loop`) | the job's lock |
| `python -m pipeline.nightly_extraction --apply` | `nightly` | operator | refuses in the nightly window or during a pass (exit 75) |
| `python -m pipeline.extract_values --apply` | `backfill` | operator | the same refusals; advisory lock 7 |
| Extract now, `POST /admin/platform-values/{security_id}/extract` | `steward` | steward | `require_super_admin` (`tests/app/test_admin_platform_values_extract_api.py`) |

Both CLIs are dry runs without `--apply`. The Admin status line is steward-only
(`tests/app/test_admin_platform_extraction.py`). Migration 0207 also allows `get_data`, the run kind of a retired
Workbench route; nothing writes it.

## The attempt record

`platform_extraction_attempt` (migration 0207, data tenant, append-only) holds one row per attempt, whatever its
outcome, with `run_kind`, `inputs_key` and `live_fetches` (the SEC requests it made).

| `status` | Meaning |
|---|---|
| `done` | the machine writer ran; `shares_reason` and `cash_reason` hold its outcome per value type |
| `error` | the fetch or the write failed; nothing else written. `error` is one line of at most 200 characters built from the exception's class (`extraction.error_reason`), never its text, which can carry a URL or a secret |
| `busy` | another writer held the company for the whole lock wait; nothing written; not a failure |
| `skipped` | no CIK; nothing fetched |

A failure is never a candidate, so it never hides a value awaiting the steward.

**The inputs key** (`extraction.inputs_key`) names what the extractor reads: the CIK plus the accession of the
newest 10-Q, 10-K, 20-F and 40-F (`PERIODIC_FORMS`, exact form match: an amendment or an 8-K never changes it), plus
`|6-K:<accession>` for the newest 6-K carrying XBRL (`TAGGED_6K`): a press release never changes it, since the
index keeps `isXBRL` (`fact_filing_index.is_xbrl`, migration 0221; older rows NULL, never counted). An attempt records the key from the submissions index it read (every lineage CIK's); the gate
computes the current key from the stored filing index (`fact_filing_index`).

## When a company is due

`extraction.due` is pure; `work_list` calls it for every company on a live card in any workspace.

| Reason | Rule |
|---|---|
| `never` | no attempt exists |
| `new_filing` | the stored index has a periodic filing newer than the one of that form the last attempt read, public for at least `platform_extraction_hold_h` hours; or the CIK changed |
| `retry` | the last attempt was `busy`; or it failed and fewer than `platform_extraction_retry_max` attempts in a row failed on the same key |

Otherwise the company is `up to date`, `held` (a new filing not yet public for the hold) or `waiting` (it failed
`retry_max` times; it waits for a new filing or the steward).

- **Public** is the SEC acceptance, else the end of the filing date in market time; a filing not public now never
  makes a company due (invariant 1). The hold exists because companyfacts lags acceptance by hours, so a same-night
  extraction risks a stale flag.
- **A steward's failed Extract now never counts toward `retry_max`**, so failed clicks (on a stack with no SEC
  User-Agent, say) cannot leave a company waiting. A steward attempt counts for everything else: a `done` one on
  the current filings makes the company not due.
- **The backstop:** a company with no periodic filing has an empty key, so after one attempt it is not fetched
  again until one appears; a company that keeps failing stops after `retry_max` attempts on the same filings.

## Run order

`extraction.work_list` takes due companies in this order: `new_filing`, then `retry`, then `never`; within each,
pen-only companies last, then most cards first (`platform_values.cards.card_counts`), then ticker. ETFs are left
out (`extractable`: a fund's share count is `fact_fund_shares`). The list also counts what it leaves out
(`withheld_never`, `held`, `waiting`). It runs a fixed number of queries and makes no request.

**Never-extracted companies wait for a backfill.** With `include_never=None`, the nightly's and the onboarding
step's default, `work_list` holds back every never-extracted company until `backfill_applied` is true: a `backfill`
attempt with status `done` exists. A backfill whose every attempt failed, was busy or skipped unlocks nothing, nor
does a `done` attempt of another run kind. The backfill passes `include_never=True`. So the first extraction of the
whole list is the operator's backfill, dry run first, not a nightly.

## One company and a run

`extract_one(conn, company, *, client, wait_s, run_kind)` rolls back any open transaction, fetches with the company
free through the caller's client (the submissions index, then `extract_with_annual_fallback(..., values_only=True)`),
only then calls the machine writer (which takes the company lock and commits), and appends exactly one attempt
row. It never raises for a company; only a failure to write the attempt row propagates. Run twice on the same
filings it writes no second fact or candidate, and the company is then not due.

`run_extraction(connect, work, *, client, run_kind, ...)` walks a work list on one connection, fail-open per
company. Between companies it checks `should_stop()`, the count cap and the time budget; it never starts a company
when the slowest one so far would end past the budget. The rest is `deferred` and stays due. The lock wait defaults
to `ingest_lock_request_wait_s`, so one busy company cannot spend the budget. It returns an `ExtractionRun`
(`to_json()`, `admin_line()`, `attention`). Under the kill switch a `nightly` or `onboarding` run is `off`: nothing
fetched, nothing written (`KILL_SWITCHED`).

## What the machine applies from a filing's own inline XBRL

The extractor re-reads a flagged share count or cash value from the cited 10-Q or 10-K's own inline XBRL when
companyfacts cannot give it ([EXTRACTOR](EXTRACTOR.md)). Four of those cases are AUTO (the operator's decision of
2026-11-26): the machine writer applies them like any AUTO value. Each has its own `ExtractorConfig` dial; a dial off
gives back the flagged offer (`tests/ingest/test_extract_auto_cases.py`).

| Case | Dial (default) | AUTO when |
|---|---|---|
| Cover count | `cover_eps_tolerance` (0.02) | the cover tags its counts at one as-of date, on or after the period end and not after the filing date; every count is a plain class of common stock (no ADR line, preferred class, warrants, total beside its parts or class-less member beside classes; another registrant's count is set aside); every class is weighted 0 or 1 by the filing's own words ([PLATFORM_VALUES](PLATFORM_VALUES.md) "Which share classes count"); the weighted count is within 2% of the same filing's EPS share base for the cited period, and the base tells that weighting apart from every other choice of whole classes |
| Cash behind companyfacts | `cash_auto_companyfacts_behind` (on) | the figures are the registrant's own undimensioned facts and every cash check passes on them, the one-time check on the offered quarter's own reconciliation lines (a derived quarter's derived the same way) |
| Debt-securities tags | `debt_securities_counted` (on) | `DebtSecuritiesCurrent` and `DebtSecuritiesNoncurrent` count like the other investment tags: per role the largest, never a sum |
| Aggregate working capital | `operating_capital_routine` (on) | `IncreaseDecreaseInOperatingCapital` is routine working capital, never `possible-one-time` |

- **Why the EPS share base:** an inline fact wraps the printed number, so the cover and its text are one reading;
  the basic weighted-average count is the filing's independent one. An applied count is dated by its cover, after the period-end candidate the same filing
  queued, so that candidate stops waiting (`tests/platform_values/test_machine.py`).
- **Cash two quarters behind:** the quarter needs the previous 10-Q's own year to date. `extract_for_security` reads
  that document (one more request, cache-first) only when `_needs_previous_quarter` says so. A check that cannot run,
  such as no reconciliation line tagged for the offered quarter, keeps `companyfacts-behind`. This is stricter than a
  current company's derived quarter, whose one-time check has no lines of its own span to read.
- **The debt-securities tags were measured first** on the fork's 1,341 applied cash values (2026-11-26): one
  changed, AUPH (45.8M to 486.5M, its short-term investments line), and no double count.
- **Changing a dial** moves the editions fingerprint (`domain/config.py` is an engine source): the next editions
  nightly runs a trial.

Two guards keep a cash-like tag on a line that is not cash out of any cash value, AUTO or not (the fork audit of the
18 applied on 2026-11-26 found two such; `tests/ingest/test_extract_cash_guards.py`):

| Guard | Dial (default) | Not counted |
|---|---|---|
| Equity | `investments_equity_guard` (on) | a counted investment tag whose non-zero value equals a same-dated equity-securities balance of the registrant (`_EQUITY_SECURITIES`); the note names both. CNP: 425M of AT&T, Charter and WBD stock tagged `MarketableSecuritiesCurrent` |
| Statement | `investments_statement_guard` (on) | with the raw document, a counted investment tagged outside the statement tables (those holding the cash fact or a balance-sheet total on the cash date) and only in a deferred-tax table; flagged `investments-unconfirmed` when that lowers the figure. LEXX: 349,120 on a deferred-tax row |

- **Why the statement guard is narrow:** "anywhere outside the statements" moved 18 of 100 replayed applied values
  (13 to FLAG), mostly debt securities a filer tags only in its investments note or in prose while the balance sheet
  prints them inside a broader line. A deferred-tax row is never a balance.
- **It cannot run** when no table holds the cash fact (statements laid out without tables): the value is as before.

One more cash dial ships **off**: `one_time_cash_positive_quarter` (`tests/ingest/test_extract_burn_flags.py`). On,
a quarter that generated cash while its year-to-date pace burns is `possible-one-time` too, the passage on the printed
year-to-date operating cash flow. An inflow booked in net income (XNCR's milestone revenue, LEXX's tax credit) moves no
reconciliation line, so the line check cannot see it. On, an applied AUTO value of that shape becomes a queued FLAG,
which reverses the operator's ruling that the pace is a visible caveat, never a queued flag: turning it on is the
user's call. The pace caveat is the same either way.

## The nightly step

`pipeline/nightly_extraction.run_nightly_extraction` runs late in the nightly pass
(`pipeline.daily._run_daily_pass_locked`): after every thesis's call of record is committed, the run artifact is
finished, the health page sent and the passenger legs run, so the call of record cannot move. It runs on live
passes only (a `--no-live` pass records `skipped: no-live`) and never raises into the pass: a fault is a
`status: error` block, never a failed pass or another exit status (`tests/pipeline/test_daily_platform_extraction.py`).

- **Budget** (`leg_budget`): the smaller of `platform_extraction_budget_s` and what remains of the pass's limit
  (`cron_run_timeout_s`) minus `MARGIN_S`. At zero it is `no time left`; the due companies wait a night.
- **Client:** a recurring `EdgarClient` (the recurring lane of the global SEC budget), built only when a company is
  due.
- **Output:** the pass artifact's `platform_extraction` block. The Admin status line
  (`AdminStatusOut.platform_extraction`) shows the newer of that block and the newest file in
  `data/extraction_runs/`, with no database read. It is loud (`attention`) when a company or the run failed, a
  company waits after repeated failures, or never-extracted companies are held for a backfill.
- **By hand:** `python -m pipeline.nightly_extraction` shows the work list and the budget; `--apply` runs it;
  `--no-live` makes the client cache-only. It refuses inside the nightly window or while a pass holds the
  call-of-record lock, stops between companies if either begins, and writes its summary to `data/extraction_runs/`.

## The onboarding job's step

New companies get their values from a step of the onboarding job (`pipeline/onboarding._extraction_step`), not a
leg. Why: a fast-laned promote and a company already on another card never pass through a leg of the job, and a
leg would fetch under the company lock. The step runs after the queue's batch, under the job's lock, once every
company lock is released. It takes only `never` companies from `work_list` (subject to the backfill gate), at most
`platform_extraction_onboard_max_names`, through the batch's recurring client, with what is left of the batch's
time budget. It stops between companies on the nightly window or a running pass and is off under the kill switch.
A company with a new filing or a retry is left to the nightly (`left_for_nightly`).

The step is fail-open: a fault is one failed line, and the batch's names, counts, stop reason, artifact and exit
status, the onboarding queue and every thesis stay as without it (`tests/pipeline/test_onboarding.py`). A run that
attempted a company writes `data/extraction_runs/`; `python -m pipeline.onboarding --status` shows the newest. The
sidecar's `onboard_loop` (`backend/scripts/daily_cron.sh`) fires the job outside the nightly window, so a promoted
company gets its values from the next onboarding run or the nightly.

## The backfill

`python -m pipeline.extract_values` extracts every due company by hand: `work_list(include_never=True)`, then
`run_extraction(..., run_kind="backfill")`. It is never scheduled. Flags: `--help`.

- **The dry run** (the default) reads the work list on a read-only session and the EDGAR cache on disk; it builds no
  client, makes no SEC request and writes nothing. Per company and in total it shows what a real run would fetch
  live and read from the cache by the client's own rules, with byte bounds and the request time at the global SEC
  rate, and prints what it cannot know without fetching (`CANNOT_KNOW`).
- **`--apply`** takes advisory lock 7 (`pipeline.run_lock.LOCK_ID_EXTRACTION`, one backfill at a time), refuses
  inside the nightly window (`onboarding.window_bounds`) and while a pass holds the call-of-record lock (a probe,
  never a take), and re-checks both between companies. One recurring `EdgarClient`. Resumable: a finished company
  is no longer due, and a run with nothing due writes nothing. `--max-names` and `--budget-s` bound it; `--ticker`
  scopes it, and a ticker not on a live card (or an ETF) refuses the run. It writes a run file and says whether the
  backfill gate is open before and after.
- **`--no-live`** is cache only: the client never reaches SEC and serves stale copies. A company whose documents are
  not all cached gets an `error` attempt, `not cached`, and stays due until `retry_max` such attempts. This is how a
  fork, which holds prod's EDGAR cache but no SEC User-Agent, rehearses.
- **The rescan** (`--rescan awaiting`) walks `extraction.rescan_list` instead: every company whose newest candidate
  of either value is an undecided flag the steward's queue lists (`state.awaiting`: awaiting, or pending beside a
  value), whatever `due` says. It leaves out, and counts, ETFs, companies on no live card, and a company whose other
  value's newest candidate a standing steward decision closes (approve, correct or dismiss), since a changed
  candidate would re-queue over it (the dry run names them). The machine writer keeps every other
  decision standing: an identical candidate writes nothing, a steward's value of the same filing is
  `already_on_file`, and a pinned company gets a `pinned` candidate. Attempts carry run kind `backfill`. A
  re-extracted company still waits, so a rescan resumes with `--since`, which skips a company with a `done` attempt
  since that instant; a stopped or bounded rescan prints the instant.
- **The annual rescan** (`--rescan annual`, `extraction.annual_rescan_list`): every annual-path company on a live
  card, the share count only (`WorkItem.fact_types`), whatever `due` says. A newer count waits beside an approved
  value, never over it. First run: the dry run, then `--apply
  --max-names 50 --budget-s 900` outside the nightly window, resumed with `--since`.

| Exit | Meaning |
|---|---|
| 0 | ran (failed companies are listed, not fatal), nothing due, or the dry run |
| 1 | could not run: a live run with no `ALPHADECK_USER_AGENT`, or no database |
| 2 | a bad argument |
| 75 | refused or stopped by the window, another backfill or a running pass; the rest stays due |

Tests: `tests/pipeline/test_extract_values.py`, `tests/pipeline/test_extraction_run_log.py`.

## Verifying an extractor change

An extractor or machine change ships only after it is shown not to create or hide an error: a flag is better than
a wrong value marked correct, and a fix that removes a flag without proof is not a fix. The verify kit,
`python -m pipeline.verify_values`, is how that is proven. The operator runs it on dev; it is read-only except the
audit's `--apply`. Flags and exit codes: `--help`.

- **`snapshot`** runs one checkout's extractor over every company on a live card plus every company with a stored
  value, candidate or decision in the data tenant (ETFs are excluded and named), through
  `extract_with_annual_fallback` on a cache-only client: no SEC request, and a snapshot that made one exits
  non-zero. Per company and value type it records the extractor's fact (every field), the machine's plan
  (`machine.plan`, which applies the annual share-count rule, so AUTO means what the machine would apply) and what
  the machine would do now on the read-only state. Per company: its status (`ok`, `not-cached`, `no-cik` or
  `error:<Class>`) and every cache file read, with size and mtime. The header carries a hash of the extractor's and
  the machine's sources. A companyfacts 404 cached on disk reads as the 404 it records (the cover-only path).
- **`compare`** reads two snapshots taken for the same `--today` (it refuses two days) and the answer key: each
  standing steward approve or correct whose fact is shown now (a superseded one is kept and labeled), the standing
  dismissals, and the candidates the steward worked. A reading matches an answer by the accession in its
  `source_ref`, else by its date, and must equal it exactly: the share count with its ADS divisor, or the cash and
  burn (and the currency when the answer records one). Every company and value type gets one class
  (`verify.CLASSES`). The LOUD ones are `AUTO-ON-DISMISSED`, `DIFFERS-AUTO` (a silent error), `NEWER-FILING-AUTO`,
  `LOST`, `FLAG-REMOVED`, `FLAG-TO-AUTO`, `NOTHING-TO-AUTO` and `UNBASED-AUTO` (B applies a value where A has no
  comparable result; both only when B's `would_now` is an apply; each checked by hand against its filing) and
  `AUTO-TO-AUTO-NEW`; any exits 3. `would_now` reads the snapshot's database, so take both snapshots before B's
  code writes there: a value B's code already stored reads as on file and goes quiet. The rest are
  `AUTO-TO-FLAG`, `DIFFERS-FLAG`, `MATCH` (a count only), `INPUTS-DIFFER` (a cache file both read changed),
  `MOVED`, `UNCHANGED` and `UNCOMPARABLE` (not cached, no CIK, an error, or missing from one snapshot, and B applies
  nothing). Equal code
  hashes print a warning. It writes `.md`, `.csv` (every row) and `.json`.
- **`audit`** re-reads every share count shown today against its own filing and companyfacts in the cache and
  lists what rule zero names: an unproven ADS ratio of 1, an OTC ADR's shape, one class of several or an unweighted
  class sum (rows stored before class weighting), an annual count no statement confirms (at the extractor's
  rounding rule), a count the cover does not print, a value past the extractor's age limit and an unbacked
  V1 value (each check: `platform_values/audit.py`). `split-listed-at-acceptance` (HIGH) finds a count stored with
  no basis before the writers held one whose split was listed at its acceptance; the steward Fixes it, stating the basis. A cover-tag-only AUTO is counted, not loud; a value whose
  documents are not cached is listed unaudited.
- **The cited document** is read from the cache only: `forms/<accession>/<document>`, else the same document inside
  the filing's cached complete submission (`forms/<accession>/<accession>.txt`, matched on its `<FILENAME>`: exactly,
  else ignoring case when one document alone matches), read as if cached on its own. A `source_ref` that names the
  filing's folder reads the first `<DOCUMENT>` as the primary document and says so in an INFO `cited-folder`
  finding; a first document with no file name, or typed `EX-` or `GRAPHIC`, is not taken. When unsure, the value
  stays unaudited and never gets another document. Its reason says, for example, "filing not in the cache", "the
  filing is cached but does not contain <doc>", "the filing holds more than one document named <doc>", "the
  filing's primary document cannot be identified", "unreadable (incomplete submission)" (no closing
  `</SEC-DOCUMENT>`, unclosed `<DOCUMENT>` blocks or an unclosed `<TEXT>`), or a bound passed. The steward's filing
  reader's bounds hold (`ingest/edgar/cached_filing.py`: a text document under its byte limit; a submission under
  four times it). Why: many filings are cached only whole, by the split and 13D readers.
- **The steward check** re-reads every steward-set count with this checkout's extractor, as `snapshot` does, and
  matches it as `compare` does (exact count and ADS divisor). LOUD: `DIFFERS` (HIGH), `UNCONFIRMED` (no value, or
  the steward's document is newer) and `NEWER` (no candidate of the newer filing waits, or the one that waits reads
  other figures). Listed: `CONFIRMED-FLAGGED`, `NEWER-IN-QUEUE` (the waiting candidate carries the reading's figures). Quiet: `CONFIRMED`. `UNCHECKED` is unaudited. Structural findings are quiet only when confirmed.
  A `DIFFERS` with the same count names what differs (the ADS status or ratio, the share basis or the day the ratio
  was read) instead of printing the count twice.
- **Must see** sits on top of the loudness and changes no severity and no loudness (`must_see`, `attention`); the
  key changes only on a row carrying `vendor-gap`, whose key includes the two compared numbers. A loud value is MUST
  SEE when the number shown may be wrong: a `DIFFERS`; an unsettled `split-listed-at-acceptance`; any other HIGH
  finding; a statements gap (`statement-disagrees`, `statements-recheck-disagrees`) over 5% of the statement's
  figure, or not measured; a `vendor-gap` ([VENDOR_SHARE_CHECK](VENDOR_SHARE_CHECK.md#where-it-shows)). A split
  finding is settled as pre-split only by two numbers: the current version of the company's newest other stored
  period accepted before the split's first listing is within x0.5 to x2 of the count, the split moves a count at
  least 5 times either way, AND the Massive.com comparison of the count agrees (no reading, not comparable or
  differs: it stays must-see). The finding stays, listed as settled with both. It is audit loudness only: the
  writers' hold and the steward's refusals are unchanged. "Needs a reader" lists values no machine evidence can
  confirm or contradict, when nothing is must-see: a class sum the extractor cannot weigh (an `UNCONFIRMED` with no
  value on a row with `class-sum-unweighted`), `first-of-multi-class`, and a cover that prints counts of which
  neither one nor their sum is the value; each row says which. Every other loud value is quiet. The 5% and the
  continuity bounds are proposals awaiting the operator's sign-off (`STATEMENT_GAP_MUST_SEE_PCT`,
  `SPLIT_CONTINUITY_RATIO`, `SPLIT_CONTINUITY_MIN_FACTOR`). The Markdown lists each loud value once: MUST SEE, then
  Needs a reader, then settled and quiet; its header counts each, and they add up to the loud count. The CSV and
  JSON carry every row with `attention` and its reason.
- **`--apply --as <steward>`** (the operator's, after a backup) raises one audit finding per loud value as that
  steward, note opening `Audit: [key <hex>]`; no allowance, no Slack message, no value changed (invariant 10). It
  refuses in the nightly window and during a pass, and skips, printing why, a value with an open flag or finding,
  or one kept after a finding on its current fact whose key is unchanged ([VALUE_FLAGS](VALUE_FLAGS.md#audit-findings)).

Both checkouts run as one-off containers of the dev image on the dev network, with the checkout's `backend` mounted
read-only over `/app`, the dev database URL and the dev appdata volume read-only (the EDGAR cache, refreshed from
prod by the `dev-stack` skill). The baseline is a checkout of `main` that has the kit; the change's branch must
carry it too (a branch without the `today=` seam on `extract_with_annual_fallback` fails at start). A discovery
change still re-scores recall (`recall-rescore`).

Tests: `tests/platform_values/test_verify_classify.py`, `test_verify_snapshot.py`, `test_verify_audit.py`,
`test_verify_audit_steward.py`, `test_audit_cited_document.py`.

## Settings and the kill switch

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_PLATFORM_EXTRACTION_MAX_NAMES` (companies per nightly run; 0 is the kill switch) | `domain/settings.py` | yes, backend and cron |
| `ALPHADECK_PLATFORM_EXTRACTION_BUDGET_S` (the nightly step's wall time) | `domain/settings.py` | yes, backend and cron |
| `ALPHADECK_PLATFORM_EXTRACTION_ONBOARD_MAX_NAMES` | `domain/settings.py` | yes, backend and cron |
| `ALPHADECK_PLATFORM_EXTRACTION_HOLD_H` | `domain/settings.py` | yes, backend and cron |
| `ALPHADECK_PLATFORM_EXTRACTION_RETRY_MAX` | `domain/settings.py` | yes, backend and cron |

Compose's fallbacks must equal the Settings defaults (`tests/domain/test_settings.py`). The kill switch stops the
nightly step and the onboarding step, never a backfill or Extract now. Both stopped steps run in the cron sidecar,
so a change reaches them through `scripts/deploy.sh --env-only cron`; the backend reads these settings only for
Extract now and the steward's due note. The nightly window, the onboarding batch budget and the pass timeout belong
to the nightly pass and the onboarding job ([FEED_LOOP](FEED_LOOP.md)).

## Known limits

- A company whose last attempt is `done` on the current filings is not retaken until a new periodic filing, even
  when the value shown is older (`older_than_on_file`); the steward presses Extract now.
- The gate reads the stored filing index, which can lag the submissions index by a night.
- The dry run's cost is an estimate.
- ETFs are not extracted (`extractable`).

## Related

[PLATFORM_VALUES](PLATFORM_VALUES.md), [EXTRACTOR](EXTRACTOR.md), [FEED_LOOP](FEED_LOOP.md),
[ADMIN](ADMIN.md), [DATA_SOURCES](DATA_SOURCES.md) (the SEC budget and cache rules).
