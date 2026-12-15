# Vendor share check

A second source for a company's share count: Massive.com's count, read on a schedule and stored as a reading
beside the count the platform shows and the candidate awaiting the steward. It is steward evidence. It never
writes, changes or approves a platform value, and nothing on the call path, in a data flag, in replay or in
editions reads it. The cron sidecar runs the sweep weekly and the nightly pass reads the steward's queue; the
operator can run the sweep by hand. The steward's Admin screens and the steward's agent tool show the stored
readings, and no plain user sees one. When a reading differs, the filing search looks for the vendor's exact
number in the company's own SEC filings and the screens link the filings it appears in. Read this before you
change the reader's share count, the reading table, the comparison, the sweep, the filing search, a schedule or
where a reading shows. The values it checks:
[PLATFORM_VALUES](PLATFORM_VALUES.md).

## Code

| Piece | Module |
|---|---|
| The vendor read (`share_overview`) | `ingest/massive_reference.py` |
| The reading table and its store | migration 0230; `repositories/vendor_share_repo.py` |
| The comparison (`compare_row`, `compare`, `candidate_row`), pure | `platform_values/vendor_check.py` |
| The sweep | `pipeline/vendor_share_check.py` |
| The steward's read: one company's evidence, the batched load, the disagreements | `platform_values/vendor_evidence.py` |
| The routes that carry it | `app/routers/admin_platform_values.py` |
| The fold, the badge, the card and their words | `frontend/src/admin/VendorCheck.tsx`, `vendorWords.ts` |
| The nightly read for the steward's queue | `pipeline/vendor_share_evidence.py` |
| The share-count audit's `vendor-gap` | `platform_values/audit.py` (`vendor_gap`) |
| The filing search and its request (`search_company_phrase`) | `pipeline/vendor_share_filing_search.py`; `ingest/edgar/fulltext.py` |
| The search table and its store | migration 0231; `repositories/vendor_share_repo.py` |
| The weekly schedule | `backend/scripts/daily_cron.sh` (`vendor_share_check_loop`) |

## How it works

**The reading.** Massive.com's ticker overview states `weighted_shares_outstanding`; the reader keeps it beside the
fields the stale-row evidence uses ([FEED_MONITORS](FEED_MONITORS.md)), from the same request and cache file. A
missing, null, non-numeric or non-positive count is no count, never a zero. `share_class_shares_outstanding` is not
kept: it counts one share class only. The vendor states no as-of date, so a reading cannot sit on the public clock
(invariant 1); `read_on` is the market day of the read and nothing more.

**An older cache file is not a read of the count.** A file written before the count was kept has no count key. The
share read fetches it again (or reports a cache miss when live pulls are off); it never answers "no count" from
such a file. The four-field read answers from either file as before.

**The comparison** is `compare_row`: one share-count row, the company's listed splits, its latest reading, today's
market day and the threshold. No database, network or clock inside. `compare` is `compare_row` over the count the
meters show (`DerivedState.meter_value`, from `platform_values.state.read_states`).

**A candidate goes through `candidate_row`.** A candidate names the count's date `event_date` where a fact names it
`valid_from`; the other keys the two cap rules read (`domain.ads.SHARE_KEYS`) carry the same names. The adapter
maps exactly those keys, so a candidate and a fact with the same count get the same answer. A candidate with no
count is `not_comparable`.

