# Ingest: the per-company legs

`pipeline/ingest_thesis.py` loads the facts the detectors read for each resolved member of a thesis's basket:
Form 4 and 4/A, 8-K items, 13D/G, the filing index, prices and ETF fund shares. Fundamentals load in a
separate step. Every fact goes to the shared DATA tenant. The machine runs it: step 1 of the nightly pass
([FEED_LOOP](FEED_LOOP.md)), the background load after a basket write, the onboarding job for cold names, and
the operator's CLI. Read this doc before you change a leg, the price write path or onboarding. What each SEC
filing family stores and how amendments resolve: [FILINGS](FILINGS.md). Vendors, the SEC budget and cache
freshness: [DATA_SOURCES](DATA_SOURCES.md).

## Code

| Piece | Module |
|---|---|
| The per-thesis walk, the legs, `NameResult` | `pipeline/ingest_thesis.py` |
| Concurrent fetch ahead of the serial writer | `pipeline/fetch_ahead.py` |
| Form 4, 4/A, 8-K, 13D/G, filing index | `ingest/edgar/` (`form4.py`, `form4a.py`, `form8k.py`, `schedule13.py`, `submissions.py`) |
| Price leg | `ingest/prices/ingest_security.py`, `source.py`, `settle.py`, `split_normalize.py`, `restatement.py`, `vendor_read.py` |
| Benchmark tape | `pipeline/ingest_benchmarks.py` |
| Fund shares | `ingest/funds/` |
| Fundamentals | `ingest/fundamentals.py`, `ingest/edgar/companyfacts_gate.py`, `pipeline/ingest_fundamentals.py` |
| Company write lock | `db/write_lock.py` |
| Skip kinds and the tally a leg reports to | `skips/kinds.py`, `skips/tally.py` |
| Skipped-filing diff and baseline | `pipeline/ingest_skips.py`, `pipeline/cron_run_log.py` (`previous_ingest_skips`) |
| Cold-name onboarding | `pipeline/onboarding.py`, `pipeline/onboard_retry.py`, `domain/onboarding.py`, `pipeline/split_history.py` |

## How it works

### The legs

Each member's legs run in this order, under its company lock:

