# Price data flowchart

How an end-of-day price bar gets into Alpha Deck and becomes readable by a detector, traced from the code. Bars come from Yahoo's chart API. Massive.com is not the bar source: it supplies the split reference, fills a session Yahoo left without a close near a split, and cross-checks tonight's closes. The nightly pass updates the split list before each company's price leg; the price leg then stores only settled session bars, on the split list's scale, as append-only versions. The chart ends where the bars are readable on the public clock; the `breakout-to-call` chart starts there.

Where this reaches a call: through the bars a detector reads (stage 6) and through the split list, which decides each bar's scale. The split-night hold sits at the call seam, in the next chart. Everything in stage 5 is display: the monitors, the Admin readouts and the Cockpit data flags never feed a call (invariant 3). Read this companion beside the interactive chart, [price-data.html](./price-data.html), and the owning docs (`docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/FEED_LOOP.md`, `docs/FEED_MONITORS.md`, `docs/FILINGS.md`).

Generated from the data block of [price-data.html](./price-data.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

How an end-of-day price bar gets into `fact_price_eod` and becomes readable by a detector. Bars come from Yahoo's chart API through the `PriceSource` seam; Massive.com is not the bar source: it lists splits, fills a session Yahoo left without a close near a split, and cross-checks tonight's closes. Before each company's price leg the nightly updates the split list (Massive.com's split reference and the company's SEC filings must agree, or the steward decides). The price leg then withholds unsettled and no-session bars, fills holes, puts pre-split bars on the list's scale, re-versions restated bars (holding a revert), lets a split's pre-split writes land all at once or not at all, and appends. Monitors and Admin show what is missing, held or off scale. On the public clock a bar counts from its session's settle instant, on the scale of the view's day.

- `fact_price_eod` (DATA, append-only versions), `price_bar_fill` (each filled bar's provenance), `price_restatement_hold` (a held revert, operational).
- `security_split`, the split list (DATA, append-only versions): what the price leg, the history views, the split-night hold and the market cap scale by.
- Run artifact blocks and Admin readouts: missing closes, the Massive.com cross-check, split-basis defects, unlisted split jumps, stopped tapes; Cockpit data flags on read.
- Bar source: Yahoo chart API (`YahooPriceSource`, 2y range; benchmarks 5y), cache-first under `data/price_cache`
- Massive.com roles: Split reference (one request a pass), gap-fill raw bars, tonight's grouped day for the cross-check; off without `MASSIVE_API_KEY`
- Settled: A bar dated d is stored only after d at `price_settle_time` (18:00 market time), and only for a session day
- Scale: Every bar on the split list's scale; only `confirmed` splits and `announced` ones whose first session arrived apply
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #7 Inverse loudness, #9 Recall is sacred, #10 Model recommends; person decides, #12 Two tenant scopes, WB#1 Reversibility, WB#2 Keep it visible

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Nightly wiring of the price steps | `backend/pipeline/daily.py` | `_run_daily_pass_locked, build_gap_source, run_daily` | `T_NIGHT` |
| Per-company legs and the price leg's receipt | `backend/pipeline/ingest_thesis.py` | `ingest_thesis, _ingest_one, _tape_edge, print_split_lines, print_fill_line` | `T_NIGHT` |
| Onboarding lanes | `backend/pipeline/onboarding.py, backend/app/routers/workbench.py` | `run_batch, _run_leg, _split_history_step, start_member_load, ingest_security_prices` | `T_JOIN` |
| Benchmark tape | `backend/pipeline/ingest_benchmarks.py, backend/securities/benchmarks.py` | `ingest_benchmarks, plan_benchmark_bars, BENCHMARKS` | `T_BENCH` |
| Split detection, matching and planning | `backend/pipeline/detect_splits.py, backfill_splits.py, split_history.py` | `SplitDetector, detect_security, plan_against, match_polygon, fill` | `SDEC` |
| Split rules (pure) | `backend/domain/splits.py` | `decide, with_tape, decide_sec_only, applicable, pending, scale_after, on_view_scale` | `SDEC` |
| Massive.com sources | `backend/ingest/polygon_splits.py, massive_bars.py` | `PolygonSplitSource, MassiveBarSource, GroupedDay, default_bar_source` | `SREF` |
| Steward split review | `backend/app/routers/admin_splits.py` | `confirm_split, confirm_split_values, add_split, reject_split, revoke_split, restore_split` | `SSTEW` |
| Symbol resolution | `backend/ingest/prices/resolve_symbol.py, symbol_search.py, backend/securities/price_symbol.py` | `resolve_price_symbol, search_quotes, propose_price_symbol` | `SYM` |
| Fetch and settle | `backend/ingest/prices/source.py, eod_loader.py, settle.py` | `YahooPriceSource, fetch_eod, parse_yahoo_chart, withhold_unsettled, withhold_closed_days` | `FETCH` |
| The price write path | `backend/ingest/prices/ingest_security.py, gap_fill.py, split_normalize.py, restatement.py, split_guard.py` | `ingest_bars_for_security, plan_overlap, plan_fill, normalize, decide, judge` | `STORE` |
| Monitors | `backend/pipeline/missing_closes.py, tape_crosscheck.py, split_basis.py, split_jumps.py` | `run_missing_closes, run_tape_crosscheck, run_split_scan, run_jump_scan` | `MON` |
| Feed repairs and lineage | `backend/app/routers/admin_price_feed.py, backend/pipeline/rename_probe.py` | `adopt_successor, set_symbol, acknowledge_unpriceable, link_predecessor, run_auto_adopt` | `ADMACT` |
| Public clock and the read | `backend/db/public_clock.py, backend/signals/base.py` | `public_versions_sql, public_time_sql, PointInTimeData, price_history` | `PUBCLK` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. What starts a pull"]
        T_JOIN(["A New Name Joins a Basket: start_member_load · pipeline/onboarding.py"])
        T_NIGHT(["Nightly Pass: pipeline/daily.py · cron sidecar or Admin Run daily"])
        T_STEW(["Steward Pull and Repair CLIs: Workbench ingest-prices · Admin · operator CLIs"])
        T_BENCH(["Benchmark Leg (SPY, IWM): pipeline/ingest_benchmarks.py · live passes only"])
    end
    subgraph S2["2. The split list, before the price leg"]
        SHIST["Split History for a Joining Name: pipeline/split_history.py · each onboarding batch"]
        SREF[["Massive.com Split Reference: ingest/polygon_splits.py · /stocks/v1/splits"]]
        SSEC[["SEC Split Filings: ingest/edgar/split_filing.py · 60-day lookback"]]
        SLIST[("The Split List: security_split · one version per change")]
        SDEC{"Two Sources Agree Exactly?: domain.splits.decide · with_tape · decide_sec_only"}
        SREV(["Needs Review or Set Aside: needs_review · auto set-aside · demoted"])
        SSTEW[/"Admin Splits: the Steward Decides: /admin/splits · require_super_admin"/]
    end
    subgraph S3["3. Symbol, fetch and the settle guard"]
        SYM["Pick the Price Symbol: price_symbol, else the SEC ticker"]
        FETCH[["Yahoo Chart Pull: eod_loader.fetch_eod · 2y range · data/price_cache"]]
        DVEND{"Vendor Served Bars?: a raise rolls the price leg back"}
        SETTLE["Settle Guard and No-Session Dates: settle.withhold_unsettled · withhold_closed_days"]
        NOTICKER("No Ticker: BarsResult(0, 0)")
        LINEAGE["Renames and Successors: price_symbol_change · security_ticker_history"]
        VFAIL("Price Leg Error: leg_errors · price_not_found · edge kept")
        WITHHELD("Unsettled Bar Withheld: price_bars_withheld · next pass stores it")
    end
    subgraph S4["4. Fill, scale, restate and append"]
        DGAP{"A Session Left Without a Close?: gap_fill.GapSource.plan · nightly and fill_price_gaps"}
        NORM["Put Pre-Split Bars on the List's Scale: split_normalize.normalize"]
        DOVER{"Older Bar Restated?: plan_overlap · restatement.decide"}
        HOLD("Revert Held Whole: price_restatement_hold · price_bars_held")
        GFILL[["Massive.com Fills the Hole: massive_bars · grouped day or one range read"]]
        FIRSTN["Rescale the Stored History: Normalized.first_night · from_store"]
        DGUARD{"Pre-Split Writes on One Scale?: split_guard.judge"}
        REFUSE("Pre-Split Writes Refused: split_refused · WARNING log line")
        STORE[("Append Versions to fact_price_eod: eod_loader.ingest_prices · append_fact · recorded_at = now")]
    end
    subgraph S5["5. Monitors, flags and the steward"]
        STALE(["Stopped Tape Classified: pipeline/tape_health.py · tape edge"])
        MON["Nightly Price Monitors: after the loop · fail-open · never a call input"]
        ADMIN[/"Admin Shows the Night: GET /admin/status · GET /admin/splits"/]
        ADMACT[/"Steward Repairs the Feed: /admin/price-feed · require_super_admin"/]
        FLAGS[/"Data Flags on a Row: pipeline/data_flags.py · never stored"/]
    end
    subgraph S6["6. Readable on the public clock"]
        PUBCLK["When a Bar Becomes Public: db/public_clock.py · kind settle"]
        PIT["PointInTimeData Reads the Tape: signals/base.py · price_history"]
        VIEW["On the View Day's Scale: domain.splits.on_view_scale"]
        HANDOFF(["Readable by a Detector: the next chart starts here"])
    end

    T_JOIN -->|"onboarding batch"| SHIST
    T_JOIN -.->|"fast lane"| SYM
    T_NIGHT -->|"one request"| SREF
    T_NIGHT -->|"per company"| SSEC
    T_STEW -->|"Admin Splits"| SSTEW
    T_STEW -.->|"Workbench pull"| SYM
    T_BENCH -.->|"own Yahoo pull, 5y"| SETTLE
    SHIST --> SDEC
    SREF --> SDEC
    SSEC --> SDEC
    SDEC -->|"agree"| SLIST
    SDEC -->|"otherwise"| SREV
    SREV --> SSTEW
    SSTEW -->|"steward's version"| SLIST
    SLIST -->|"splits in force"| SYM
    SYM --> FETCH
    SYM -->|"no ticker"| NOTICKER
    LINEAGE -.->|"which symbol"| SYM
    FETCH --> DVEND
    DVEND -->|"bars"| SETTLE
    DVEND -->|"404 or error"| VFAIL
    SETTLE -->|"before 18:00"| WITHHELD
    SETTLE -->|"settled session bars"| DGAP
    VFAIL -.->|"edge still read"| STALE
    DGAP -->|"no hole"| NORM
    DGAP -->|"hole in scope"| GFILL
    GFILL -->|"joins the pull"| NORM
    NORM --> DOVER
    NORM -.->|"first night"| FIRSTN
    DOVER -->|"revert"| HOLD
    DOVER -->|"write set"| DGUARD
    FIRSTN --> DGUARD
    DGUARD -->|"two scales"| REFUSE
    DGUARD -->|"one scale"| STORE
    REFUSE -->|"post-split bars"| STORE
    STORE -->|"tape edge"| STALE
    STORE -->|"after the loop"| MON
    STORE -->|"versions"| PUBCLK
    MON --> ADMIN
    ADMIN --> ADMACT
    STALE -->|"Price feed repairs"| ADMIN
    STALE --> FLAGS
    PUBCLK --> PIT
    PIT -->|"history view"| VIEW
    VIEW --> HANDOFF
```

## Steps

### 1. What starts a pull

Stage `S1`: pipeline/daily.py · pipeline/onboarding.py · app/routers/workbench.py · pipeline/ingest_benchmarks.py

- `T_JOIN` A New Name Joins a Basket (start_member_load · pipeline/onboarding.py), trigger.
  A basket write that adds companies starts their load: a few new names take the fast lane (a scoped `ingest_thesis`, cache-first, no split detection, no gap fill), and cold names are queued for the staged onboarding job, which fills their split history first and then runs their legs outside the nightly window.
  - Fast lane: `_kick_member_ingest` runs `ingest_thesis(only_security_ids=...)` with its defaults (`allow_live=True`, `force_refresh=False`). A plain user's fast lane spends one `price_pull` allowance unit per name; when today's allowance cannot cover them all, the names wait for the onboarding job and the nightly. A steward is not counted.
  - Staged job (`run_batch`, `python -m pipeline.onboarding`, fired by the cron script's onboarding loop): the split-history step (`_split_history_step`) runs before the queued names' legs; the price leg (`_run_leg`) calls the same `ingest_bars_for_security` with `force_refresh=True` and no gap source.
  - Price is a tail leg: its failure is recorded on the batch and never blocks the name's `done`; the nightly prices the name anyway.
  - Code: `backend/app/routers/workbench.py::start_member_load`, `backend/app/routers/workbench.py::_kick_member_ingest`, `backend/pipeline/onboarding.py::run_batch`, `backend/pipeline/onboarding.py::_run_leg`
  - Invariants: #9 Recall is sacred, #12 Two tenant scopes
- `T_NIGHT` Nightly Pass (pipeline/daily.py · cron sidecar or Admin Run daily), trigger.
  The one path that runs every step. Before the loop: the benchmark leg, the pass's one Massive.com split-reference request, tonight's Massive.com grouped day and the gap fill's context. Per company: the filing legs, split detection, then the price leg with a forced Yahoo re-pull. After the loop: the monitors.
  - `SplitDetector.start`, `fetch_grouped` and `build_gap_source` are each fail-open: off, not served yet, uncached or failed is a status on the artifact, never a failed pass.
  - Per company (`_ingest_one`): Form 4, 8-K, 13D/G and the filing index commit first; split detection runs in its own transaction after the 8-K leg, so a split filed today is on the list before this company's price leg; then the price leg (`run_daily` passes `force_refresh=True`).
  - The fetch-ahead (`pipeline/fetch_ahead.py`) may pull a company's Yahoo bars on a worker thread before the serial writer reaches it; workers never touch the database.
  - A `--no-live` pass reads only the caches: an uncached series raises `CacheMiss` and is that name's price-leg error; the benchmark leg is skipped.
  - Code: `backend/pipeline/daily.py::_run_daily_pass_locked`, `backend/pipeline/daily.py::build_gap_source`, `backend/pipeline/ingest_thesis.py::_ingest_one`, `backend/pipeline/tape_crosscheck.py::fetch_grouped`
  - Invariants: #1 No lookahead, #3 Deterministic triggers, #9 Recall is sacred
- `T_STEW` Steward Pull and Repair CLIs (Workbench ingest-prices · Admin · operator CLIs), trigger.
  The steward's Workbench price pull (one name per click, cache-first), the Admin Splits and Price feed repairs actions, and the operator's repair and backfill CLIs. None of them runs on its own.
  - `POST /workbench/securities/{security_id}/ingest-prices` (steward only): an OTC name with no price symbol is resolved first, and an AUTO proposal is written to the shared master (basis `resolver:auto ...`, fail-open). The bars are fetched before the company lock is taken; the shared price leg then runs with no gap source. An unreachable vendor answers 502; a held company 409.
  - CLIs, dry run by default: `pipeline.fill_price_gaps` (the gap-fill rule for holes older than the nightly window, `--since`), `pipeline.repair_split_basis` (put a split company's stored history on the list's scale; `--revoke STAMP` puts it back), `pipeline.repair_benchmark_bars` (re-pull named dates), `pipeline.backfill_splits`, `pipeline.split_history`, `pipeline.detect_splits` and `pipeline.resolve_price_symbols`.
  - Code: `backend/app/routers/workbench.py::ingest_security_prices`, `backend/pipeline/fill_price_gaps.py::main`, `backend/pipeline/repair_split_basis.py::main`, `backend/pipeline/repair_benchmark_bars.py::main`, `backend/pipeline/resolve_price_symbols.py::main`
  - Invariants: #10 Model recommends; person decides, WB#1 Reversibility
- `T_BENCH` Benchmark Leg (SPY, IWM) (pipeline/ingest_benchmarks.py · live passes only), trigger.
  Seeds the two benchmark master rows, pulls each tape from Yahoo (five years, forced re-pull) and runs its own planner: the settle and no-session guards, the tail and in-window holes, and an exact compare over the newest `benchmark_restate_window` sessions.
  - Own connection, before the loop, each benchmark under its company write lock; the stamp is the database clock read after the pull.
  - No split list, no gap fill, no revert hold, no all-or-nothing gate: an older benchmark bar is never re-versioned by a pass. A failed pull counts in `benchmark_errors`, the leg raising sets `benchmark_leg_failed`; both reach the health page.
  - Missing closes judges a session only when a benchmark has a stored bar for it, so this tape is also the night's session check.
  - Code: `backend/pipeline/ingest_benchmarks.py::ingest_benchmarks`, `backend/pipeline/ingest_benchmarks.py::plan_benchmark_bars`, `backend/securities/benchmarks.py::BENCHMARKS`
  - Invariants: #1 No lookahead, #7 Inverse loudness

### 2. The split list, before the price leg

Stage `S2`: pipeline/detect_splits.py · domain/splits.py · pipeline/split_history.py · app/routers/admin_splits.py

- `SHIST` Split History for a Joining Name (pipeline/split_history.py · each onboarding batch), process.
  A live basket member with no `security_split_history` row (or an incomplete one with attempts left) gets the `backfill_splits` decision and append for its whole history, scoped to it.
  - It reads the baskets, so any way a company joins one is covered. `python -m pipeline.split_history --apply` runs it by hand; `--status` lists who needs it.
  - Same matcher as the nightly (`domain.splits.decide`); an operator's version is never touched. Fail-open inside the batch: a fault rides the batch outcome and never costs it its names.
  - Code: `backend/pipeline/split_history.py::fill`, `backend/pipeline/split_history.py::needing`, `backend/pipeline/onboarding.py::_split_history_step`
  - Invariants: #9 Recall is sacred
- `SREF` Massive.com Split Reference (ingest/polygon_splits.py · /stocks/v1/splits), external.
  One date-only query for the whole market's splits executed since 30 days before the as-of, future announced splits included. Rows meet a company by its ticker, its price symbol or one of its former tickers.
  - Each row: the execution date (first session at the new price), `split_from` old shares to `split_to` new, its id, and `adjustment_type` kept as evidence. `historical_adjustment_factor` is never read.
  - Fail-open: no `MASSIVE_API_KEY` reads `off`; a failed or uncached pull is a status and the SEC and tape sources still run.
  - Withdrawal: a live system split whose Massive.com row is absent from `VENDOR_WITHDRAWN_PULLS` (3) complete pulls in a row, each fetched on the pass's own as-of, is demoted to review.
  - Code: `backend/ingest/polygon_splits.py::PolygonSplitSource`, `backend/pipeline/detect_splits.py::SplitDetector`, `backend/pipeline/detect_splits.py::former_tickers`, `backend/pipeline/backfill_splits.py::match_polygon`
  - Invariants: #3 Deterministic triggers, #11 Exact allowlist
- `SSEC` SEC Split Filings (ingest/edgar/split_filing.py · 60-day lookback), external.
  The company's 8-Ks with split items, 6-Ks and Reg A forms filed in the last 60 days, each read once a pass by the deterministic extractor: exactly one ratio and a first session, or it abstains and says why.
  - Screens: ranges, past splits (a date more than `HISTORICAL_GAP_DAYS` before the filing), splits the list already confirmed, superseded filings and call-off wording are set aside.
  - A filing about a split the list cannot place (no ratio, no first session) is listed as unplaced on the run artifact and the Admin Splits panel, never dropped.
  - Call-offs: a filing whose call-off wording matches a live system split demotes it to review (`split_calloff_demote`); a new match pages once, benign-class.
  - Code: `backend/ingest/edgar/split_filing.py::HISTORICAL_GAP_DAYS`, `backend/pipeline/detect_splits.py::detect_security`, `backend/pipeline/backfill_splits.py::SPLIT_8K_ITEMS`, `backend/pipeline/detect_splits.py::check_called_off`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `SLIST` The Split List (security_split · one version per change), store.
  One logical split per security and key date, each change a new version naming its author. Applied only when `confirmed`, or `announced` with its first session arrived; `needs_review`, `rejected` and `revoked` rescale nothing.
  - Read by the price leg (`listed_splits`, the newest version of each), the history views (`on_view_scale`), the split-night hold, the market cap and the insider price screen: one rule for which splits count (`applicable`) and one product for the scale (`scale_after`).
  - Factor k = old / new shares: prices before the split are multiplied by k, volumes divided (x16 for a 1-for-16 reverse split).
  - Shared DATA: every workspace's cards read the same list.
  - Code: `backend/repositories/split_repo.py::append_version`, `backend/repositories/split_repo.py::latest_versions`, `backend/domain/splits.py::applicable`, `backend/domain/splits.py::scale_after`
  - Invariants: #6 Explainability, #12 Two tenant scopes
- `SDEC` Two Sources Agree Exactly? (domain.splits.decide · with_tape · decide_sec_only), decision.
  Confirmed (announced while the first session is ahead) only when a non-superseded SEC filing states Massive.com's exact ratio and an agreeing date, or when one of them and the stored tape agree. Anything else needs review, with both sources' evidence kept.
  - Dates: a filing stating the first trading session must equal Massive.com's execution date; a legal effective date may sit up to `SESSION_TOLERANCE` (2) sessions away.
  - The tape settles a one-source split only when nothing could disagree: every filing in its window read, no conflicting Massive.com rows, no call-off of that ratio. The tape never picks between the company's own dates.
  - Set aside automatically, kept on the list grayed: a forward split under `split_distribution_max_factor` (x1.5) that only Massive.com lists (a distribution), and an ADR termination.
  - Against the stored list (`plan_against`): a new split appends; a stored one gets a version only when the system wrote it, it is still open and its evidence changed. An operator's version is never touched.
  - Code: `backend/domain/splits.py::decide`, `backend/domain/splits.py::with_tape`, `backend/domain/splits.py::decide_sec_only`, `backend/domain/splits.py::distribution_reason`, `backend/pipeline/detect_splits.py::plan_against`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #10 Model recommends; person decides
- `SREV` Needs Review or Set Aside (needs_review · auto set-aside · demoted), event.
  A split one source cannot settle is the loud list on Admin Splits and a `split_needs_review` flag on the Cockpit row. It rescales no bar until the steward confirms it.
  - Pending splits (needs review, or announced with the first session ahead) are left alone by every reader; the gap fill refuses a session on or after a pending split's first session.
  - An automatic set-aside stays listed, grayed (WB#2), with its reason; a later filing can still confirm it or send it back to review.
  - Code: `backend/domain/splits.py::pending`, `backend/app/routers/admin_splits.py::count_needs_review`
  - Invariants: #7 Inverse loudness, WB#2 Keep it visible, WB#3 Honest loudness
- `SSTEW` Admin Splits: the Steward Decides (/admin/splits · require_super_admin), ui.
  Each split shows Massive.com's row beside the SEC passage. The steward confirms with one source's values, confirms typed values with a cited document, adds, rejects, revokes or restores. Each action appends a version naming the one it acts on (a stale card gets 409) and has an inverse.
  - A plain confirm is refused (409) when the stored tape's first-served price stays put at that session; a step that moved, but not by the ratio, confirms with a `tape_warning`.
  - The panel also lists released split-shaped jumps no source listed, unplaced filings and call-off filings; a jump or an unplaced row can be dismissed and the dismissal undone.
  - The nightly detector never overwrites a steward's version.
  - Code: `backend/app/routers/admin_splits.py::confirm_split`, `backend/app/routers/admin_splits.py::confirm_split_values`, `backend/app/routers/admin_splits.py::add_split`, `backend/app/routers/admin_splits.py::revoke_split`, `backend/app/routers/admin_splits.py::dismiss_jump`
  - Invariants: #10 Model recommends; person decides, WB#1 Reversibility, WB#2 Keep it visible

### 3. Symbol, fetch and the settle guard

Stage `S3`: ingest/prices/source.py · eod_loader.py · settle.py · resolve_symbol.py

- `SYM` Pick the Price Symbol (price_symbol, else the SEC ticker), process.
  The leg asks the vendor for `price_symbol or ticker`; the bars land under the same `security_id` either way. It reads the split list and applies the splits in force on the pass's market day.
  - `price_symbol` is stored only when it differs from the ticker, with a basis naming who set it: `resolver:auto ...` (the OTC resolver), `system:rename-pin`, `system:auto-adopt`, or the steward's Adopt or Set.
  - The OTC resolver (`resolve_price_symbol`) searches Yahoo by ticker, then the full name, then shorter names; every result passes the same strict US-equity name gate, and each candidate's history depth is probed. It never writes: the Workbench pull writes an AUTO, `pipeline.resolve_price_symbols` adopts AUTOs and lists FLAGs for the operator. The nightly never resolves.
  - A security with no ticker returns an empty receipt (next node).
  - Code: `backend/ingest/prices/ingest_security.py::ingest_bars_for_security`, `backend/ingest/prices/ingest_security.py::listed_splits`, `backend/ingest/prices/resolve_symbol.py::resolve_price_symbol`, `backend/securities/price_symbol.py::propose_price_symbol`, `backend/securities/master.py::set_price_symbol`
  - Invariants: #9 Recall is sacred, #11 Exact allowlist
- `FETCH` Yahoo Chart Pull (eod_loader.fetch_eod · 2y range · data/price_cache), external.
  The live bar source is Yahoo's chart API (free, no key). The pull is cache-first: the nightly and the onboarding job force a re-pull; the Workbench pull and the fast lane read a cached series when one exists.
  - `YahooPriceSource` reads `DEFAULT_RANGE` = 2y. The cache file is `<SYMBOL>.yahoo.json`, written atomically; its name does not carry the range.
  - Every request passes the process-wide Yahoo gate (`yahoo_limiter`, `yahoo_rate_per_sec`); a 429 or 5xx backs off with jitter, and a 429 pauses every puller.
  - Parse: one bar per UTC date of each timestamp; a null or non-finite close is skipped. The stored values are Yahoo's quote fields; the leg adds no adjustment of its own.
  - `StooqPriceSource` is a second adapter behind the same `PriceSource` seam; no production path selects it.
  - Code: `backend/ingest/prices/source.py::YahooPriceSource`, `backend/ingest/prices/eod_loader.py::fetch_eod`, `backend/ingest/prices/eod_loader.py::parse_yahoo_chart`, `backend/ingest/http.py::yahoo_limiter`
  - Invariants: #3 Deterministic triggers
- `DVEND` Vendor Served Bars? (a raise rolls the price leg back), decision.
  A 404, a network fault, or a cache miss on a cache-only pass raises out of the price leg: it rolls back and writes nothing. A series that is merely short a session is not an error; that hole goes on to the gap fill and the missing-close monitor.
  - The raise is caught per leg in `_ingest_one`: the other legs of the company keep what they committed.
  - Code: `backend/pipeline/ingest_thesis.py::_ingest_one`, `backend/pipeline/ingest_thesis.py::_is_not_found`
  - Invariants: #9 Recall is sacred
- `SETTLE` Settle Guard and No-Session Dates (settle.withhold_unsettled · withhold_closed_days), process.
  A bar dated d is kept only once the clock passes d at `price_settle_time` (18:00 market time); an earlier bar is dropped from every write path and the next settled pass stores it. A bar dated a weekend or an NYSE full-day closure is never stored.
  - `now` must be timezone-aware; a naive clock is refused.
  - The calendar is `domain.trading_days`: Monday to Friday minus NYSE full-day closures, listed for 2020 to 2028, plain weekdays outside that range. A half-day close is a session.
  - Both run before the tail and overlap split, so an in-progress bar can neither append nor re-version a stored one.
  - Code: `backend/ingest/prices/settle.py::withhold_unsettled`, `backend/ingest/prices/settle.py::withhold_closed_days`, `backend/domain/trading_days.py::is_scheduled_day`
  - Invariants: #1 No lookahead
- `NOTICKER` No Ticker (BarsResult(0, 0)), skip.
  A security with no listed ticker returns an empty receipt with no request and no error; the Workbench pull answers 422 for it.
  - With no stored bar its tape edge stays empty, so the stopped-tape monitor reads it as never priced and lists it on Admin.
  - Code: `backend/ingest/prices/ingest_security.py::ingest_bars_for_security`
  - Invariants: #9 Recall is sacred
- `LINEAGE` Renames and Successors (price_symbol_change · security_ticker_history), process.
  The tape belongs to one `security_id`. After a rename the company-list refresh pins the old symbol (`system:rename-pin`) until a splice-verified new symbol is adopted, so new bars continue the same series.
  - Adopt and Set symbol (Admin Price feed repairs) write `price_symbol` with an append-only `price_symbol_change` row and an exact Undo; Set symbol first validates the typed symbol with one live throwaway pull. The nightly rename probe only recommends; only a pinned rename passing the strict splice is adopted automatically.
  - Former tickers (`security_ticker_history`) let a Massive.com split row listed under the old symbol still meet the company.
  - A predecessor link or a successor-CIK adoption changes which filings the legs read, never the price tape: no bar is copied from another security.
  - Code: `backend/repositories/price_feed_repo.py`, `backend/pipeline/rename_probe.py::run_auto_adopt`, `backend/app/routers/admin_price_feed.py::adopt_successor`, `backend/app/routers/admin_price_feed.py::set_symbol`
  - Invariants: #10 Model recommends; person decides, #11 Exact allowlist, WB#1 Reversibility
- `VFAIL` Price Leg Error (leg_errors · price_not_found · edge kept), skip.
  The error rides the name's result and the run artifact; a newly failing name and leg pages once. The tape edge is read after and outside the failed leg, so the stopped-tape monitor still sees where the stored tape ends.
  - A 404 sets `price_not_found`, a fact the stopped-tape monitor judges: excused quietly for a closed or acknowledged name, loud otherwise. The fetch still runs every night, so a symbol the vendor serves again clears itself.
  - Code: `backend/pipeline/ingest_thesis.py::_tape_edge`, `backend/pipeline/price_feed.py::excuse_expected_misses`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred
- `WITHHELD` Unsettled Bar Withheld (price_bars_withheld · next pass stores it), skip.
  A pull during the session returns the session so far. It is withheld, counted in one quiet line, and stored by the next pass after the settle time. A no-session bar is counted the same way and never stored.
  - Code: `backend/pipeline/ingest_thesis.py::print_withheld_line`, `backend/pipeline/ingest_thesis.py::print_closed_day_line`
  - Invariants: #1 No lookahead, #7 Inverse loudness

### 4. Fill, scale, restate and append

Stage `S4`: ingest/prices/ingest_security.py · gap_fill.py · split_normalize.py · restatement.py · split_guard.py

- `DGAP` A Session Left Without a Close? (gap_fill.GapSource.plan · nightly and fill_price_gaps), decision.
  Candidates: settled sessions after the tape's first bar with no vendor bar and no stored bar. Default scope `split` fills one only within 20 sessions of the newest in-force split's first session, or when the vendor has served nothing since that session.
  - Refused and listed with the reason: before the newest split's first session (`before_split`), on or after a pending split's (`pending_split`), no split in force (`no_split`), past the window while the vendor serves again (`outside_window`), Massive.com has no bar or zero volume (`no_trade`), not read (`not_read`).
  - Scope `all` fills any such session; `off` or no `MASSIVE_API_KEY` means no fill. The Workbench pull, the fast lane and the onboarding job pass no gap source.
  - Code: `backend/ingest/prices/gap_fill.py::wanted`, `backend/ingest/prices/gap_fill.py::plan_fill`, `backend/ingest/prices/gap_fill.py::default_gap_source`
  - Invariants: #9 Recall is sacred, #6 Explainability
- `NORM` Put Pre-Split Bars on the List's Scale (split_normalize.normalize), process.
  For each split in force, a fresh bar dated before it is read against the stored bar: a vendor still serving the unadjusted basis is scaled up, a doubled split or a wrong factor is divided back, anything else passes as served. Bars on or after the last split are untouched.
  - A run is rescaled only when proven: the store continuous at a local edge, the boundary agreeing and at least 90% of the run matching once scaled. A step under x1.8 is unreadable and never taken as either state.
  - Why: the restatement compare that follows then sees a vendor's re-base as no change, so a re-based history never re-versions the store.
  - Counts ride `split_normalized` per reason; a divide-back (`vendor_doubled`, `mis_factored`) is named on the pass summary when it changes; the steady `vendor_raw` absorb is a total only.
  - Code: `backend/ingest/prices/split_normalize.py::normalize`, `backend/ingest/prices/split_normalize.py::boundary`, `backend/ingest/prices/split_normalize.py::DIVIDE_BACK_REASONS`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `DOVER` Older Bar Restated? (plan_overlap · restatement.decide), decision.
  The overlap with the store splits three ways: holes (dates never stored) always land; bars in the newest 3 sessions re-version on an exact compare, so late volume lands; an older bar re-versions only past 0.5% on the close or 5% on the volume.
  - The older set is a revert when every bar returns to a value the store held and replaced. A revert set is held whole until a re-pull on a later market date agrees; a first-time set applies now.
  - Only a real re-fetch (`force_refresh` with `allow_live`) may start, confirm or clear a hold.
  - Code: `backend/ingest/prices/ingest_security.py::plan_overlap`, `backend/ingest/prices/restatement.py::classify`, `backend/ingest/prices/restatement.py::decide`
  - Invariants: #1 No lookahead, #6 Explainability
- `HOLD` Revert Held Whole (price_restatement_hold · price_bars_held), skip.
  Operational state: the pull date and the bars it saw, upserted in the pass's own transaction. `fact_price_eod` stays insert-only. One quiet line names the company and the count each pass it stands.
  - Code: `backend/ingest/prices/ingest_security.py::save_hold`, `backend/pipeline/ingest_thesis.py::print_held_lines`
  - Invariants: #7 Inverse loudness
- `GFILL` Massive.com Fills the Hole (massive_bars · grouped day or one range read), external.
  Tonight's session comes from the grouped day already fetched (no request); an older one costs one range read per company, at most 10 companies a night, the rest deferred. The raw bar joins the pull after the settle guards and before the normalizer, which treats it as post-split and never rescales it.
  - Each fill writes a `price_bar_fill` row naming the exact bar version it explains: source `massive`, vendor symbol, raw close and volume, factor (1 by construction) and reason (`split_window`, `vendor_silent`, `all`).
  - Fail-open: a Massive.com fault costs only the fill (`fill_error`); the vendor's bars still land. A stored bar is never replaced by a fill.
  - Code: `backend/ingest/prices/gap_fill.py::GapSource`, `backend/ingest/massive_bars.py::MassiveBarSource`, `backend/ingest/prices/ingest_security.py::record_fills`
  - Invariants: #6 Explainability, #9 Recall is sacred
- `FIRSTN` Rescale the Stored History (Normalized.first_night · from_store), process.
  When the store holds no bar on or after an in-force split's first session, reads RAW across it, and the split is x3 or more either way, the pass puts the company's whole pre-split history on the new scale: fresh bars and stored bars the vendor did not serve tonight.
  - These writes are guarded (next step): all land at one stamp with a provenance file in the repair tool's format under `data/repairs`, or none do. `python -m pipeline.repair_split_basis --revoke STAMP` appends the prior values back.
  - A split under x3 is not moved on a first night; the split-basis monitor and the repair tool handle a store left off scale.
  - Code: `backend/ingest/prices/split_normalize.py::FIRST_NIGHT_MIN_FACTOR`, `backend/ingest/prices/ingest_security.py::_write_provenance`, `backend/pipeline/repair_split_basis.py::write_payload`
  - Invariants: #6 Explainability, WB#1 Reversibility
- `DGUARD` Pre-Split Writes on One Scale? (split_guard.judge), decision.
  Runs for a guarded split (its first night, or a store reading RAW at it) when the pass would write bars before it. Every pre-split bar must end on one scale with the split applied, no split-sized step left inside the history or at an edge the pass drew, and the split-basis monitor's rules clean.
  - Pass: the pre-split writes land at one stamp (`clock_timestamp()`) with a provenance file; a vendor that re-based its own history is reported as `split_vendor_rebased`.
  - If the provenance file cannot be written there is no write: the pre-split bars wait, named.
  - Code: `backend/ingest/prices/split_guard.py::must_judge`, `backend/ingest/prices/split_guard.py::judge`, `backend/ingest/prices/ingest_security.py::_guard`
  - Invariants: #6 Explainability, #9 Recall is sacred
- `REFUSE` Pre-Split Writes Refused (split_refused · WARNING log line), skip.
  Nothing before the split is written tonight; the post-split bars still append. The company is named with the reason on the artifact and a warning line every night until the repair tool fixes it.
  - Code: `backend/ingest/prices/ingest_security.py::BarsResult`, `backend/pipeline/ingest_thesis.py::print_split_lines`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred
- `STORE` Append Versions to fact_price_eod (eod_loader.ingest_prices · append_fact · recorded_at = now), store.
  Tail bars, holes, fills and accepted restatements append as new versions (`valid_from` = d, `recorded_at` stamped now, never backdated); guarded pre-split bars share one stamp of their own. The leg commits once, under the company write lock.
  - A correction is a new version; the as-of read takes the newest version per date. A re-run of a current name appends nothing.
  - `ingest_prices_backfill` (a backdated stamp) is for test fixtures only; a test pins that no production module calls it.
  - Code: `backend/ingest/prices/eod_loader.py::ingest_prices`, `backend/db/bitemporal.py::append_fact`, `backend/ingest/prices/eod_loader.py::latest_bar_date`
  - Invariants: #1 No lookahead, #12 Two tenant scopes

### 5. Monitors, flags and the steward

Stage `S5`: pipeline/missing_closes.py · tape_crosscheck.py · split_basis.py · split_jumps.py · app/routers/admin*.py

- `STALE` Stopped Tape Classified (pipeline/tape_health.py · tape edge), event.
  The tape edge (`MAX(d)`) feeds the stopped-tape monitor: a tape silent for `tape_stale_days` (5 calendar days) is classified closed, renamed, never priced or a plain gap. Closed and acknowledged rows are quiet; the rest page once when newly stale and list on Price feed repairs.
  - The full classification is the Form 25 / 15 chart.
  - Code: `backend/pipeline/tape_health.py::is_tape_stale`, `backend/pipeline/ingest_thesis.py::_tape_edge`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred
- `MON` Nightly Price Monitors (after the loop · fail-open · never a call input), process.
  Four monitors read what tonight's legs stored; none writes a bar. Missing closes, the Massive.com cross-check, the split-basis scan and unlisted split-shaped jumps.
  - Missing closes (`run_missing_closes`): every live basket company with no close for tonight's session, judged only when a benchmark has a bar for it. Quiet count nightly; loud on Admin once still missing after a later session's pass; never paged. Stale, onboarding and tape-less companies are left out.
  - Cross-check (`run_tape_crosscheck`): tonight's stored close against Massive.com's raw grouped day: `disagree` (log ratio past `tape_crosscheck_tolerance`), `vendor_gap` (Massive.com traded, nothing stored), `no_trade`, `unmapped`. A stale price row whose symbol traded tonight is a vendor gap, not a rename.
  - Split basis (`run_split_scan`): a stored tape mixing two split bases (an island, a cliff, a flap); flag only; a new defect is named on the run's health lines.
  - Jumps (`run_jump_scan`): a split-shaped step the split-night hold released after 3 sessions with no split listed near it goes to Admin Splits and one quiet line, never a page.
  - Code: `backend/pipeline/missing_closes.py::run_missing_closes`, `backend/pipeline/tape_crosscheck.py::run_tape_crosscheck`, `backend/pipeline/split_basis.py::run_split_scan`, `backend/pipeline/split_jumps.py::run_jump_scan`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred, WB#3 Honest loudness
- `ADMIN` Admin Shows the Night (GET /admin/status · GET /admin/splits), ui.
  Feed freshness and Price feed repairs (stopped tapes), missing closes beside the cross-check, the split-basis panel, and the Splits panel with its needs-review count, jumps and unplaced filings.
  - Fills, held reverts, first-night stamps and refused pre-split writes ride the run artifact and the pass's printed summary; no Admin panel reads them.
  - Code: `backend/app/routers/admin.py::_missing_closes_out`, `backend/app/routers/admin.py::_crosscheck_out`, `backend/app/routers/admin.py::_split_out`, `backend/app/routers/admin_splits.py::splits_out`
  - Invariants: #6 Explainability, WB#3 Honest loudness
- `ADMACT` Steward Repairs the Feed (/admin/price-feed · require_super_admin), ui.
  Adopt a probed symbol, set a typed one, acknowledge a never-priced name, mark a 1 to 5 bar feed as limited history, adopt a successor CIK or link a predecessor. Each writes an append-only row with an exact Undo or Revoke.
  - A symbol write changes what the next pull asks the vendor for; the stored tape stays under the same `security_id`.
  - Removing a name stays in the basket editor; Admin has no delete path.
  - Code: `backend/app/routers/admin_price_feed.py::acknowledge_unpriceable`, `backend/app/routers/admin_price_feed.py::mark_limited_history`, `backend/app/routers/admin_price_feed.py::adopt_successor_cik`, `backend/app/routers/admin_price_feed.py::link_predecessor`
  - Invariants: #10 Model recommends; person decides, WB#1 Reversibility
- `FLAGS` Data Flags on a Row (pipeline/data_flags.py · never stored), ui.
  A price, volume or market-cap cell is grayed or hidden when its tape is in doubt: `possible_unconfirmed_split` (the split-night hold), `split_needs_review`, `mixed_scale_history` (the split-basis monitor), `price_feed_stopped`; a quiet `short_price_history` note under a year of stored tape.
  - Display only: computed on read, never stored, never a call input.
  - Code: `backend/pipeline/data_flags.py::hold_flag`, `backend/pipeline/data_flags.py::mixed_scale_flag`, `backend/pipeline/data_flags.py::stopped_flag`, `backend/domain/data_flags.py::SHORT_HISTORY`
  - Invariants: #6 Explainability, WB#3 Honest loudness

### 6. Readable on the public clock

Stage `S6`: db/public_clock.py · signals/base.py · domain/splits.py::on_view_scale

- `PUBCLK` When a Bar Becomes Public (db/public_clock.py · kind settle), process.
  A bar's first version counts from its session's settle instant (d at `price_settle_time`, market time); a later version from the later of that instant and its `recorded_at`. A bar before a live split on or before the tape's edge has every version public at the settle, so a rescale never hides history.
  - Every public-clock price row carries `split_store_through` = the tape edge, the scale its stored value is on. A split version is public from 06:00 market time of its earliest `valid_from` or first session.
  - The live read stays on the record clock (`recorded_at <= known_at`), where the two clocks coincide. An editions cut can freeze the store (`pc_known_by`).
  - Code: `backend/db/public_clock.py::public_time_sql`, `backend/db/public_clock.py::public_versions_sql`, `backend/db/public_clock.py::split_public_sql`
  - Invariants: #1 No lookahead
- `PIT` PointInTimeData Reads the Tape (signals/base.py · price_history), process.
  Detectors read bars only through the as-of view fixed at (asof, known_at, clock): the newest version per date known by then, memoized and prefetched for the basket. Benchmarks are read by ticker for the display relative-strength column only.
  - Code: `backend/signals/base.py::PointInTimeData`, `backend/signals/base.py::price_history`, `backend/signals/base.py::benchmark_prices`
  - Invariants: #1 No lookahead, #3 Deterministic triggers
- `VIEW` On the View Day's Scale (domain.splits.on_view_scale), process.
  A history view puts each bar on its own day's scale: the splits in force by the view's day applied, none after it, dividing out the ones the stored value already carries. The replay mirror runs the same function, so a history view and a backtest read the same numbers.
  - The live record view is returned as stored, already on the list's current scale.
  - Code: `backend/domain/splits.py::on_view_scale`, `backend/replay/pit.py`
  - Invariants: #1 No lookahead
- `HANDOFF` Readable by a Detector (the next chart starts here), event.
  The bars are now a settled, versioned, single-scale tape on the public clock. What a detector does with them, and the split-night hold that withholds price-path triggers for 3 sessions after an unlisted split-shaped step, is the `breakout-to-call` chart.
  - The hold (`domain/split_hold.py`): a close step of x3 or more either way with volume moving the other way, within 3 sessions of the as-of, not covered by an in-force split; it shows as `possible_unconfirmed_split`.
  - Code: `backend/domain/split_hold.py::hold_for`, `backend/signals/split_hold.py::find_holds`
  - Invariants: #1 No lookahead, #7 Inverse loudness

## Data extracted

| Source | Raw field | Stored column or target | Rules and notes | Node |
|---|---|---|---|---|
| Yahoo chart JSON (`/v8/finance/chart/<SYMBOL>`) | timestamp, indicators.quote open / high / low / close / volume | fact_price_eod (d, open, high, low, close, volume, valid_from = d) | One bar per UTC date of the timestamp; a null or non-finite close is skipped. Cached as `<SYMBOL>.yahoo.json` under `data/price_cache`. | `FETCH` |
| Settings and the session calendar | price_settle_time, NYSE closures | (withheld or dropped, not stored) | An unsettled bar is withheld until a later pass; a no-session bar is never stored. Both counted on the pass summary. | `SETTLE` |
| Massive.com grouped day / range bars | open, high, low, close, volume (as traded) | fact_price_eod + price_bar_fill (vendor_symbol, raw_close, raw_volume, factor, reason, bar_recorded_at) | Only for a hole the fill rule allows, on or after the newest in-force split's first session, factor 1. | `GFILL` |
| Massive.com split reference | id, ticker, execution_date, split_from, split_to, adjustment_type | security_split (effective_date, ratio_from, ratio_to, polygon_* evidence columns) | Matched by ticker, price symbol or a former ticker. The label is evidence, never a verdict alone. | `SREF` |
| SEC split filing | ratio, first trading session or legal effective date, verbatim passage | security_split (sec_accession, sec_effective_date, sec_date_kind, sec_ratio_from, sec_ratio_to, note) | Read by the deterministic extractor; abstains rather than pick between two ratios. | `SSEC` |
| Massive.com split reference | historical_adjustment_factor | (never read) | Ignored. It compounds later splits; the list computes its own factor from the ratio. | `SREF` |
| Yahoo search payload | quotes (symbol, name, exchange) | security_master.price_symbol, price_symbol_basis | Through the strict US-equity name gate and a history-depth probe; written only on an AUTO by the Workbench pull or the CLI. | `SYM` |
| Older restated overlap bars | close, volume | price_restatement_hold (pull_date, bars) | Operational state, replaced or deleted freely; never a fact. | `HOLD` |
| Guarded pre-split writes | each bar's old and new values | provenance file under data/repairs (repair tool's format) | Names the stamp `--revoke STAMP` puts back; no journal row for a nightly first night. | `FIRSTN` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Settle | Settle guard | `now >= d` at `price_settle_time` in market time | Stored tonight, else withheld for a later pass | Settings.price_settle_time | `SETTLE` |
| Settle | Session day | `is_scheduled_day(d)` | Weekend or NYSE closure bars are never stored | Fixed calendar | `SETTLE` |
| Split list | Two sources agree | Same ratio exactly; a trading date equal, a legal date within 2 sessions | `confirmed` (or `announced` before the first session), else `needs_review` | SESSION_TOLERANCE (fixed) | `SDEC` |
| Split list | Distribution set-aside | Forward, under the factor, Massive.com only, no filing about a split | Set aside automatically, listed grayed | Settings.split_distribution_auto_set_aside, split_distribution_max_factor | `SDEC` |
| Split list | In force | `confirmed`, or `announced` with the first session on or before the market day | Applied by every reader; anything else rescales nothing | Fixed | `SLIST` |
| Fill | Gap-fill scope | A settled hole after the first bar; scope `split`: within the window of the newest split or vendor silent since | Massive.com's raw bar fills it, or the refusal is listed | Settings.price_gap_fill, price_gap_fill_split_sessions, price_gap_fill_max_names | `DGAP` |
| Scale | Normalize a run | Store continuous at a local edge, boundary agrees, 90% of the run matches | Run rescaled or divided back; else passes as served | Fixed (RUN_MATCH_SHARE, BOUNDARY_MIN_FACTOR) | `NORM` |
| Scale | First night | No stored bar on or after the split, store RAW across it, factor x3 or more | Whole pre-split history rescaled, guarded | Fixed (FIRST_NIGHT_MIN_FACTOR) | `FIRSTN` |
| Restate | Restatement compare | Newest 3 sessions exact; older past 0.5% close or 5% volume | New version; a revert set is held whole | Fixed (RECENT_SESSIONS, CLOSE_TOL, VOLUME_TOL) | `DOVER` |
| Guard | All or nothing | Pre-split writes leave one scale, no split-sized step, the split-basis rules clean, provenance written | One stamp, or none of tonight's pre-split writes | Fixed | `DGUARD` |
| Monitor | Cross-check disagreement | Log ratio of stored close to Massive.com's raw close past the tolerance | `disagree` row, display only | Settings.tape_crosscheck, tape_crosscheck_tolerance | `MON` |
| Benchmark | Benchmark restatement window | Exact compare over the newest settled sessions | Revised bars re-versioned; older ones never | Settings.benchmark_restate_window | `T_BENCH` |

## Trace scenarios

1. A Normal Night: a Close Lands (good): The cron's nightly pass, after 18:00 market time. The split detector finds nothing new, the leg asks Yahoo for the price symbol (forced re-pull), the settled bar passes both guards, no hole, nothing pre-split, no older restatement, and the tail bar appends stamped now. On the public clock it counts from its session's 18:00, and a history view reads it on its own day's scale.
   Path: `T_NIGHT [one request] -> SREF -> SDEC [agree] -> SLIST [splits in force] -> SYM -> FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [no hole] -> NORM -> DOVER [write set] -> DGUARD [one scale] -> STORE [versions] -> PUBCLK -> PIT [history view] -> VIEW -> HANDOFF`
2. A Reverse Split Is Announced Tonight (warn): Tonight an 8-K states a 1-for-20 with its first session next week, and Massive.com lists the same. They agree exactly, so the split lands as `announced` and rescales nothing yet. On its first session it is in force: the store has no bar after it and reads raw, so the first night rescales the whole pre-split history at one stamp if the guard passes (else refused and named). Until a source confirms a step the split-night hold covers detectors for 3 sessions.
   Path: `T_NIGHT [per company] -> SSEC -> SREF -> SDEC [agree] -> SLIST [splits in force] -> SYM -> FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [no hole] -> NORM [first night] -> FIRSTN -> DGUARD [one scale] -> STORE [versions] -> PUBCLK -> PIT [history view] -> VIEW -> HANDOFF`
3. Only One Source Lists a Split (drop): Massive.com lists a split and no filing in its window states it (or the dates disagree). The tape cannot settle it, so it goes on the list as `needs_review`: the loud list on Admin Splits and a `split_needs_review` flag, applied to no bar. The steward confirms with one source's values (or rejects); that version is the list's from the next price leg on.
   Path: `T_NIGHT [one request] -> SREF -> SDEC [otherwise] -> SREV -> SSTEW [steward's version] -> SLIST [splits in force] -> SYM`
4. The Vendor Returns Nothing (404) (drop): Yahoo answers 404 for the symbol. The price leg raises and rolls back; nothing is written. The name's error rides the artifact (paged once when newly failing), `price_not_found` is set, and the tape edge is still read. After 5 calendar days without a bar the stopped-tape monitor classifies it and lists it on Price feed repairs, where the steward adopts or sets a symbol, or acknowledges it.
   Path: `T_NIGHT [one request] -> SREF -> SDEC [agree] -> SLIST [splits in force] -> SYM -> FETCH -> DVEND [404 or error] -> VFAIL [edge still read] -> STALE [Price feed repairs] -> ADMIN -> ADMACT -> FLAGS`
5. One Session Comes Back Without a Close (warn): Yahoo serves the series but skips tonight's session. Within 20 sessions of a split in force, the gap fill takes Massive.com's raw bar from tonight's grouped day and writes a `price_bar_fill` row beside it. Otherwise the hole stays: missing closes counts it quietly tonight and turns loud on Admin if it is still missing after a later session's pass, and the cross-check marks it `vendor_gap` when Massive.com traded it.
   Path: `T_NIGHT -> SLIST [splits in force] -> SYM -> FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [hole in scope] -> GFILL [joins the pull] -> NORM -> DOVER [write set] -> DGUARD [one scale] -> STORE [after the loop] -> MON -> ADMIN`
6. A New Name Joins a Basket (good): A cold name is queued for the staged onboarding job. Outside the nightly window the batch fills its split history from Massive.com and its SEC filings, then its price leg pulls two years from Yahoo with a forced re-pull and no gap fill. A pull with no stored history puts bars before a decisively raw split of x3 or more on the list's scale. The nightly then keeps it current. A name small enough for the fast lane is priced at once, cache-first, with no split step.
   Path: `T_JOIN [onboarding batch] -> SHIST -> SDEC [agree] -> SLIST [splits in force] -> SYM -> FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [no hole] -> NORM -> DOVER [write set] -> DGUARD [one scale] -> STORE [tape edge] -> STALE`
7. Steward Pulls an OTC Name (good): On the Workbench the steward pulls prices for an OTC name with no price symbol. The resolver searches Yahoo, and an AUTO match is written to the shared master before the pull, so the pull asks for that symbol. Cache-first, no gap fill; bars before an in-force split still go on the list's scale.
   Path: `T_STEW [Workbench pull] -> SYM -> LINEAGE [which symbol] -> FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [no hole] -> NORM -> DOVER [write set] -> DGUARD [one scale] -> STORE`
8. The Vendor Flips Old Bars Back (warn): Tonight's re-pull returns older bars to values the store already replaced. Every one matches a superseded version, so the set is a revert: held whole in `price_restatement_hold`, one quiet line. A re-pull on a later market date that agrees stores it; a disagreeing one keeps holding.
   Path: `T_NIGHT -> SYM -> FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [no hole] -> NORM -> DOVER [revert] -> HOLD`
9. A Split-Shaped Jump Nobody Listed (drop): Yahoo serves a first post-split bar on a new scale before any source lists the split. The bar is stored as served. For 3 sessions the split-night hold keeps price-path triggers off the step and flags the row `possible_unconfirmed_split`; then the jump scan puts it on Admin Splits, where the steward adds the split or dismisses the jump.
   Path: `FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [no hole] -> NORM -> DOVER [write set] -> DGUARD [one scale] -> STORE [versions] -> PUBCLK -> PIT [history view] -> VIEW -> HANDOFF -> MON -> ADMIN`

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| The nightly pass (`python -m pipeline.daily`, `POST /admin/run-daily`) | The cron sidecar; the steward; the operator | The call-of-record lock; `require_super_admin` on the admin router (`backend/app/main.py`) |
| The fast lane on a basket write (`start_member_load`) | Any signed-in user adding names to a card in their workspace | `require_user`; one `price_pull` allowance unit per name (a steward is exempt); the global ingest cap |
| The staged onboarding job (`python -m pipeline.onboarding`) | The cron script's onboarding loop; the operator | Refuses inside the nightly window and while a pass holds the call-of-record lock |
| `POST /workbench/securities/{security_id}/ingest-prices` | Steward | `require_super_admin` on the route |
| `/admin/splits/...` (confirm, confirm-values, add, reject, revoke, restore, jump and unplaced dismissals) | Steward | `require_super_admin` on the router (`backend/app/main.py`); a version id per action (409 when stale) |
| `/admin/price-feed/...` (adopt, set-symbol, acknowledge, limited-history, adopt-cik, link-predecessor, their undos) | Steward | `require_super_admin` on the router; append-only rows with exact undo |
| `GET /admin/status` | Steward | `require_super_admin` |
| `pipeline.fill_price_gaps`, `repair_split_basis`, `repair_benchmark_bars`, `backfill_splits`, `split_history`, `detect_splits`, `resolve_price_symbols` | The operator | Dry run by default; `--apply` takes the call-of-record or repair lock (the `data-repair` skill); a write on prod is the operator's |
| Cockpit data flags | Any signed-in user, own workspace | `require_user`; computed on read |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_PRICE_SETTLE_TIME`, `ALPHADECK_BENCHMARK_RESTATE_WINDOW`, `ALPHADECK_TAPE_STALE_DAYS` | `backend/domain/settings.py` | No |
| `ALPHADECK_YAHOO_RATE_PER_SEC` | `backend/domain/settings.py` | Yes (backend, cron) |
| `MASSIVE_API_KEY` | `backend/domain/settings.py` (`polygon_api_key`) | Yes (backend, cron) |
| `ALPHADECK_PRICE_GAP_FILL`, `ALPHADECK_PRICE_GAP_FILL_SPLIT_SESSIONS`, `ALPHADECK_PRICE_GAP_FILL_MAX_NAMES` | `backend/domain/settings.py` | Backend only; the cron service does not list them |
| `ALPHADECK_TAPE_CROSSCHECK`, `ALPHADECK_TAPE_CROSSCHECK_TOLERANCE` | `backend/domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_SPLIT_DISTRIBUTION_*`, `ALPHADECK_SPLIT_SEC_RESTATE_DAYS`, `ALPHADECK_SPLIT_LEGAL_DATE_NEXT_SESSION`, `ALPHADECK_SPLIT_CALLOFF_*` | `backend/domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_POLYGON_SPLITS_PATH`, `ALPHADECK_MASSIVE_REFERENCE_MAX_NAMES` | `backend/domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_YAHOO_CHART_BASE`, `ALPHADECK_POLYGON_BASE`, `ALPHADECK_STOOQ_BASE` | `backend/domain/settings.py` | No |

## Known limits

- Every stored bar except a filled hole comes from one free, unofficial, uncontracted vendor (Yahoo). Massive.com reads are fail-open and capped: one split-reference request a pass, at most `price_gap_fill_max_names` range reads a night for fills.
- The nightly fill reaches only holes inside its window around a split (scope `split`); an older hole, or one with no split nearby, stays a hole until `pipeline.fill_price_gaps --since` or scope `all`.
- The Workbench pull, the fast lane and the onboarding job run no split detection and no gap fill. A joining name's split list comes from the onboarding batch's split-history step or the next nightly.
- A first night moves only splits of x3 or more. A smaller split depends on the vendor's own re-base being normalized; the split-basis monitor and `pipeline.repair_split_basis` catch a store left off scale.
- Benchmarks skip the split list, the gap fill, the revert hold and the guard.
- The session calendar lists NYSE closures for 2020 to 2028; outside that range any weekday counts as a session.
- A Yahoo bar's date is the UTC date of its timestamp.
- The Yahoo cache file name does not carry the range. The OTC resolver probes history with `fetch_eod`'s default one-year range into the same cache folder, so the Workbench pull that follows it (cache-first) can read that one-year file; the next nightly's forced two-year re-pull backfills the older dates as holes.

## Related

- Interactive flowchart: [price-data.html](./price-data.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Hand-off: [breakout-to-call.md](./breakout-to-call.md) (detectors, the split-night hold, the call) starts where this chart ends.
- Neighboring charts: [form-25-and-15.md](./form-25-and-15.md) (stopped tapes, Price feed repairs), [sec-ticker-files.md](./sec-ticker-files.md) (the rename pin and auto-adopt), [form-8k.md](./form-8k.md) (8-K split items), [periodic-filings.md](./periodic-filings.md) (splits read from periodic reports), [submissions-json.md](./submissions-json.md) (the submissions index the split reader walks)
- Owning repo docs: `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/FEED_LOOP.md`, `docs/FEED_MONITORS.md`, `docs/FILINGS.md`, `docs/ADMIN.md`, `docs/REPLAY.md`, `docs/INVARIANTS.md`