**One units rule, the market cap's.** The vendor reports an ADS ticker in ADS units, on today's share basis. The
count shown is the filing's ordinary count on its own date's basis, so it is divided by `domain.ads.ads_divisor`
(ordinary shares per ADS) and by `domain.ads.count_scale` (the listed splits since the count's basis), exactly as
a cap is. No other conversion exists. The gap is the count shown minus the vendor's, in percent of the vendor's.

| Outcome | When |
|---|---|
| `agrees` | the gap is at or under the threshold |
| `differs` | the gap is over it; the answer carries both counts in the vendor's units and the signed gap |
| `not_comparable` | there is no count to compare, a cap rule withholds (an unread ADS ratio, an unsettled share basis), or the reading predates a change (below) |
| `no_reading` | no reading is stored, the vendor does not list the symbol, or it states no count |

**A reading is on the share basis of the day it was read.** The count shown is scaled to today; the stored
reading is not rescaled. When a split in force today has its first session on or after the reading's `read_on`, or
the row's stated ADS ratio change falls in that span, the answer is `not_comparable`
(`reading_predates_change`) until the company is read again. A difference soon after a split can also be the
vendor lagging.

`differs` never says which side is right: the vendor follows the same filings and can be the stale one.
`not_comparable` is never read as agreement, and `no_reading` never as zero.

**The sweep** covers every company whose share count the meters show, and every company in the steward's
share-count queue whether or not a count shows, through one batched `read_states`. Each company gets two
comparisons: against the count shown, and against its waiting candidate when it has one with a count.

**The queue is the steward's own.** `steward_queue` reuses the three batched reads the Admin queue route unions
([ADMIN_FACTS](ADMIN_FACTS.md)), kept to the share count: a candidate that still waits
(`platform_values.state.awaiting`), an open user flag (`platform_values.flags.open_by_company`) or an audit
finding on the count shown today (`audit_findings_by_company`; never one on a replaced value) and a count shown past the age limit (`platform_values.state.aged_share_counts`). A company queued for its cash
only is not in it. `tests/pipeline/test_vendor_share_check.py` pins it against the route's own rows.

**The queue is read first, the longest wait first** (`read_order`). The queue's companies come before everyone
else; inside each group the never-read companies, then the oldest reading, then the ticker. A killed, stopped
or limited run has served the queue first, and the next run starts with the companies that waited longest.
`--flagged` reads the queue only.

**A failed read is its company's alone.** The company is listed `failed` with the failure's words, nothing is
stored for it and the run goes on. Three failed reads in a row (`MAX_FAILURES_IN_A_ROW`) mean the vendor or the
network is down: the run stops with what it read, so the vendor is never hammered. A company whose last read
failed is read last the next time, by the sweep and by the nightly read. Why: a symbol that fails every time
would otherwise head every list and, three together, stop every run. The memory is one file,
`data/vendor_share_check/failed_reads.json`, kept by `--apply` runs and the nightly read: a company enters when
its read fails and leaves when a read succeeds. A missing or unreadable file holds no company back.

The sweep asks for the company's own vendor price symbol, else its ticker, written as Massive.com writes it
(`massive_bars.massive_symbol`, the price feed's resolution). Nothing is searched (invariant 11); a company with no
symbol the reader can ask for is listed as skipped with the reason. The share counts are read once, at the start
of a run.

**The filing search** (`run_filing_search`) answers where the vendor's number comes from. For each company given
whose latest reading `differs` from the count shown or from the waiting candidate, it asks EDGAR full-text search
for the vendor's count as an exact phrase with thousands commas, restricted to the company's own CIK from the
master (nothing is guessed, invariant 11). The count is the reading's own, in the vendor's units, never converted.
It makes one request, through the one `EdgarClient` and the shared SEC budget
([DATA_SOURCES](DATA_SOURCES.md), "EDGAR etiquette"), and keeps the search's total and the newest hits of the
first page, each with its form and filing day. No date filter applies.

| Stored status | When |
|---|---|
| `found` | the phrase appears in at least one document |
| `not_found` | the search answered with no hit |
| `not_searched` | no request was made: the count is under `MIN_SEARCHED_COUNT` (too short to be distinctive), is not a whole number, or the company has no CIK; the row carries the reason |

**A hit is not a share count.** It proves the digits appear in a document. Every surface says "appears in" and
the steward reads the filing before using Fix.

**One search per company, vendor and count.** A stored answer is never asked again; a later reading with another
count gets its own search. A failed search (the network, an error reply, a reply that is not a results page)
stores nothing, so the next run asks again; it never becomes `not_found`. Three failed searches in a row
(`MAX_FAILURES_IN_A_ROW`) stop the unit and never its caller. The steward's queue is searched first, then the
largest absolute gap, up to the cap (see Settings).

## When it runs

| Run | When | What it reads |
|---|---|---|
| The weekly sweep | Saturday 12:00 market time, on prod's cron sidecar ([CRON_SIDECAR](CRON_SIDECAR.md), "Schedules") | every covered company, the steward's queue first; about 6 hours, bounded at 8 |
| The nightly read | last in each live nightly pass ([FEED_LOOP](FEED_LOOP.md), leg l) | at most 20 companies of the steward's queue with no reading in the last 7 days |
| By hand | the operator, outside the nightly window | what the flags name |

The filing search has no schedule of its own. It is owed when a reading with a new count that differs is
stored, and runs at the end of the unit that stored it: an `--apply` sweep (for the companies that run covered)
and the nightly read (for the steward's queue, on each company's latest reading, under that unit's time-bound
check and with a recurring SEC client). `--filings-only` runs it alone over the stored readings and reads no
vendor data. A dry run makes no request and no write: it lists what it would search.

**The weekly sweep** is `python -m pipeline.vendor_share_check --apply`. A run that is refused, stops at a failed
read or times out waits for the next week: it has no retry and no run at boot, because a run on a later market
day reads every company again. Every other stack has no sidecar, so only prod runs it.

**The nightly read** (`run_vendor_share_evidence`) runs after the pass's platform-value extraction, so a company
whose share count was flagged that night gets its reading the same night instead of on Saturday. It reuses the
sweep's queue (`covered(flagged=True)`), order, failure rule, symbol resolution and store. A reading fewer than
`vendor_share_evidence_fresh_days` days old spares its company, so Saturday's reading holds through Friday. A
listed split in force (`domain.splits.applicable`) whose first session is on or after the reading's day ends
that: the reading is on the old share basis, so the company is read again that night or the next. The reading's
`read_on` is the market day of the read, never the pass's as-of. The unit never
raises into the pass, starts no read once less than 600 seconds of the pass's time limit are left, pages nobody
and prints one quiet line. It is off without `MASSIVE_API_KEY`, on a `--no-live` pass and at a cap of 0.

## Where it shows

Every surface reads stored readings. None asks the vendor, and none writes.

**The object.** `vendor_check` rides each row of `GET /admin/platform-values/queue` and the share count of
`GET /admin/platform-values/{security_id}`. It holds the latest reading (the vendor's name, the symbol and market
day read, whether the vendor lists the symbol, its type code, its count), the threshold, and two comparisons:
`shown` against the count shown and `candidate` against the candidate that waits (null when none waits with a
count). A comparison carries the outcome, the count as stored (`stored_shares`, the number the page shows), the
ordinary shares per ADS and the split factor it was divided by, the converted count (`stored_in_vendor_units`), the
signed gap of the converted count, and the kind and reason when it was not compared. The factors come from the one
comparison (`VendorCheck.count`, `ads_divisor`, `split_factor`); nothing recomputes them. A company with no stored
reading has no object: nothing says "agrees" that was not computed. Cash and burn never carries one.
`filing_search` inside it is the stored search of the latest reading's own count: the text searched, the status,
the reason, the total, the day stored and the hits, each with a link to the document itself (the filing's index
when the hit names no document). It is null when that count was never searched; a search of an earlier count is
never shown. It is loaded in one more batched statement.

**The fold.** On Facts & flags and the company page, a share-count row with a reading has a fold, closed by default,
titled "Evidence · Massive.com's reference". It holds the reading and one line per comparison, in quiet text. The
vendor's type code is shown as it is. No number is labeled as something it is not: when an ADS ratio or a split
factor was applied, one line shows the count as stored, each factor and the result, and each later statement says
"Converted". An ADR's count is called shares only when its ratio was applied. A gap that differs never prints as
zero or as the threshold. A row held on screen after it left the page shows no badge and no fold. A badge
("21.7% above Massive.com") appears only when the count shown differs (WB#3); agreement is text inside the fold.
Nothing hides or removes a row (WB#2). After the comparison lines one quiet line gives the filing search: the
filings the vendor's number appears in, as links, with how many more the search counted; that it was not found;
or why it was not searched. It adds no badge and shows nothing when the count was never searched.

**The card.** "Massive.com disagrees" sits after Audit findings. It reads
`GET /admin/platform-values/vendor-disagrees`: every company whose count shown differs, largest absolute gap
first, and how many counts shown agree, differ, were not compared, have no vendor count or were never read, with
the oldest and newest read day and the threshold. A row opens the company in the side panel, where Fix lives. With
no reading stored the card says so in one line; it never shows zero disagreements as if checked. With nothing
differing, the headline says how many counts were compared and how many were not checked; it says none differs
only when every count shown was compared.

**Computed at request time.** The route reads the companies with a stored count, their states (one
`read_states`), the latest readings and the splits, in a fixed number of statements. It keeps no cache and writes
no flag row, so a company leaves the list when its value is fixed. It is its own request: the queue does not wait
for it.

**The share-count audit.** `python -m pipeline.verify_values audit` reads each company's latest stored reading
beside its split list (one query, no request) and runs `compare` over the count shown. When the outcome is
`differs` and the two counts, in the vendor's units, are a factor of 2 or more apart either way, it raises
`vendor-gap`, a MUST SEE finding ([PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md#verifying-an-extractor-change)). The
detail gives both counts in the same units, the conversion and the factor, and says the count "differs from"
Massive.com's: the vendor is evidence, never the decider. A value the Stale companies tab withholds is not
compared, as on the card. The audit's key carries the count as compared and the vendor's count, so a finding the
steward closed as kept is raised again when either changes (a new reading or a split). An agreeing comparison is
also the second number that settles a `split-listed-at-acceptance` as pre-split. The factor of 2
(`audit.VENDOR_GAP_FACTOR`) is a proposal awaiting the operator's sign-off. The audit's apply raises the finding as
any loud value's; nothing else changes.

**The agent tool.** `get_shared_facts` copies `vendor_check` whole, `filing_search` included, onto a queue row
and the company page's share count ([AGENT_STEWARD](AGENT_STEWARD.md)). It is steward scope.

## Contracts

- **`vendor_share_reading`** (DATA scope, `domain/scopes.py`): append-only, one row per company, vendor and read
  day. A second reading the same day adds no row and the first stands. The writer refuses any tenant but the data
  tenant. Guard: `tests/db/test_0230_vendor_share_reading.py`, which counts the table.
- **`vendor_share_filing_search`** (DATA scope): append-only, one row per company, vendor and vendor count. A
  second run for the same count adds no row. A failed search has no row. The writer refuses any tenant but the
  data tenant. Guards: `tests/db/test_0231_vendor_share_filing_search.py` and
  `tests/pipeline/test_vendor_share_filing_search.py`, which count the table.
- **The search's cache keys** are `efts_phrase/<CIK>_<number>.json`, apart from discovery's `efts/` keys.
- **A dry run reads the vendor too.** It performs the vendor reads and the comparison and writes the CSV on a
  read-only connection. `--apply` stores each reading and commits per company, so a killed run keeps what it read
  and the next run skips every company already read that market day.
- **No lock, no journal.** The sweep writes no fact: it takes neither the call-of-record lock nor the fact-writer
  gate, and appends no `data_repair` row (a row there would start an editions repair trial).
- **The nightly window.** The sweep refuses to start inside it and stops on entering it. The vendor's request
  budget is held per process, so a sweep beside the nightly would double the request rate. The nightly read is
  inside the pass's own process and shares its budget.
- **Nothing that makes or scores a call imports a reading.** No module under `calls/`, `signals/`, `replay/`,
  `editions/`, `backtest/`, `scoreboard/` or `dashboards/` imports the store of either table, the comparison,
  the steward's read, the sweep, the nightly read or the filing search
  (`tests/pipeline/test_vendor_share_schedule.py`).
- **Exit codes:** 0 done, lone failed reads included; 1 three reads failed in a row; 2 a refused argument; 75
  the nightly window. The filing search at the end of a sweep never changes them. With `--filings-only` they are
  the search's: 1 three searches failed in a row or the unit faulted, 75 it stopped on entering the window.
- **The CSV** has one line per covered company: whether and why it is in the steward's queue, and an outcome and
  signed gap for each of the two comparisons (the candidate's are blank when no candidate with a count waits). Its
  `read` column says whether the line's reading came from this run, from a reading already stored that day, or was
  not read, and why.
- **The cache file** keeps the count under the vendor's own field name; it never holds the vendor body or the key.

- **The steward's reads take a fixed number of statements** whatever the number of companies, and write nothing
  (`tests/app/test_admin_platform_values_vendor_api.py`).

Guards: `tests/platform_values/test_vendor_check.py`, `tests/pipeline/test_vendor_share_check.py`,
`tests/pipeline/test_vendor_share_evidence.py`, `tests/pipeline/test_vendor_share_schedule.py`,
`tests/pipeline/test_vendor_share_filing_search.py`, `tests/ingest/test_fulltext_phrase_search.py`,
`tests/ingest/test_massive_reference.py`, `frontend/src/admin/__tests__/VendorCheck.test.tsx`.

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| `python -m pipeline.vendor_share_check` (dry run) | operator | shell access; the window refusal |
| The same with `--apply`; on prod | operator | shell access; the window refusal |
| The same with `--filings-only` (the filing search alone; `--apply` stores) | operator | shell access; the window refusal |
| `GET /admin/platform-values/vendor-disagrees`; `vendor_check` on the queue and the company read | steward | `require_super_admin` (`tests/app/test_auth_gate.py`) |
| `get_shared_facts` with `vendor_check` | steward, or an app the steward granted `steward` | the tool's scope ([AGENT_TOOLS](AGENT_TOOLS.md), "Scopes") |
| The weekly sweep and the nightly read, each ending with the filing search | machine | the compose `cron` service; `VENDOR_SHARE_CHECK=0` and a cap of 0 turn them off |

No route a plain user can call serves a reading.

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_VENDOR_SHARE_CHECK_THRESHOLD_PCT` | `domain/settings.py` | yes, backend and cron (`tests/domain/test_settings.py`) |
| `ALPHADECK_VENDOR_SHARE_EVIDENCE_MAX_NAMES` (20; 0 is off), `ALPHADECK_VENDOR_SHARE_EVIDENCE_FRESH_DAYS` (7) | `domain/settings.py` | yes, backend and cron (`tests/domain/test_settings.py`) |
| `ALPHADECK_VENDOR_SHARE_FILING_SEARCH_MAX_NAMES` (the most searches a run; 0 is off) | `domain/settings.py` | yes, backend and cron (`tests/domain/test_settings.py`) |
| `ALPHADECK_VENDOR_SHARE_CHECK`, `_DOW`, `_AT`, `_TIMEOUT_S` (the weekly schedule) | `backend/scripts/daily_cron.sh` | yes, cron only |
| `MASSIVE_API_KEY` (its absence is the off switch) | `domain/settings.py` | yes |

## Known limits

- The threshold is provisional: it rests on 25 companies and is settled after a sweep of every company.
- A sweep of every company takes about six hours at the free tier's pace.
- The vendor follows the same filings, so the check tests the platform's reader, not the filing.
- A company with several share classes may show a count for one class while the vendor's count covers all.
- The vendor's limiter is per process. Outside the nightly window the sweep can meet another Massive.com reader
  in another process: an Admin "Run daily now" pass, a pass that runs past the window's end, or the sidecar's
  onboarding job reading the split reference on a Saturday. A refused request waits a minute and retries.
- The sweep takes no lock. Two sweeps started at once double the request rate; the one-reading-a-day
  constraint still prevents a duplicate row.
- A read's market day is fixed when the run starts. A run that crosses midnight stamps its later reads with
  the earlier day; the cost is one extra read of those companies the next day.
- The nightly read runs inside the pass, under the pass's lock, normally for up to about 4.3 minutes. The
  sidecar's heartbeat, backup and editions page start that much later.
- A company not in the steward's queue that splits waits for the weekly sweep for a reading on the new basis.
- Three or more companies whose reads always fail end each full sweep with exit 1, after everything else is read.
- A count, a candidate or a queue that changes during a long run is compared as it was read at the start.
- The weekly sweep leaves no run record Admin reads: a missed or stopped Saturday shows only in the sidecar's
  log and in the readings' dates.
- An Admin "Run daily now" pass on a stack with a key runs the nightly read too, as it runs every other leg.
- A candidate is compared with its own filing acceptance. Approving it can store the count without one, which
  can change how its share basis is read afterwards.
- A filing search answer is final for its count. A `not_found` stays until the vendor's count changes, even if
  the company later files a document with that number; so does a `not_searched` for a company that later gets
  a CIK.
- Only the company's current CIK is searched. A filing under a predecessor's CIK is not found.
- A hit proves the digits appear in a document, not what they are labeled there.
- The search matches the number written with thousands commas. A filing that prints it another way (in
  thousands, with spaces, in a scanned exhibit) is not found.
- Only the first page of results is read, so with many hits the filings shown may not be the newest.
- The nightly filing search runs only when the nightly read is on.

## Related

[PLATFORM_VALUES](PLATFORM_VALUES.md), [ADMIN_FACTS](ADMIN_FACTS.md), [DATA_SOURCES](DATA_SOURCES.md#massivecom), [CLI](CLI.md),
[TENANT_SCOPES](TENANT_SCOPES.md), [FEED_MONITORS](FEED_MONITORS.md), [CRON_SIDECAR](CRON_SIDECAR.md),
[FEED_LOOP](FEED_LOOP.md).
