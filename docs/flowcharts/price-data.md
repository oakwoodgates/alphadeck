# Price data flowchart

> **Verified against code, 2026-12-29.** The 58 backend files this chart cites are unchanged since that check (docstrings, comments and whitespace aside).

How an end-of-day price bar gets into Alpha Deck and becomes readable by a detector, traced from the code. Bars come from Yahoo's chart API. Massive.com is not the bar source: it supplies the split reference, fills tonight's session (and an older one near a split) where Yahoo served no close, and cross-checks tonight's closes. The nightly pass updates the split list before each company's price leg; the price leg then stores only settled session bars, on the split list's scale, as append-only versions. The chart ends where the bars are readable on the public clock; the `breakout-to-call` chart starts there.

Where this reaches a call: through the bars a detector reads (stage 6) and through the split list, which decides each bar's scale. The split-night hold sits at the call seam, in the next chart. Everything in stage 5 is display: the monitors, the Admin readouts and the Cockpit data flags never feed a call (invariant 3). Read this companion beside the interactive chart, [price-data.html](./price-data.html), and the owning docs (`docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/FEED_LOOP.md`, `docs/FEED_MONITORS.md`, `docs/FILINGS.md`).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [price-data.html](./price-data.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

How an end-of-day price bar gets into `fact_price_eod` and becomes readable by a detector. Bars come from Yahoo's chart API through the `PriceSource` seam; Massive.com is not the bar source: it lists splits, fills tonight's session (and an older one near a split) where Yahoo served no close, and cross-checks tonight's closes. Before each company's price leg the nightly updates the split list (Massive.com's split reference and the company's SEC filings must agree, or the steward decides). The price leg then withholds unsettled and no-session bars, fills holes, puts pre-split bars on the list's scale, re-versions restated bars (holding a revert), lets a split's pre-split writes land all at once or not at all, and appends. Monitors and Admin show what is missing, held or off scale. On the public clock a bar counts from its session's settle instant, on the scale of the view's day.

- `fact_price_eod` (DATA, append-only versions), `price_bar_fill` (each filled bar's provenance), `price_bar_vendor_read` (Yahoo's answers beside a protected bar), `price_restatement_hold` (a held revert, operational).
- `security_split`, the split list (DATA, append-only versions): what the price leg, the history views, the split-night hold and the market cap scale by.
- Run artifact blocks and Admin readouts: missing closes, split-basis defects, unlisted split jumps, stopped tapes, the Massive.com cross-check; Cockpit data flags on read.
- Bar source: Yahoo chart API (`YahooPriceSource`, 2y range; benchmarks 5y), cache-first under `data/price_cache`
- Massive.com roles: Split reference (one request a pass), gap-fill raw bars, tonight's grouped day for the fill and the cross-check; off without `MASSIVE_API_KEY`
- Settled: A bar dated d is stored only from d at `price_settle_time` (18:00 market time), and only for a session day
- Scale: Every bar on the split list's scale; only `confirmed` splits and `announced` ones whose first session arrived apply
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #7 Inverse loudness, #9 Recall is sacred, #10 Model recommends; person decides, #12 Two tenant scopes, WB#1 Reversibility, WB#2 Keep it visible

## Path