| Leg | Writes | Incremental by | A failure |
|---|---|---|---|
| Form 4, then its 4/A leg | `fact_insider_txn`; `insider_amendment`, `insider_amendment_link`; held rows in `insider_txn_hold` | Accessions already stored or held (`form4.existing_accessions`) | One unfetchable or unparseable filing is skipped and counted (`form4_skipped`), never stored, so it is retried; anything else fails the leg |
| 8-K items | `fact_corporate_event` | Append-if-changed: an accession whose form, items and filing date match its latest stored version appends nothing | Fails the leg |
| 13D/G | `fact_activist_stake` | Append-if-changed: an accession whose form, filing date, filer and percent match its latest stored version appends nothing | Fails the leg; a 13D-family filing for another subject is skipped and counted, and taken off the company if a failed read had stored it; a filing whose filer cannot be read is stored with a NULL filer and counted |
| Filing index (display only) | `fact_filing_index` | Insert-only by accession | Recorded on `filing_index_error`, never a name error |
| Split detection (nightly only) | `security_split` | One check per company per pass | The detector's fault, never a name error |
| Price | `fact_price_eod` | Bars after the latest stored, plus restated bars ([The price write path](#the-price-write-path)) | Fails the leg |
| Fund shares (ETF sleeves only) | `fact_fund_shares` | An unchanged `(date, count)` sample appends nothing | Fails the leg; on a live nightly the source's read is fetched ahead on one thread ([FEED_LOOP](FEED_LOOP.md), "Fetch fund share counts ahead") |

The 8-K, 13D/G and filing-index legs read the same cached submissions document the Form 4 leg just read, so
they add no enumeration request. The filing index is display only: no detector reads it and the replay mirror
leaves it out (`db.bitemporal.DISPLAY_ONLY_FACT_TABLES`), so its failure can never withhold a call.
Fundamentals run per thesis as the nightly's step 1b, filing-gated, under each company's lock; a fault is
recorded on the thesis's `fundamentals_error` and never costs the record; the due `companyfacts` documents are
pulled on a pool first ([FEED_LOOP](FEED_LOOP.md), "The fundamentals prefetch"). The nightly walks each company once
per pass ([FEED_LOOP](FEED_LOOP.md), "Walk each company once").

### Write rules

- **Exact membership** (invariant 11): each member resolves by its stored `security_id` through `master.get`,
  never a fresh fuzzy match. An unresolved member is skipped; a placed id missing from the master is reported.
- **One tenant for facts** (invariant 12): every leg writes `DATA_TENANT_ID`, never the thesis's workspace, so a
  company held in two workspaces is ingested once.
- **Honest stamps** (invariant 1): `recorded_at` is the database's `now()`, never backdated. `valid_from` is the
  date the fact became public; the 8-K, 13D/G and revenue legs date a row by its trusted SEC acceptance (rule
  `2026-11-filings-dated-by-acceptance` in `domain/rule_log.py`; [FILINGS](FILINGS.md)).
- **Per-leg isolation:** each leg runs in its own try, commits on success and rolls back on failure. A failure
  is captured on the name's `NameResult` (`error`, and `leg_errors` by leg) and the walk goes on; one bad name
  never stops the others.
- **The company lock:** the walk tries every company first, defers a held one to the end, then waits
  `ingest_lock_wait_s`. A company still held is not ingested by this writer (`lock_busy`, naming the holder).
  It is not an error, so it never withholds a night; the nightly stamps that thesis `ingest_fresh=false`, the
  new-member ingest job reports a failed job and the CLI exits 1. Lock order and ids: [FEED_LOOP](FEED_LOOP.md).
- **A leg reports a skip and writes nothing:** each filing a leg does not store goes to the name's skip
  tally by kind (`skips/tally.py`), with its form, filed date and, for a filing about another company, that
  company's CIK. So does a Form 4 stored without an undated trade, or a 13D/G whose stake does not read.
  The leg prints no line. The edge decides: the nightly pass prints a line only for a filing
  that did not skip the same way in its thesis's last covering pass, then one quiet line per kind; the CLI and
  the new-member load print every one. A leg that fails keeps none of the skips it reported. A listed filing
  date goes through `skips/dates.py` (`filed_or_report`), so a filing left out for its date is on the tally.
- **A held insider row:** a Form 4 row with an impossible transaction date is written to `insider_txn_hold`
  in the leg's transaction instead of `fact_insider_txn`, and its line prints once. How the read counts it:
  [FILINGS](FILINGS.md).
- **Idempotent:** a re-run of a current name writes zero rows; tests count the table.

### Fetch-ahead

A live walk is latency-bound, so `pipeline/fetch_ahead.py` runs a pool of `ingest_fetch_concurrency` workers
that make each upcoming company's vendor reads ahead of the writer: its submissions index, its new Form 4 and
4/A documents, and its price pull, at most twice the pool size in companies ahead. The writer still walks the
basket in order on its one connection, under each company's lock; no worker touches the database.

The contract: a fetched read is the writer's first read of that key, made early. Its outcome, document or
exception, is handed to the legs in place of their own first read (`ReplayingEdgar`, `ReplayingPrices`), so the
legs see identical inputs, write the same facts and raise where the serial read would have. The walk stays
serial wherever a handoff could be ambiguous: a company's second basket row, a CIK or price symbol already
fetched, a company the lock deferred, a `--no-live` walk, and `ingest_fetch_concurrency = 1`, the kill switch
(an env-only cron deploy). The settle guard judges a handed-over pull at the instant the worker started it.
Cache files are written atomically (`ingest.write_atomic`). `tests/pipeline/test_fetch_ahead.py` proves serial
and concurrent walks write identical rows in every table, identical results and the same set of requests.

Every SEC request draws from the one global SEC budget and every Yahoo request from the process-wide gate;
`ingest/http.py`'s `polite_get` adds jittered backoff on 429 and transient 5xx ([DATA_SOURCES](DATA_SOURCES.md),
"EDGAR etiquette").

### Freshness

A recurring pass must never serve itself a stale cache. The nightly builds its EDGAR client with the recurring
TTL (`ingest.edgar.client.RECURRING_CACHE_TTL_S`) and passes `force_refresh` to the price leg; on that client
`companyfacts` is filing-gated, and immutable `forms/` documents cache forever. A filing document sits under
`forms/<accession>/<document>` when it was fetched on its own; the split reader and the classic-era 13D reader
fetch the complete submission and cache it whole as `forms/<accession>/<accession>.txt`, every document inside it
(`ingest/edgar/submission.py` splits it; the radar's filing-term matcher, `radar/matcher.py`, keeps its copy as `full.txt`). A cache-only
reader may look for a document in either (the share-count
audit does: [PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md), "Verifying an extractor change"). A standalone
`pipeline.ingest_thesis` and the Workbench keep the interactive TTL. The key classes, the interactive versus
recurring rule and the filing gate: [DATA_SOURCES](DATA_SOURCES.md), section "Cache freshness".

### The price write path

One implementation, `ingest.prices.ingest_security.ingest_bars_for_security`, serves the nightly, the CLI and
the steward's Workbench pull. The interactive pull stays cache-first; the nightly force-refreshes. The vendor
sits behind `ingest/prices/source.py`'s `PriceSource` ([DATA_SOURCES](DATA_SOURCES.md)). In order:

1. **Settle guard** (`settle.withhold_unsettled`): a bar for day d is stored only once the market clock passes d
   at `price_settle_time`. Why: a pull during the session returns the session so far, not a close. A withheld
   bar is dropped from both the new tail and the restatement compare, and the next settled pass appends it, so
   nothing is lost. The self-audit checks the table every night ([FEED_MONITORS](FEED_MONITORS.md)).
2. **No-session days** (`settle.withhold_closed_days`): a bar dated a weekend or NYSE closure
   (`domain.trading_days.is_scheduled_day`) is never stored. Bars stored before this rule stay, and
   `signals.base.window_prices` skips closures on read.
3. **Vendor gaps** (`gap_fill.py`; the nightly and `pipeline.fill_price_gaps` only, never the Workbench pull): a
   session the vendor served no close for joins the pull as Massive.com's raw bar when Massive.com traded it, it
   is on or after the newest split in force's first session (the raw bar is already on the list's scale) and
   before any pending split's, and the scope allows it. Scope `split`: within `price_gap_fill_split_sessions` of
   that first session, or while the vendor has served nothing since it. Scope `tonight`, the default: that, plus
   tonight's session for every company. Scope `all`: every such session. Why: Yahoo nulls sessions around some
   splits (SNDK, SCNI), and on some nights serves tonight's bar with no close for much of the market. `tonight`
   leaves a tape already `tape_stale_days` old to the steward: one new bar would clear the stopped-tape flag over
   a hole. A company whose Yahoo pull fails outright is not filled: the leg fails first. A vendor or
   stored bar is never replaced. Each fill's provenance is a `price_bar_fill` row (migration 0217), never split
   evidence; a later vendor close re-versions it in step 5, unless it is protected
   ([below](#protecting-a-massivecom-bar)). Tonight's session reads the nightly's grouped day (one with no bars
   is a failed read, never cached, so a later pass that night asks again);
   an older one is one range read, at most `price_gap_fill_max_names` a night, the rest deferred. Admin counts
   tonight's fills ([FEED_MONITORS](FEED_MONITORS.md), "Missing closes"). The previous session's hole is filled too,
   from its file read again ([below](#reading-the-previous-session-again)). A session whose
   Massive.com row cannot be read stays empty and is a `price_fill_unread` row on Admin's Skipped filings card.
   A Yahoo close of zero or less counts as no close: the reader (`eod_loader.parse_yahoo_chart`) refuses it for
   every caller, so the session is filled here like any other blank and a close already stored stays. Each
   refused session is a `price_close_refused` row on the same card (`ingest/prices/refused_close.py`), SPY's and
   IWM's included; a bar no pass would store (unsettled, or on a day with no session) is not counted. A refusal
   met by the onboarding job or a Workbench pull reaches the card with the next nightly.
   Both readers check a bar's open, high and low before it is stored (`bar_range.checked_range`): one that is zero
   or less, or not a number, is left blank; a high below the low, or a close outside the range by more than the
   larger of a cent and 0.5% of the close, blanks all three. The close and volume stay, and no figure is guessed.
   Each such session is a `price_range_refused` row on the same card, under the same rules, and names whose bar it
   was; Yahoo's is not listed for a session Massive.com's bar holds. When the price leg fails after its pull, both
   kinds are still listed: of the ranges, Yahoo's, and Massive.com's once the bars to write were chosen. A stored
   bar keeps its figures, because only a changed close or volume writes a version.
4. **Split normalization** (`split_normalize.py`): each vendor bar dated before a split in force is put on the
   split list's scale before storing. A run of bars is rescaled only when the store's own boundary proves the
   step is the vendor's, never on a read alone, because a genuine vendor re-base of a raw store reads the same
   as a doubled split. A company's first night after a split puts its history on the new scale; that night the
   vendor's own post-split bars stand in for stored ones after the step, so history the vendor serves raw again
   beside a late first post-split bar is still put back on the new scale. The first night moves the whole
   company: a stored pre-split bar the vendor does not serve that night (a null close, a date older than its
   window) is rescaled from the store (`Normalized.from_store`). Counts ride `BarsResult.split_normalized`; a
   divide-back is named whenever it changes. Bars whose scale nothing settles are taken as served and reported
   (`BarsResult.scale_unread`, the `price_scale_unread` row on Admin's Skipped filings card); a first history the
   onboarding job loads prints its line in that job's log only. Stored bars off the list's scale are repaired with
   `pipeline.repair_split_basis` (the `data-repair` skill).
5. **Restatements** (`restatement.py`): bars in the vendor pull's newest three sessions use the exact compare, so late
   volume lands. An older bar re-versions only when its close or volume moved past the module's tolerances. An
   older set whose every bar returns to a value the store already replaced is a revert and is held whole until
   a pull on a later market date agrees; a value the store never held applies at once, so a genuine re-base is
   never held back. Why: vendor flips back to an unadjusted basis mostly persist, and the hold keeps a one-night
   flip out of the tape. The pending hold is an operational row in `price_restatement_hold` (migration 0047);
   `fact_price_eod` stays insert-only. A hold is never silent: `price_bars_held` on the artifact and one quiet
   line.
6. **One scale or nothing** (`split_guard.py`): for a split on its first night, or one the store reads raw at,
   the pass's writes dated before the split are all or nothing. The tape as it would stand after the pass must
   read the split as applied, hold no split-sized step anywhere before it, pass the split-basis monitor
   (`pipeline.split_basis`) on its window and leave no split-sized step at a first session or at an edge the
   pass drew. No raw prints are read; the factor is the list's. Why: a pass that moves part of a history leaves bars a split off on both sides of the split,
   and every view reads them (Yahoo nulls sessions before a split too, not only after). A pass that passes
   writes its pre-split bars at one stamp and leaves a provenance file in the repair tool's format, so
   `python -m pipeline.repair_split_basis --revoke STAMP` puts them back; it writes no `data_repair` journal row
   (nightly data flow, not a repair). A pass that fails writes none of them, neither its own rescale nor the
   vendor's re-base, still appends the post-split bars, and names the company with the reason and the repair
   command (`BarsResult.split_refused`), every night until the repair tool fixes it. The pass summary names a
   first night only when bars moved, and a vendor that re-based its own history as a vendor re-base
   (`BarsResult.split_vendor_rebased`).
7. **Append:** new and restated bars go in as new versions stamped now; a split's pre-split bars from step 6
   share one stamp of their own.

The benchmark leg (SPY, IWM) stamps `recorded_at` from the database clock and compares exactly over the newest
`benchmark_restate_window` settled sessions; older benchmark bars are never re-versioned by a pass. In the
nightly it runs after the grouped day is read, and a close Yahoo lacks tonight is filled by step 3's rule and
provenance from that file alone, never a range read. It feeds the display relative-strength column, the
Scoreboard's IWM comparison and the dashboards, never a call.

Fundamentals are stamped at the database clock once per company batch and dated by their filing; the table's
natural key is one version per filing plus re-parses (migrations 0057, 0060), and
`db/bitemporal.first_knowable_versions` picks the latest filing. Of a filing and its amendment with one filing date
the amendment is stored (`ingest/edgar/filing_order.py`, the order every companyfacts reader uses; SEC lists the
two in either order). A revenue figure dated by its acceptance keeps both when they became public on different days.
A stored revenue original is superseded by its amendment; a stored share count is not. Rules:
[DATA_SOURCES](DATA_SOURCES.md).

### Reading the previous session again

Massive.com revises a session's file after the nightly's read, mostly the volume. So each pass asks once more for the
previous session's file (`tape_crosscheck.fetch_reread`, one request, while `price_gap_fill` is not `off`; the
session before the as-of on the market calendar, so Monday reads Friday's) and brings what was stored from it up to
date (`ingest_security.plan_reread`, reason and counts in `gap_fill.py`):

- **A stored Massive.com bar** whose close or volume differs at all gets one new version (by 0.5% or 5% when Yahoo
  returned no bars; open, high and low alone never write one) and its own
  `price_bar_fill` row: the re-read's raw values, factor 1, the fill's own reason. This holds under every fill scope.
  The bar stays protected. A new Yahoo pair is recorded beside it only when either close moved 0.5% or Yahoo's volume
  5%; otherwise the older pair stays, and its Massive.com close can be the first read's. A bar whose newest version is Yahoo's, or that Yahoo's replaces tonight, is never touched.
- **A hole** (a symbol that was not in the first read) is filled under scopes `tonight` and `all`, from this file only
  and under step 3's refusals, with reason `reread`. It is not counted among tonight's fills.
- **Left alone:** a session with a split in force after it, a bar whose fill row carries a split factor, and a company
  with an unlisted move counted tonight on any protected bar (`split`: the raw file may be on another scale, and a
  new version would hide the move; protection on only, and only updates, not late fills); a symbol with no trade in the
  re-read (`no_bar`); a stored Massive.com bar whose company's price step failed (`skipped`).

The re-read is kept beside the first read (`<session>.reread.json`), so what the first night saw stays on disk.
`MassiveBarSource` alone chooses: every reader of a session's file gets the re-read when there is one, else the first
read. A pass run again the same night reads that copy, makes no request and appends nothing, and a pass
run again for that older session takes the re-read copy as its own file. A read that fails, or
comes back empty, changes nothing, keeps nothing and never pages. A file never read on its own night is read for the
first time here: it fills holes, updates only a bar a range read stored near a split, and the line says so.

An updated bar is a correction: it counts from when it was stored, so a replay as of the first night still sees the
first volume (except for a bar dated before a later listed split, whose every version counts from its session's
settle). A late fill is a first version and counts from its session's settle. A recorded call never changes; a later
night's call reads the new volume.

Counts are on the run record (`massive_reread`, `pipeline/massive_reread.py`) and one quiet line on Admin
([ADMIN](ADMIN.md)). Not covered: a revision Massive.com makes after this second read, a company no thesis walked
tonight, and, after several missed nights, any session but the latest previous one. With protection off, a later Yahoo
close that matches the first read but not the update reads as a revert, and step 5 can hold it one night.

### Whose bar tonight's session gets

`price_session_source` (`yahoo`) says which source is asked first; the other is the check. One pure rule decides,
`ingest/prices/session_pick.py`, over an ordered list of answers, so a third source is one more entry.
`ingest/prices/session_plan.py` gathers the answers for the company leg and the benchmark leg. With `yahoo` nothing
stored, flagged or shown depends on it: the answers are only labeled for the run record.

1. **Each source answers** with a bar, a price alone, or nothing. Massive.com's is its row in tonight's file; no file
   (one with no bars counts as none), no trade, a volume of 0 and an unreadable row are no answer, counted by
   reason. With `massive`, a blank Yahoo close
   is replaced as the check by Yahoo's last price, when that trade was on the session's date at any hour (a thin
   name's last trade can be well before the close). A last price is never stored as a bar.
2. **The prices are put on one scale** (`on_one_scale`). Only a listed split in force is applied, its first session
   within 20 sessions, and only to compare: the gap must be within 3% of its exact factor.
3. **The first source with a usable bar is stored, whole.** Yahoo sends its history again every night, so its bar is
   always usable. Massive.com's is not sent again, so it must be on the session's own scale as served: no bar is ever
   rescaled to be stored. With no Yahoo bar beside it, it must also fit the stored history (not the factor of a listed
   split not in force away from the last stored close) and continue a tape that has not stopped.
4. **The other price is the check**, at `tape_crosscheck_tolerance` and more than a cent.
5. **A gap of 1.8 times or more that no split in force explains is held**: the bar nearer the last stored close is
   kept. When the nearer price has no bar, nothing is stored. When a split came into force since that close, or there
   is none, Yahoo's bar is kept. With `yahoo` the label alone is also `held` for a gap within 3% of a listed split not in
   force, at any size.

| Label | What is stored with `massive` |
|---|---|
| `agreed` | Massive.com's bar; Yahoo's when the file lacks a listed split |
| `disagreed` (a 12% gap, a 44% gap) | Massive.com's bar. The cross-check names it on Admin, as before |
| `one_source` | The bar of the source that answered |
| `held` | The bar nearer the last stored close, or nothing |

**Around a split** (`ingest/prices/split_undo.py`, only with `massive`). Yahoo can re-base its close and its whole
history the evening before a split's first session. Its series is put on the store's scale before anything reads it, so
a listed split moves the stored prices only once it is in force. "In force" is judged on the session priced, not the
clock: a run after midnight is still the night before.

- **Undone.** A listed split that is not in force, its first session at most 2 sessions ahead or already past, has its
  exact factor divided out when Yahoo's closes stand that factor (within 3%) from the stored ones on at least three of
  the newest five sessions and four in five of them. A session already on the new scale is left as it is. The compare,
  the protected bars, Yahoo's recorded answers and the cross-check all read the undone series. An undone bar is
  compared at 0.5% of the close or 5% of the volume in the newest sessions too, so rounding rewrites nothing.
- **In force.** Nothing is undone, and step 6 moves the company. A split under x3 waits for Yahoo's own move, as with
  `yahoo`.
- **Traded, but in review.** Prices never move for a `needs_review` split. In the nightly the price leg first puts
  what it sees to the split list, which may confirm the split by itself
  ([FILINGS](FILINGS.md#split-filings), "Confirmed from prices"). If it does, the split is in force for the rest of
  the pass and the company moves that night. The confirm and the prices are one transaction: a failed price leg leaves
  neither. If it does not, the factor is undone, the real step stays in the stored history, and the company is one
  Admin row a night, naming the first condition that failed, for as long as the stored closes step by about the listed
  ratio there. With no such step the prices are right and there is no row. The card's split-night hold covers a step of
  x3 or more for three sessions.
- **Traded early.** A split both sources show trading before its listed first session is undone too, and stays one
  Admin row a night until its date is corrected.
- **Not listed.** When Yahoo's closes stand 1.8 times or more from the stored ones and nothing listed explains it, its
  history is left out of the pass, days missed before the session included, and the stored history stays. This lasts
  however many sessions have traded since the step, as long as the whole history before it shares the move; a stretch
  inside the history is Yahoo's own repair and is stored. Tonight's bar follows the rule above; a lone bar that move
  away is not stored. One Admin row a night until a split is listed.

- **A Yahoo outage** loses only the check: Massive.com's bar is stored and the fault is counted by its class name. With
  no Massive.com bar, a symbol Yahoo does not list (404), or `yahoo` first, the price leg fails as before.
- **What is written.** A Massive.com bar has its `price_bar_fill` row. Its reason is `session_source` when Yahoo had a
  close or could not be read, which is no missing close; otherwise `tonight`. Yahoo's answer goes to
  `price_bar_vendor_read`. A second run of the night leaves the bar as it is; a Yahoo bar stored earlier that night
  gets one new version.
- **The previous session's re-read** leaves a bar alone when the new close, or Yahoo's own, is a split away from it.
- **What is counted.** The run record's `price_session` block: companies per label, per stored source and per reason,
  companies waiting on a split by case (`splits`), failed Yahoo pulls by class, and the held companies by name. With
  `massive` each company held or waiting on a split is one `price_session_held` row on Admin's Skipped filings card.

### Protecting a Massive.com bar

`price_protect_massive` (off) makes a session stored from Massive.com keep that bar; so does
`price_session_source` set to `massive`, whatever the first switch says (`vendor_read.protecting`). A session is
protected while either is on and its newest stored version has a `price_bar_fill` row, at any age, fills made before
the switch included (`vendor_read.protected_bars`). Its whole bar stays Massive.com's.


**Going back.** With `price_session_source` back on `yahoo` and `price_protect_massive` off, the protection ends. On its
next pull Yahoo replaces each Massive.com bar that differs: any difference in the newest three sessions, and past 0.5%
on the close or 5% on the volume in older ones. The replaced bars stay on record as earlier versions. To keep
Massive.com's bars, set `price_protect_massive` on as well.

**A split moves it with its history** (`ingest/prices/protected_scale.py`), and it stays protected. What the bar
lacks is exact: the splits in force after it, less the ones its fill row's `factor` carries. Only such a listed
factor is ever applied, and only an observed move applies it:

- A first night of x3 or more moves the whole company, these bars with it.
- Otherwise a move is one series read against itself over time: an unprotected neighbor's close now against its
  version when the protected bar's current version was stored, or Yahoo's close for the protected session tonight
  against its last recorded answer. A neighbor that has not moved outweighs Yahoo. Every rescale stores a new version,
  so the same move is never read twice.
- The move must be within the vendor's noise (3%) of an exact product of the splits the bar lacks. The readable moves
  vote, at least three different sessions must agree, and the factor applies to every bar that lacks the same splits.
- Two series standing a split apart rescale nothing: that is an inference, not a move.

The rescaled bars join step 6's judged set and its one stamp; where no guarded split follows them they land with the
pass's own writes. Every other bar stays as it is and is counted on the `price_protected_scale` row of Admin's Skipped
filings card:

| Count (`BarsResult`) | What it means | What clears it |
|---|---|---|
| `protected_unlisted` | At least three different sessions share a move of about 5% or more that no listed split explains | Listing the split |
| `protected_unclear` | The bar lacks a listed split and no observed move says to follow it: Yahoo has not re-based yet, the bar was filled late, Yahoo first priced it after its re-base, or fewer than three sessions can be compared | Yahoo's re-base in the first case; in the others the operator's `pipeline.repair_split_basis`, which can refuse a split as small as 3-for-2 |
| `protected_revised` | The list no longer has the factor the bar carries, because a split's ratio or first session was corrected. Only a first night still moves it | The list having that factor again, or `--revoke` of the pass that rescaled it, where that left a provenance file |
| `answers_unscaled` | Yahoo's answer was not recorded: the scale it answered on is not settled, or it made an unlisted move | A later pull that settles it |

Limits:

- Three or more sessions of one series moving together by about a lacked factor read as that split, whatever moved them.
- A `--revoke` of a nightly rescale is applied again on the next pass while the split is still listed and Yahoo's last
  recorded answer is from before its re-base. Fix the split list first.
- When one split's first night and Yahoo's re-base for another fall on the same night, the bar takes the first-night
  split only and then waits as unclear.
- A split that is revoked or rejected after it moved the prices is not undone. While Yahoo keeps its scale the prices
  stay moved; if Yahoo goes back, the unprotected bars follow it a night later and the protected ones do not, so the
  store holds two scales. Either way the protected bars are counted `protected_revised` every night.
- A benchmark's protected bar is neither rescaled nor counted when the bars beside it are restated; only the
  cross-check shows it.

**A rescaled fill keeps its provenance, whatever the switch says.** The first night, the rule above,
`pipeline.repair_split_basis` and its `--revoke` copy the `price_bar_fill` row to the version they write
(`vendor_read.carry_fills`), its `factor` multiplied. So split evidence never reads a rescaled Massive.com bar as
Yahoo's print, and the cross-check never closes a last-price finding because Massive.com agrees with itself. With the
switch off the stored bars are the same with or without this. A fill rescaled before the copy existed would have no
row; prod had none on 2026-12-25.

- **Yahoo's answer** leaves the pull before step 4 and is appended to `price_bar_vendor_read` (migration 0245): one
  row the first time a live pull covers the session (a null close when Yahoo had none), then one only when a priced
  answer, or the Massive.com close beside it, moves past step 5's older-bar tolerances. The row holds the numbers,
  never a verdict. Its two closes are on one scale, the one Yahoo answered on, so a split since never parts them. An
  answer whose scale is not settled is left out, counted (`answers_unscaled`) and read again on
  the next live pull.
- **Who reads it.** Split evidence reads Yahoo's first print (`detect_splits.tape_at` and its siblings,
  `backfill_splits.tapes_at`). The tape cross-check judges the newest row's two closes and carries a disagreement until it agrees
  ([FEED_MONITORS](FEED_MONITORS.md), "The tape cross-check").
- **Where it is enforced.** `eod_loader.ingest_prices`, the one writer of `fact_price_eod`, raises `ProtectedBar` for
  a row that would replace a protected bar, unless the caller passes `rescale` or `reread` (the
  [re-read](#reading-the-previous-session-again), Massive.com's own newer bar). The callers:

| Writer | A protected bar |
|---|---|
| The price leg: nightly, `pipeline.ingest_thesis`, onboarding and the fast lane, the Workbench pull, `pipeline.fill_price_gaps` | Kept; only a live re-pull records Yahoo's answer. A split rescales it; the nightly's re-read updates it |
| The benchmark leg (`pipeline.ingest_benchmarks`) | Kept, Yahoo's answer recorded; the re-read updates it. Never rescaled: this leg applies no split |
| `pipeline.repair_benchmark_bars` | Kept, reported `protected` |
| `pipeline.seed` | Never reached: it adds only dates with no bar |
| `pipeline.repair_split_basis`, its `--revoke` included | Rescaled, or put back on its prior values, never replaced by Yahoo's; still protected. A `--revoke` of a write that had replaced a fill makes the bar Massive.com's again |

`pipeline.dedup_identical_versions` writes no price; it deletes a version equal to the one before it, unless a
`price_bar_fill` row names that version.

**What it reads each night.** Beside each protected bar, only the nearest stored dates that can decide its scale
(`protected_scale.neighbors`), and Yahoo's recorded answers only for the sessions its pull covers. The cross-check
reads the answers recorded since the last finished pass's own read, by when they were recorded and never by session,
plus every pair still open; it reads them all when that pass made no such read, could not re-check its findings, or
used another tolerance (`tape_crosscheck.beside_since`). Every run record has a `price_session` block
(`pipeline/price_session.py`): the source, the companies whose price leg ran, their seconds, the stored versions and
answers read, and [how the two sources compared](#whose-bar-tonights-session-gets). With `massive` one report line says the same.

### Cold names (onboarding)

A cold name is a company whose history is not loaded (`onboarding.cold_ids`): its `security_onboarding` row
(migration 0059) is queued, in progress or failed, or it has no row and no other live basket holds it. A `done`
row is warm. Its first ingest walks every filing of each leg's forms in the submissions JSON's `filings.recent`
window (`submissions.filings_of`; the legs list no filing from the older pages), which is far too slow for the nightly window, so the history loads outside it. The queue is one row per company on the DATA tenant, `queued`, `in_progress`, `done`
or `failed`, with a per-leg checkpoint (`legs_done`); it is operational state, updated in place, while the facts
it leads to stay append-only.

- **A basket write's lane** (`onboarding.plan_promote`, through `start_member_load`). A Build Studio commit or add,
  or a fund or SPAC attach, enqueues its cold names. With at most `onboard_fast_lane_max` of them, outside the
  nightly window, it takes the fast lane: the background new-member load (`ingest_thesis`, fetch-ahead included)
  loads every new name now and marks each row from its results. A write that adds no cold name takes the fast lane
  at any hour, the nightly window included. Otherwise
  the cold names are queued and the response carries `onboarding` instead of the ingest job. A plain user's fast
  lane spends their daily allowance of new names ([AUTH](AUTH.md), "User-triggered fetches"); without enough
  left, the cold names queue and a warm new name waits for the nightly. A fast lane that cannot start answers the same
  way with `onboarding.not_started`, gives back the units it spent, and the steward's issue log counts it (`member_load_not_started`). A queue fault falls back to loading every
  new name at once. Why the limit: its worst case must finish inside the ingest job's reaper TTL and before the
  window opens (the setting's comment).
- **The job** (`python -m pipeline.onboarding`, fired by the sidecar every `ONBOARD_EVERY_S`). It walks queued
  and in-progress rows that a live basket holds, a resumed row first, then the oldest; a row no live basket holds
  is parked. Per name, under its company lock (tried once; a held company waits for the next run), it runs the
  legs not yet checkpointed, the same leg functions the nightly runs, and commits each leg before its
  checkpoint, so a crash resumes at the next leg. The history legs (Form 4 and 4/A, 8-K, 13D/G) decide `done`;
  the tail legs (filing index, price, fund shares, fundamentals) never block it. A history-leg failure
  re-queues the name; `onboard_max_attempts` failures mark it `failed`, loud on Admin, where the steward's
  Retry re-queues it with its checkpoint. The attempts run back to back, so one short SEC outage can spend
  them all.
- **Parked is not stuck.** Nothing loads a parked row, however long it has waited, so a company nobody holds costs
  no SEC request; adding it to a card starts it. With only parked rows queued the job is alive but writes no run
  record, so an old last run on Admin says nothing is waiting, not that the job died.
- **The nightly's retry** (`pipeline/onboard_retry.py`), late in the cron's live pass and after the calls are
  recorded. It tries names a live basket holds that are `failed`, or still waiting `STUCK_AFTER_H` (24) hours after
  they were queued: at most `MAX_NAMES_PER_NIGHT` (5), least-tried first, inside `BUDGET_S` (900) and the pass's own
  time limit. The night is counted on the row before any work (`nightly_retries`, `last_retry_asof`; migration
  0244), so a killed run counts and a second pass for one night tries nothing twice. After `MAX_NIGHTS` (3) the row
  stays `failed` until the steward's Retry, which resets the count. A name another writer holds, or one with too
  little time left to start, uses no night. It takes the job's lock and the company lock, uses the recurring lane,
  and starts no SEC request past its deadline. Its block (`onboarding_retry`) goes on the pass's artifact.
  Fail-open; an Admin run and a `--no-live` pass skip it. The constants are in the module, not settings.
- **The window and the yield.** The job refuses to start inside the nightly window (`onboard_window_before_min`
  and `onboard_window_after_min` around `RUN_AT`) and stops between names and legs when it enters it, when a
  pass holds the call-of-record lock or that lock cannot be read (probed, never taken), or when its batch budget (`onboard_batch_max_names`,
  `onboard_batch_budget_s`) or the daily cap (`onboard_daily_max_names`) is spent. A stopped name keeps its
  checkpoint. It takes its own lock (id 3) and, per name, the gate and company lock like any writer.
- **The SEC lane.** The job's one EDGAR client is built on the recurring TTL, which puts it in the SEC
  budget's recurring lane, so a Workbench discovery run keeps its share. It runs its legs serially; only the
  fast lane gets the fetch-ahead.
- **Two more steps per batch.** At the start, `pipeline/split_history.py` fills the split history of every live
  member that has none (`security_split_history`, migration 0067; needs `MASSIVE_API_KEY`). After the queue,
  the job extracts platform values for never-extracted companies ([PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md), "The
  onboarding job's step").
- **The nightly's treatment.** The pass reads the pending rows once (a failed read walks every member in full).
  A member still queued, in progress or failed gets its per-filing legs windowed to filings within
  `onboard_nightly_window_days` of the as-of (`domain.onboarding.OnboardingWindow`) and its 4/A leg waits for
  the full load; its other legs run as usual. Why that window: it equals the insider cluster window, so the
  recent filings that can arm are read. The fetch-ahead plans the same filings
  (`ingest.edgar.form4a.form4_leg_filings`; `tests/pipeline/test_onboarding_fetch_ahead.py`). The thesis records
  `ingest_fresh=false`, and the artifact and report name the names. At most `onboard_nightly_max_names`
  distinct names get the windowed walk per pass; the rest are deferred: listed, but no lock, fetch or write, and
  left out of the stale-feed judgment.
- **History is unaffected.** Facts loaded later keep their own public times, so history reads see the name's
  whole history (invariant 1); only the call rows those nights wrote differ, which is why they say
  `ingest_fresh=false`. The editions nightly holds a thesis with a member still onboarding.
- **The run record:** `data/onboard_runs/<started>.json` (`pass_kind: onboard`), a separate folder from the
  nightly's, so no nightly reader mistakes it for a pass. A refusal before the batch (the nightly window, another
  batch, a running pass) writes nothing. A run with nothing queued, or past the daily cap, writes no run record
  but still runs the split-history fill and the extraction step.

## Contracts

- `NameResult` (`pipeline/ingest_thesis.py`) is what the pass, the monitors and the onboarding marks read: each
  leg's error, the skip counts, the feed edges (`tape_edge`, `fund_shares_edge`), the EDGAR facts the identity
  monitors need (`edgar_tickers`, `edgar_cik`, `edgar_completed`), `price_not_found` and `lock_busy`. A monitor
  judges these facts; the ingest never judges them itself ([FEED_MONITORS](FEED_MONITORS.md)).
- Every write goes to the DATA tenant under the fact-writer gate and one company lock; ids and lock order:
  [FEED_LOOP](FEED_LOOP.md), "Concurrency and locks".
- A display-only fact table (`db.bitemporal.DISPLAY_ONLY_FACT_TABLES`) is never read by a detector and stays out
  of the replay mirror.

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| A basket write with new names (fast lane or queue) | Any signed-in user, for their workspace's thesis | `require_user` on the Build Studio and Radar routers; the allowance (`app/allowance.py`) |
| `GET /workbench/theses/{thesis_id}/onboarding` | Any signed-in user | `require_user` on the Workbench router |
| Onboarding panel and Retry: `GET /admin/onboarding`, `POST /admin/onboarding/{security_id}/retry` | Steward | `require_super_admin` on the router; `tests/app/test_auth_gate.py` |
| `python -m pipeline.onboarding` (`--status`, `--enqueue-thesis`, `--retry-failed`) | Machine (the sidecar); the operator by hand | Shell access; refuses inside the nightly window |
| `python -m pipeline.ingest_thesis`, `pipeline.ingest_fundamentals`, `pipeline.ingest_benchmarks` | The operator | Shell access |
| `python -m pipeline.fill_price_gaps` (`--ticker`, `--since`, `--apply`) | The operator | Dry run by default; `--apply` takes the call-of-record lock and refuses inside the nightly window |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_INGEST_FETCH_CONCURRENCY` | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_NIGHTLY_WALK_ONCE` (nightly; false = full walks) | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_NIGHTLY_FUNDAMENTALS_PREFETCH` (nightly; false = the serial fundamentals step) | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_NIGHTLY_FUND_SHARES_AHEAD` (nightly; false = fund shares read in line) | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_YAHOO_RATE_PER_SEC` | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_USER_AGENT`, `MASSIVE_API_KEY` | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_PRICE_SETTLE_TIME`, `ALPHADECK_BENCHMARK_RESTATE_WINDOW` | `domain/settings.py` | No |
| `ALPHADECK_INGEST_LOCK_WAIT_S` | `domain/settings.py` | No |
| `ALPHADECK_ONBOARD_*` (fast lane, window, batch, daily cap, attempts, nightly window and cap) | `domain/settings.py` | No |
| `ALPHADECK_PRICE_GAP_FILL` (`tonight`, `split`, `all`, `off`), `_SPLIT_SESSIONS` (20), `_MAX_NAMES` (10) | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_PRICE_PROTECT_MASSIVE` (false; [what it does](#protecting-a-massivecom-bar)) | `domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_PRICE_SESSION_SOURCE` (`yahoo`, `massive`; [what it does](#whose-bar-tonights-session-gets)) | `domain/settings.py` | Yes (backend, cron) |

## Known limits

- Form 4s filed before EDGAR's XML era are text documents the leg cannot parse; they are skipped and counted
  every pass, never stored.
- A name added without `start_member_load` (the demo seed, a test, hand SQL) gets no onboarding row and a cold
  walk inside the pass; `pipeline.onboarding --enqueue-thesis` queues it.
- The cold test treats membership of another live basket as proof the history is loaded. A name that entered
  that basket by such a path moments before is the exception.
- A vendor that serves one bar per pull gives the restatement compare no overlap, so a provisional close is
  never corrected and a missed night is a permanent hole ([FEED_MONITORS](FEED_MONITORS.md), "Known feed
  limitations").
- Benchmark bars stored by the old nightly leg, and fundamentals rows written before migration 0057, keep
  their backdated `recorded_at`. History reads use the public clock, so neither moves a call.

## Related

[FEED_LOOP](FEED_LOOP.md), [FEED_MONITORS](FEED_MONITORS.md), [DATA_SOURCES](DATA_SOURCES.md),
[FILINGS](FILINGS.md), [TENANT_SCOPES](TENANT_SCOPES.md), [ADMIN](ADMIN.md), [INVARIANTS](INVARIANTS.md).