- **1. What starts a pull** (pipeline/daily.py · pipeline/onboarding.py · app/routers/workbench.py (`start_member_load`) · pipeline/ingest_benchmarks.py)
  - `T_JOIN` A New Name Joins a Basket: A basket write that adds companies starts their load: a few new names take the fast lane (a ...
  - `T_NIGHT` Nightly Pass: The one path that runs every step.
  - `T_STEW` Steward Actions and Repair CLIs: The Admin Splits and Price feed repairs actions, and the operator's repair and backfill CLIs.
  - `T_BENCH` Benchmark Leg (SPY, IWM): Seeds the two benchmark master rows, pulls each tape from Yahoo (five years, forced re-pull) and runs its ...
- **2. The split list, before the price leg** (pipeline/detect_splits.py · domain/splits.py · pipeline/split_history.py · app/routers/admin_splits.py)
  - `SHIST` Split History for a Joining Name: A live basket member with no `security_split_history` row (or an incomplete one with attempts left) gets the `backfill_splits` ...
  - `SREF` Massive.com Split Reference: One date-only query for the whole market's splits executed since 30 days before the as-of, future announced splits ...
  - `SSEC` SEC Split Filings: The company's 8-Ks with split items, 6-Ks and Reg A forms filed in the last 60 days, each ...
  - `SLIST` The Split List: One logical split per security and key date, each change a new version naming its author.
  - `SDEC` Two Sources Agree Exactly?: Confirmed (announced while the first session is ahead) only when a non-superseded SEC filing states Massive.com's exact ratio ...
  - `SREV` Needs Review or Set Aside: A split one source cannot settle is the loud list on Admin Splits and a `split_needs_review` flag on ...
  - `SSTEW` Admin Splits: the Steward Decides: Each split shows Massive.com's row beside the SEC passage.
- **3. Symbol, fetch and the settle guard** (ingest/prices/source.py · eod_loader.py · settle.py · resolve_symbol.py)
  - `SYM` Pick the Price Symbol: The leg asks the vendor for `price_symbol or ticker`; the bars land under the same `security_id` either way.
  - `FETCH` Yahoo Chart Pull: The live bar source is Yahoo's chart API (free, no key).
  - `DVEND` Vendor Served Bars?: A 404, a network fault, or a cache miss on a cache-only pass raises out of the price ...
  - `SETTLE` Settle Guard and No-Session Dates: A bar dated d is kept only once the clock reaches d at `price_settle_time` (18:00 market time); an ...
  - `NOTICKER` No Ticker: A security with no listed ticker returns an empty receipt with no request and no error.
  - `LINEAGE` Renames and Successors: The tape belongs to one `security_id`.
  - `VFAIL` Price Leg Error: The error rides the name's result and the run artifact; a newly failing name and leg pages once ...
  - `WITHHELD` Unsettled Bar Withheld: A pull before the settle time (during the session, or after the close but before 18:00 market time) ...
- **4. Fill, scale, restate and append** (ingest/prices/ingest_security.py · gap_fill.py · split_normalize.py · restatement.py · split_guard.py)
  - `DGAP` A Session Left Without a Close?: Candidates: settled sessions after the tape's first bar with no vendor bar and no stored bar.
  - `NORM` Put Pre-Split Bars on the List's Scale: For each split in force, a fresh bar dated before it is read against the stored bar: a ...
  - `DOVER` Older Bar Restated?: The overlap with the store splits three ways: holes (dates never stored) always land; bars in the newest ...
  - `HOLD` Revert Held Whole: Operational state: the pull date and the bars it saw, upserted in the pass's own transaction. `fact_price_eod` stays ...
  - `GFILL` Massive.com Fills the Hole: Tonight's session comes from the grouped day already fetched (no request); an older one costs one range read ...
  - `FIRSTN` Rescale the Stored History: When the store holds no bar on or after an in-force split's first session, reads RAW across it ...
  - `DGUARD` Pre-Split Writes on One Scale?: Runs for a guarded split (its first night, or a store reading RAW at it) when the pass ...
  - `REFUSE` Pre-Split Writes Refused: Nothing before the split is written tonight; the post-split bars still append.
  - `STORE` Append Versions to fact_price_eod: Tail bars, holes, fills and accepted restatements append as new versions (`valid_from` = d, `recorded_at` stamped now, never ...
- **5. Monitors, flags and the steward** (pipeline/missing_closes.py · tape_crosscheck.py · split_basis.py · split_jumps.py · app/routers/admin*.py)
  - `STALE` Stopped Tape Classified: The tape edge (`MAX(d)`) feeds the stopped-tape monitor: a tape silent for `tape_stale_days` (5 calendar days) is classified ...
  - `MON` Nightly Price Monitors: Four monitors read what tonight's legs stored; none writes a bar.
  - `ADMIN` Admin Shows the Night: Feed freshness and Price feed repairs (stopped tapes), missing closes, the Massive.com cross-check, the split-basis panel, and the ...
  - `ADMACT` Steward Repairs the Feed: Adopt a probed symbol, set a typed one, acknowledge a never-priced name, mark a 1 to 5 bar ...
  - `FLAGS` Data Flags on a Row: A price, volume or market-cap cell is grayed or hidden when its tape is in doubt: `possible_unconfirmed_split` (the ...
- **6. Readable on the public clock** (db/public_clock.py · signals/base.py · domain/splits.py::on_view_scale)
  - `PUBCLK` When a Bar Becomes Public: A bar's first version counts from its session's settle instant (d at `price_settle_time`, market time); a later version ...
  - `PIT` PointInTimeData Reads the Tape: Detectors read bars only through the as-of view fixed at (asof, known_at, clock): the newest version per date ...
  - `VIEW` On the View Day's Scale: A history view puts each bar on its own day's scale: the splits in force by the view's ...
  - `HANDOFF` Readable by a Detector: The bars are now a settled, versioned, single-scale tape on the public clock.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Settle guard | `now >= d` at `price_settle_time` in market time | Stored tonight, else withheld for a later pass | `SETTLE` |
| Session day | `is_scheduled_day(d)` | Weekend or NYSE closure bars are never stored | `SETTLE` |
| Two sources agree | Same ratio exactly; a trading date equal, a legal date within 2 sessions | `confirmed` (or `announced` before the first session), also when one source and the stored tape agree on a reverse split of x1.8 or more; else `needs_review` | `SDEC` |
| Distribution set-aside | Forward, under the factor, Massive.com only, no filing about a split | Set aside automatically, listed grayed | `SDEC` |
| In force | `confirmed` or `announced`, and its first session on or before the market day | Applied by every reader; anything else rescales nothing | `SLIST` |
| Gap-fill scope | A settled hole after the first bar; scope `tonight`: tonight's session, or within the window of the newest split, or vendor silent since | Massive.com's raw bar fills it, or the refusal is listed | `DGAP` |
| Whose bar tonight gets | Both sources' answers for tonight, in the order of `price_session_source` (`yahoo` by default). A listed split in force may explain a gap (within 3% of its factor); then the check is `tape_crosscheck_tolerance` and a cent | The first source's bar, whole and as served, labeled `agreed`, `disagreed` or `one_source`. A Massive.com bar must be on the session's own scale; with no Yahoo bar beside it, it must also fit the stored history and continue a tape that has not stopped. With `yahoo` the answers are only labeled | `GFILL` |
| Two prices a split apart | A gap of x1.8 or more either way that no split in force explains | `held`: the bar nearer the last stored close is kept; nothing is stored when that price has no bar. With `massive`, one `price_session_held` row on Admin | `GFILL` |
| Yahoo re-bases before a split is in force | `massive` only. A listed split not in force on the session, at most 2 sessions ahead or already past, and Yahoo's closes stand its factor from the stored ones: within 3%, at least three of the newest five sessions, four in five agreeing | The exact factor is divided out of Yahoo's series before anything reads it; no stored bar moves until the split is in force | `GFILL` |
| A split in review that has traded | `massive` only, in the nightly. A `needs_review` split on or after its listed first session whose step shows in the stored closes. The price leg puts what it sees to the split list (`settle_traded`, `SplitDetector.settle`, `with_rebase`) | The list confirms it (`auto:yahoo+price`) when Yahoo moved its history by exactly the listed ratio, Massive.com's close stepped by about it on the listed first session (x1.8 or more), and every filing in its window was read, states no other ratio and calls nothing off. The split is then in force for the rest of the pass and the whole company moves that night, in one transaction with the confirm. Never: two Massive.com ratios, a restated SEC date, a demoted split, or one a person decided | `GFILL` |
| A split in review that is not confirmed | `massive` only. Any condition above fails, or both sources show the split trading before its listed first session | Prices never move for a `needs_review` split: Yahoo's move is undone, the real step stays in the store, and the company is one `price_session_held` row a night naming the first condition that failed (or `check its date`), for as long as the stored closes step by about the listed ratio. The card's split-night hold covers a step of x3 or more for three sessions (the breakout-to-call chart). Once the list has the split in force, the next pass moves the whole pre-split history once and the row ends | `GFILL` |
| Yahoo moves its history and no split is listed | `massive` only. Its newest closes share one move of x1.8 or more that nothing listed explains | Yahoo's history is left out of the pass and the stored history stays; a lone bar that move away is not stored; one Admin row a night until a split is listed, the company's only `price_session_held` row whatever the night's label | `GFILL` |
| Previous session read again | `price_gap_fill` not `off`, or `price_session_source` set to `massive`; the session before the as-of on the market calendar (Monday reads Friday's). One request; a failed or empty read changes nothing, keeps nothing and never pages | The re-read is kept beside the first read, and one function (`MassiveBarSource`) picks the copy: the re-read when there is one, else the first. So tonight's cross-check gets tonight's first read (the only copy yet); a carried finding of the previous session, its hole and its stored Massive.com bar get the re-read | `GFILL` |
| Update a stored Massive.com bar | The previous session's newest version is a Massive.com fill Yahoo does not replace tonight; the re-read traded it and its close or volume differs at all (by 0.5% of the close or 5% of the volume when Yahoo returned no bars; open, high and low alone never write a version); no split in force after the session, no split factor on the fill row; with `price_protect_massive` on, no unlisted move counted tonight for any protected bar of the company | One new version, its `price_bar_fill` row holding the re-read's raw values, factor 1 and the fill's own reason; still protected. Otherwise nothing is written, and the pass counts why, a company whose price step failed as skipped | `GFILL` |
| The recorded Yahoo pair after an update | `price_protect_massive` on, and the re-read updated the bar | A new pair is recorded only when either close moved 0.5% or Yahoo's volume 5%; otherwise the older pair stays, and its Massive.com close can be the first read's | `GFILL` |
| Late symbol | The previous session is a hole, the re-read traded it, scope `tonight` or `all`, and no refusal holds (a split in force after it, a pending split on or before it, a stopped tape, no earlier price, no trade in the file). An unlisted move does not block it | Filled from the re-read with reason `reread`, counted apart from tonight's fills; no range request | `DGAP` |
| When a re-read bar counts from | The public clock (`db/public_clock.py`) | An updated version counts from when it was stored; a late first version from its session's settle. A replay as of the first night sees the first volume. A recorded call never changes; later nights read the new volume | `STORE` |
| Normalize a run | Store continuous at a local edge, boundary agrees, 90% of the run matches | Run rescaled or divided back; else passes as served | `NORM` |
| First night | No stored bar on or after the split, store RAW across it, factor x3 or more | Whole pre-split history rescaled, guarded. A split under x3 moves the history only when Yahoo's own history does, whichever source is asked first | `FIRSTN` |
| Restatement compare | Newest 3 sessions exact; older past 0.5% close or 5% volume | New version; a revert set is held whole | `DOVER` |
| Protected bar and a split | A split in force after the bar whose factor its `price_bar_fill` row does not carry. Only an observed move rescales it: a first night of x3 or more; else the unprotected bars beside it, each one's close now against its own version when the protected bar's current version was stored; else, unless one of those is seen not to have moved, Yahoo's close tonight for the protected sessions against its last recorded answer. The move must be within 3% of an exact product of the splits the bar lacks, four in five of the readable moves must agree, and they must come from at least three different sessions | Every bar that lacks the same splits is rescaled from the store by the exact listed factor, judged with the other pre-split writes where the split is guarded, and stays protected. Otherwise it is left as it is and counted on Admin (`price_protected_scale`). Yahoo or a neighbor standing a split apart from the bar, with no move seen, rescales nothing | `DGUARD` |
| Protected bar | `price_protect_massive` on, or `price_session_source` set to `massive` (both off by default), and the session's newest stored version is a Massive.com fill | Yahoo's bar for that session leaves the pull before the compare and is kept in `price_bar_vendor_read`; the stored bar stays. Off: Yahoo's next differing close or volume replaces the fill as a new version | `DOVER` |
| All or nothing | Pre-split writes leave one scale, no split-sized step, the split-basis rules clean, provenance written | One stamp, or none of tonight's pre-split writes | `DGUARD` |
| Cross-check disagreement | Log ratio of Yahoo's close (or its last price that day) to Massive.com's raw close past the tolerance | `disagree` row, display only | `MON` |
| A finding and the re-read | An open finding of the previous session whose Massive.com close the re-read changed | Judged on the new close; the row names the first one, and the run counts those judged again and closed. Yahoo's own close, stored or recorded, is what is judged; its last price counts only while the session has no stored close. On a bar that is itself Massive.com's, with no Yahoo close recorded, the finding stays open and shows the updated close beside Yahoo's last price: Massive.com never settles its own finding | `MON` |
| Close of zero or less | Yahoo's close for a session is zero or negative | Refused by the reader for every caller (`parse_yahoo_chart`): the session reads as blank, so the gap fill may fill it and a close already stored stays. Each refused session that has settled is one `price_close_refused` row on Admin's Skipped filings card, per company and session, SPY's and IWM's included | `FETCH` |
| Open, high or low that cannot be right | A new bar's open, high or low is zero or less, its high is below its low, or its close is outside its range by more than the larger of a cent and 0.5% of the close | The figures that cannot be trusted are stored blank and the close and volume are kept (`bar_range.checked_range`); one `price_range_refused` row on Admin's Skipped filings card per company and session, naming Yahoo or Massive.com. A bar already stored keeps its figures | `FETCH` |
| Benchmark restatement window | Exact compare over the newest settled sessions | Revised bars re-versioned; older ones never | `T_BENCH` |

## Scenarios

1. A Normal Night: a Close Lands: `T_NIGHT [one request] -> SREF -> SDEC [agree] -> SLIST [splits in force] -> SYM -> FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [no hole] -> NORM -> DOVER [write set] -> DGUARD [one scale] -> STORE [versions] -> PUBCLK -> PIT [history view] -> VIEW -> HANDOFF`
2. A Reverse Split Is Announced Tonight: `T_NIGHT [per company] -> SSEC -> SREF -> SDEC [agree] -> SLIST [splits in force] -> SYM -> FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [no hole] -> NORM [first night] -> FIRSTN -> DGUARD [one scale] -> STORE [versions] -> PUBCLK -> PIT [history view] -> VIEW -> HANDOFF`
3. Only One Source Lists a Split: `T_NIGHT [one request] -> SREF -> SDEC [otherwise] -> SREV -> SSTEW [steward's version] -> SLIST [splits in force] -> SYM`
4. The Vendor Returns Nothing (404): `T_NIGHT [one request] -> SREF -> SDEC [agree] -> SLIST [splits in force] -> SYM -> FETCH -> DVEND [404 or error] -> VFAIL [edge still read] -> STALE [Price feed repairs] -> ADMIN -> ADMACT -> FLAGS`
5. One Session Comes Back Without a Close: `T_NIGHT -> SLIST [splits in force] -> SYM -> FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [hole in scope] -> GFILL [joins the pull] -> NORM -> DOVER [write set] -> DGUARD [one scale] -> STORE [after the loop] -> MON -> ADMIN`
6. A New Name Joins a Basket: `T_JOIN [onboarding batch] -> SHIST -> SDEC [agree] -> SLIST [splits in force] -> SYM -> FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [no hole] -> NORM -> DOVER [write set] -> DGUARD [one scale] -> STORE [tape edge] -> STALE`
7. The Vendor Flips Old Bars Back: `T_NIGHT -> SYM -> FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [no hole] -> NORM -> DOVER [revert] -> HOLD`
8. A Split-Shaped Jump Nobody Listed: `FETCH -> DVEND [bars] -> SETTLE [settled session bars] -> DGAP [no hole] -> NORM -> DOVER [write set] -> DGUARD [one scale] -> STORE [versions] -> PUBCLK -> PIT [history view] -> VIEW -> HANDOFF -> MON -> ADMIN`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Nightly wiring of the price steps | `backend/pipeline/daily.py` | `_run_daily_pass_locked, build_gap_source, run_daily` | `T_NIGHT` |
| Per-company legs and the price leg's receipt | `backend/pipeline/ingest_thesis.py` | `ingest_thesis, _ingest_one, _tape_edge, print_split_lines, print_fill_line` | `T_NIGHT` |
| Onboarding lanes | `backend/pipeline/onboarding.py, backend/app/routers/workbench.py` | `run_batch, _run_leg, _split_history_step, start_member_load` | `T_JOIN` |
| Benchmark tape | `backend/pipeline/ingest_benchmarks.py, backend/securities/benchmarks.py` | `ingest_benchmarks, plan_benchmark_bars, BENCHMARKS` | `T_BENCH` |
| Split detection, matching and planning | `backend/pipeline/detect_splits.py, backfill_splits.py, split_history.py` | `SplitDetector, detect_security, plan_against, match_polygon, fill` | `SDEC` |
| Split rules (pure) | `backend/domain/splits.py` | `decide, with_tape, decide_sec_only, applicable, pending, scale_after, on_view_scale` | `SDEC` |
| Massive.com sources | `backend/ingest/polygon_splits.py, massive_bars.py` | `PolygonSplitSource, MassiveBarSource, GroupedDay, default_bar_source` | `SREF` |
| Steward split review | `backend/app/routers/admin_splits.py` | `confirm_split, confirm_split_values, add_split, reject_split, revoke_split, restore_split` | `SSTEW` |
| Symbol resolution | `backend/ingest/prices/resolve_symbol.py, symbol_search.py, backend/securities/price_symbol.py` | `resolve_price_symbol, search_quotes, propose_price_symbol` | `SYM` |
| Fetch and settle | `backend/ingest/prices/source.py, eod_loader.py, settle.py` | `YahooPriceSource, fetch_eod, parse_yahoo_chart, withhold_unsettled, withhold_closed_days` | `FETCH` |
| The price write path | `backend/ingest/prices/ingest_security.py, gap_fill.py, split_normalize.py, restatement.py, split_guard.py, protected_scale.py, vendor_read.py` | `ingest_bars_for_security, plan_overlap, plan_fill, normalize, decide, judge, protected_bars, plan_rescale, carry_fills` | `STORE` |
| Monitors | `backend/pipeline/missing_closes.py, tape_crosscheck.py, split_basis.py, split_jumps.py` | `run_missing_closes, run_tape_crosscheck, run_split_scan, run_jump_scan` | `MON` |
| Feed repairs and lineage | `backend/app/routers/admin_price_feed.py, backend/pipeline/rename_probe.py` | `adopt_successor, set_symbol, acknowledge_unpriceable, link_predecessor, run_auto_adopt` | `ADMACT` |
| Public clock and the read | `backend/db/public_clock.py, backend/signals/base.py` | `public_versions_sql, public_time_sql, PointInTimeData, price_history` | `PUBCLK` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| The nightly pass (`python -m pipeline.daily`, `POST /admin/run-daily`) | The cron sidecar; the steward; the operator | The call-of-record lock; `require_super_admin` on the admin router (`backend/app/main.py`) |
| The fast lane on a basket write (`start_member_load`) | Any signed-in user adding names to a card in their workspace | `require_user`; one `price_pull` allowance unit per name (a steward is exempt); the global ingest cap |
| The staged onboarding job (`python -m pipeline.onboarding`) | The cron script's onboarding loop; the operator | Refuses inside the nightly window and while a pass holds the call-of-record lock |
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
| `ALPHADECK_PRICE_GAP_FILL`, `ALPHADECK_PRICE_GAP_FILL_SPLIT_SESSIONS`, `ALPHADECK_PRICE_GAP_FILL_MAX_NAMES` | `backend/domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_PRICE_PROTECT_MASSIVE`, `ALPHADECK_PRICE_SESSION_SOURCE` | `backend/domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_TAPE_CROSSCHECK`, `ALPHADECK_TAPE_CROSSCHECK_TOLERANCE` | `backend/domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_SPLIT_DISTRIBUTION_*`, `ALPHADECK_SPLIT_SEC_RESTATE_DAYS`, `ALPHADECK_SPLIT_LEGAL_DATE_NEXT_SESSION`, `ALPHADECK_SPLIT_CALLOFF_*` | `backend/domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_POLYGON_SPLITS_PATH`, `ALPHADECK_MASSIVE_REFERENCE_MAX_NAMES` | `backend/domain/settings.py` | Yes (backend, cron) |
| `ALPHADECK_YAHOO_CHART_BASE`, `ALPHADECK_POLYGON_BASE`, `ALPHADECK_STOOQ_BASE` | `backend/domain/settings.py` | No |

## Known limits

- Every stored bar except a filled hole comes from one free, unofficial, uncontracted vendor (Yahoo). Massive.com reads are fail-open and capped: one split-reference request and two whole-market files a pass (tonight's, and the previous session's again), at most `price_gap_fill_max_names` range reads a night for fills.
- The nightly fill reaches tonight's session and holes inside its window around a split (scope `tonight`); an older hole with no split nearby stays a hole until `pipeline.fill_price_gaps --since` or scope `all`.
- The fast lane and the onboarding job run no split detection and no gap fill. A joining name's split list comes from the onboarding batch's split-history step or the next nightly.
- A first night moves only splits of x3 or more. A smaller split depends on the vendor's own re-base being normalized; the split-basis monitor and `pipeline.repair_split_basis` catch a store left off scale.
- Benchmarks skip split scaling, the revert hold and the guard, and are filled for tonight's session and the previous one only, from the two files.
- The previous session's file is read again once, on the next session's pass. A revision Massive.com makes later is never picked up, nor is one for a company no thesis walked that night. A session that agreed in the cross-check is not judged again when its close changes.
- What the second read changed shows in Admin's Record freshness block, one quiet line under the missing closes and the closes filled from Massive.com.
- After several missed nights only the latest previous session is read again. A pass run again for an older session takes that session's re-read copy as its own file.
- With `price_protect_massive` off, a later Yahoo close that matches the first read but not the update can be held one night as a revert, once the session is older than the newest 3.
- A file never read on its own night (Massive.com down, or no pass) is read for the first time by the next pass. It fills holes and updates only a bar a range read stored near a split, and the Admin line says it was the first read.
- A bar the re-read may not update because the history made an unlisted move or a split is in force after its session keeps the first read's volume for good: no later pass reads that file again. The unlisted-move rule applies each night while that count stands, to updates only, never to a late fill.
- Every stored version of a bar dated before a later listed split counts from its session's settle, so a replay from before that split then sees the updated volume on the first night too.
- `price_protected_scale` on Admin's Skipped filings card counts, per company, four kinds of protected session: unlisted (at least three different sessions share one move, within 3% and four in five agreeing, of about 5% or more that is no listed factor), unclear (the bar lacks a listed split and no observed move says to follow it), revised (its fill factor is no longer a product of listed splits), and Yahoo's answers not recorded (the scale it answered on is not settled).
- Unclear includes a bar that is only waiting for Yahoo to re-base, a session filled after its neighbors were re-based, one Yahoo first priced after its re-base, and a tape where fewer than three sessions can be compared. The first clears itself; no nightly pass clears the others. The operator's `pipeline.repair_split_basis` does, unless it refuses the company: a split as small as 3-for-2 can be too close to call for it, and the bar then stays as it is and counted.
- With `price_protect_massive` on, a split no source has listed leaves a step at a protected bar until it is listed: Yahoo's re-based bars land around it and it stays on the old scale, because only a listed split's factor is ever applied. Meanwhile it is counted as unlisted when three sessions moved together. With fewer, or a smaller move, there is no such row, and Yahoo's answer for the session, once it gives one, shows as a cross-check disagreement of the split's size. When Yahoo's own answers for three or more protected sessions made the move, tonight's are not recorded, so it stays readable. A step of x1.8 or more on inverse volume can also reach the split-basis monitor, and one of x3 or more the Splits panel's unlisted jumps. The first pass after the split is listed rescales the bar, if its neighbors' move is on record or Yahoo's was left unrecorded.
- Three or more sessions of one series moving together by about a factor a protected bar lacks read as that split, whatever moved them: the unprotected bars beside it, or Yahoo's own answers when none of those says anything. A split under x1.8 has no guard behind it on a later night.
- `--revoke` of a nightly rescale is applied again by the next pass while the split is still listed and Yahoo's last recorded answer is from before its re-base. Fix the split list first.
- When a split's first night and Yahoo's re-base for another split fall on the same night, a protected bar takes the first-night split only, then waits as unclear.
- A small listed split (under x1.8) moves a protected bar by the same rule and its exact factor. On its first night the guard still judges the pre-split writes, but only by the split-basis rules and the check for a split-sized step at an edge: its two boundary checks need x1.8. They land at one stamp with a provenance file. On a later night no guard applies: the bar lands with the pass's own writes and no provenance file, so `--revoke` cannot undo it.
- A listed split whose ratio or first session is corrected after a bar was rescaled leaves the bar with a factor the list no longer has. Only a first night still moves it; it is counted as revised on Admin. It clears when the list has that factor again, or when the operator revokes the pass that rescaled the bar (`pipeline.repair_split_basis --revoke STAMP`, possible only where that pass left a provenance file and its bars are still the newest); the bar then lacks the corrected split and follows the rule above.
- SPY and IWM bars stored from Massive.com are protected too when `price_protect_massive` is on, and are never rescaled: the benchmark leg applies no split. When the bars beside one are restated it is not counted either; only the cross-check shows it.
- A Massive.com bar rescaled for a split keeps its `price_bar_fill` row whether `price_protect_massive` is on or off (first night, `pipeline.repair_split_basis`, `--revoke`), so split evidence never reads it as Yahoo's print and it never closes a last-price disagreement.
- Protection is enforced where every price is written (`ingest_prices`): a row that would replace a protected bar is refused with the fixed text `refused: would replace protected Massive.com bars (N)`, N a count. A write marked as a rescale is let through: the pass's own split rescale and `pipeline.repair_split_basis` (apply and `--revoke`). The bar stays Massive.com's and stays protected.
- Yahoo's answer for a protected session is recorded only on a live forced pull: one row the first time (a blank included), then a row only for a priced answer that is the first priced one or has moved 0.5% in close or 5% in volume from the last, or whose Massive.com close beside it moved 0.5%. The two closes of a row are on the scale Yahoo answered on; an answer whose scale is not settled is left out and counted, and until a later pull settles it the cross-check keeps judging the older pair. Split evidence reads the first priced print; with none recorded it skips the Massive.com bar.
- The session calendar lists NYSE closures for 2020 to 2028; outside that range any weekday counts as a session.
- A Yahoo bar's date is the UTC date of its timestamp.
- A refused Yahoo close (zero or less) is not counted when its session has not settled or its date has no session: no pass would have stored it. A day Yahoo sends twice, once with a good close and once with zero, keeps its bar and is not a refusal. Its row is loud on the night it is new and quiet after. It stays while Yahoo keeps sending that close inside the history read nightly (two years for a company, five for SPY and IWM), also after Massive.com has filled the session, and leaves once Yahoo sends a real close or none, or the company is no longer walked. Only the nightly's two price legs put it on Admin: the onboarding job, a Workbench pull and the hand-run tools (`ingest_benchmarks`, `fill_price_gaps` in its dry run and its apply) refuse it at once and print it, so it reaches Admin with the next nightly that walks the company, if Yahoo still sends it. The nightly fill reaches only tonight's session, the previous session and sessions near a split, so an older refused session with nothing stored stays empty. A leg that fails after its pull still reports the refusal that night. Yahoo's volume is stored with no sign check. An open, high or low that cannot be right is left blank by both readers before the bar is stored (`bar_range.checked_range`): a figure of zero or less, or not a number, is blanked alone; a high below the low, or a close outside the range by more than the larger of a cent and 0.5% of the close, blanks all three. The close and volume stay and nothing is guessed. Each such session is a `price_range_refused` row on the same card, naming Yahoo or Massive.com, and is still listed when the leg fails after its pull. A bar already stored keeps its figures. No detector or call rule changed with the refusal; what they read can, since such a close is no longer stored.
- The Yahoo cache file name does not carry the range. The OTC resolver probes history with `fetch_eod`'s default one-year range into the same cache folder, so a cache-first pull that follows it can read that one-year file; the next nightly's forced two-year re-pull backfills the older dates as holes.

## Acceptance questions

1. The market closed at 4 pm and the nightly pulls my name at 5 pm market time. Is today's bar stored, and from when can a detector read it?
2. Massive.com lists a reverse split for my name but no SEC filing states it. Is the price history rescaled, and who settles it?
3. Tonight Yahoo serves today's bar with no close for half the market, and for one name it also serves no bar for a session last week, with no split near either. What does the nightly store for each, and where would I see it?
4. Yahoo revises the close of a bar from two weeks ago by 3%. What is stored, and does a call replayed as of last week see the new close?
5. Yahoo returns a 404 for my name every night from tonight. What happens to its tape, and where and when does it show?
6. With `price_protect_massive` on, Yahoo answers tonight for a session whose stored bar came from Massive.com, 4% away from it. What is stored, where is Yahoo's answer kept, where does the disagreement show and until when, and what would a 1-for-2 reverse split next week do to that bar?
7. Massive.com's grouped day disagrees with the close Yahoo sent tonight for one name, and Yahoo sent no close at all for another. What is each checked against, does either change the stored close or the call, and where is it shown?
8. Last night's close for a name was stored from Massive.com, and tonight Massive.com's file for that session has 12% less volume. What is stored, what does a replay as of last night see, does last night's recorded call change, and what does tonight's call read?
9. Friday's file was never read because Massive.com was down. What does Monday's pass ask for, what can it store for Friday, and what does Admin say?
10. Last night Yahoo's last price disagreed with the Massive.com close that was stored, and tonight's second read of that file moves the close to Yahoo's price. Does the disagreement close, and why?
11. Tonight Yahoo sends a close of 0 for one company and for SPY, and the same 0 again tomorrow night. What is stored for each tonight, where does the steward see it, is it loud on both nights, and does any call rule change?

## Related

- Interactive flowchart: [price-data.html](./price-data.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Hand-off: [breakout-to-call.md](./breakout-to-call.md) (detectors, the split-night hold, the call) starts where this chart ends.
- Neighboring charts: [form-25-and-15.md](./form-25-and-15.md) (stopped tapes, Price feed repairs), [sec-ticker-files.md](./sec-ticker-files.md) (the rename pin and auto-adopt), [form-8k.md](./form-8k.md) (8-K split items), [periodic-filings.md](./periodic-filings.md) (splits read from periodic reports), [submissions-json.md](./submissions-json.md) (the submissions index the split reader walks)
- Owning repo docs: `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/FEED_LOOP.md`, `docs/FEED_MONITORS.md`, `docs/FILINGS.md`, `docs/ADMIN.md`, `docs/REPLAY.md`, `docs/INVARIANTS.md`
