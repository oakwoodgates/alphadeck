# Form 25 / 25-NSE and Form 15 processing flowchart

End-to-end processing of SEC delisting notifications (`25-NSE`, `25`) and deregistration forms (`15-12B`, `15-12G`, plus `15-15D` and `15F-*` for unpriceable evidence and secondary consumers). Unlike signal tapes, these forms feed no detector and never reach a `CallCard`. Instead, the machine derives stopped-tape classifications on read during each live nightly pass from the cached EDGAR submissions JSON, fetches Form 25 documents at most once into the immutable `forms/` cache to verify the delisted security class, excuses expected vendor 404s, and writes the inventory to the cron run artifact (the classification is stored nowhere else). The filings themselves are stored as `fact_filing_index` rows by the submissions leg, and the Thesis Gardener appends its lifecycle events to `fact_security_lifecycle`. The steward triages open rows on Admin Price Feed Repairs, while users see derived stopped-feed status through Cockpit data flags and Track Record. Read this companion alongside the interactive visual flowchart in [form-25-and-15.html](./form-25-and-15.html) and the owning docs (`docs/FEED_MONITORS.md`, `docs/ADMIN.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`).

Where this filing reaches a call or the price feed: it reaches no call. `calls/` and `signals/` read none of it, and the CallCard carries no monitor field. It reaches the price feed only as a judgment about a feed that already stopped: a `closed` reading excuses that name's vendor 404 (the fetch still runs every night), and nothing here writes `security_master.price_symbol`. The rename probe's auto-adopt and the steward's Adopt and Set do write it, but they act on the rename and probe evidence, which the rename guard reads before any Form 25. On the successor rows a Form 15 or 25 marks a predecessor link wrong direction, so no Link is offered; a steward's Link or Adopt CIK changes which CIKs the filing legs read, but the form only shapes that recommendation (invariant 10). The 8-K events paired with a Form 15 are read here as evidence words only; an item 1.03 8-K reaches a call on its own, through the 8-K tape. A Form 15 on a never-priced name is a recommendation to remove it in the basket editor; only the user's own removal changes the card. Everything else is display only: the Admin panels, the Cockpit and basket data flags, the Track Record (which counts an ended company's episodes instead of leaving them out), the Gardener's lifecycle alerts, the Stale Companies proposal and the successor rows.

Neighboring steps live in other charts: the submissions fetch, its cache and `fact_filing_index` in [submissions-json.md](./submissions-json.md); SEC's ticker map, the rename pin and the auto-adopt hand-off in [sec-ticker-files.md](./sec-ticker-files.md); the 8-K tape, where an item 1.03 filing is a risk signal of its own, in [form-8k.md](./form-8k.md). The price leg and its vendor have no chart: `docs/DATA_SOURCES.md` owns them.

Generated from the data block of [form-25-and-15.html](./form-25-and-15.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

SEC delisting notifications (`25-NSE`, `25`) and deregistration forms (`15-12B`, `15-12G`, plus `15-15D` and `15F-*` for unpriceable evidence and secondary consumers). Unlike signal tapes, these forms feed no detector and NEVER reach a CallCard: each live nightly pass reads them from the cached submissions JSON to classify stopped price tapes (`closed`, `renamed`, `unpriceable`, or plain `stale` repair) and attach deregistration evidence for steward Admin triage. The classification is kept only in the run artifact. The filings themselves are stored as rows of `fact_filing_index` (the submissions leg indexes every form), and the Thesis Gardener appends `delisting_form25` / `deregistration_form15` rows to `fact_security_lifecycle` when it runs.

- Monitor artifact: per-thesis `tape_stale` rows (`closed_at`, `renamed`, `unpriceable`, `acknowledged`, `deregistered`, `massive_ref`) and `expected_price_misses` in `data/cron_runs/<started>.json`.
- Admin triage: `GET /admin/status` and `/admin/price-feed/*` steward actions (Adopt, Set symbol, Acknowledge, Mark limited history, each with Undo/Revoke).
- Display & secondary consumers: Cockpit `price_feed_stopped` data flag, Track Record `ended_companies`, Gardener lifecycle events, Stale Companies proposals, Successor-CIK relevance, and SPAC Radar.
- Delisting Forms (Closed Monitor): `25-NSE`, `25`, `15-12B`, `15-12G` (`submissions.DELISTING_FORMS`)
- Deregistration Evidence (Form 15): `15-12B`, `15-12G`, `15-15D`, `15F-12B`, `15F-12G`, `15F-15D` (`DEREGISTRATION_FORMS`)
- Storage Model: Classification derived on read, kept in the run artifact only; the filings sit in `fact_filing_index`, Gardener events in `fact_security_lifecycle`; Form 25 docs cached forever under `forms/{acc}/{doc}`
- Call Engine Isolation: Monitor only — zero imports from `calls/` or `signals/`; never placed on `CallCard`
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #7 Inverse loudness, #9 Recall is sacred, #10 Model recommends; person decides, WB#1 Reversibility, WB#3 Honest loudness

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Delisting & deregistration form enumeration | `backend/ingest/edgar/submissions.py` | `DELISTING_FORMS, DelistingFiling, delisting_filings, DEREGISTRATION_FORMS, Deregistration, deregistration, edgar_tickers` | `E2` |
| Form 25 immutable fetch & deterministic class parser | `backend/ingest/edgar/form25.py` | `FORM_25, EQUITY, OTHER, Form25Class, class_description, class_kind, fetch_form25_class, delisted_class_is_other` | `F25_FETCH` |
| Cached SEC ticker map (rename guard 2nd source) | `backend/securities/sec_tickers.py` | `cached_tickers_by_cik, cached_tickers_for_cik` | `E1` |
| Per-name fact gathering on ingest (zero judgment) | `backend/pipeline/ingest_thesis.py` | `NameResult, _stop_facts, _tape_edge, _held_result, _is_not_found` | `E3` |
| Pure recency rule, stop classification & evidence hooks | `backend/pipeline/tape_health.py` | `is_tape_stale, stale_tapes, classify_stop, is_unpriceable, mark_deregistered, mark_massive, StaleTape` | `D_STALE` |
| Expected 404 excusal & unpriceable acknowledgments | `backend/pipeline/price_feed.py` | `mark_acknowledged, expected_miss_reasons, excuse_expected_misses, ExpectedPriceMiss` | `QUIET_404` |
| Nightly loop wiring, newly-stale diff & health page | `backend/pipeline/daily.py, cron_run_log.py` | `_run_daily_loop, assess_health, previous_stale_tapes, carried_inventory, write_cron_run_log` | `ARTIFACT` |
| Rename splice probe, auto-adopt & Massive.com evidence | `backend/pipeline/rename_probe.py, massive_evidence.py` | `run_rename_probe, run_auto_adopt, run_massive_reference` | `ENRICH_PROBES` |
| Admin Price Feed Repairs panel & steward writes | `backend/app/routers/admin_price_feed.py, admin.py` | `price_repairs_out, adopt_successor, set_symbol, acknowledge_unpriceable, mark_limited_history` | `ADM_PANEL` |
| Cockpit data flags & Track Record ended companies | `backend/pipeline/data_flags.py, app/routers/dashboards/track_record.py` | `stopped_flag, stop_readings, run_reads, ended_companies` | `FLAGS_TR` |
| Secondary consumers (Gardener, Stale Companies, Succession, SPAC) | `backend/gardener/detectors.py, platform_values/stale.py, ingest/edgar/succession.py, radar/spac.py` | `make_form25_checker, detect_lifecycle_events, propose, succession_context, KNOWN_ONLY_FORMS` | `OTHER_CONS` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Fact Gathering & Enumeration"]
        T1(["Nightly Live Pass & Ingest: pipeline/daily.py -#gt; ingest_thesis.py"])
        E1[["Submissions JSON & Ticker Map: submissions/CIK{10}.json · company_tickers_exchange.json"]]
        E2["Enumerate Forms 25 & 15 + Tickers: delisting_filings · deregistration · edgar_tickers"]
        E3["Attach Monitor Facts to NameResult: tape_edge · delisting_filings · deregistration · 404"]
    end
    subgraph S2["2. Recency Gate & Rename Guard"]
        D_STALE{"Price Tape Stale?: is_tape_stale(edge, asof, tape_stale_days)"}
        LIVE_SKIP("Live Tape — Not Classified: 0 Form 25 fetches · not emitted")
        D_RENAME{"Listed Under Another Symbol?: edgar_tickers OR sec_map_tickers disjoint from ours"}
        OUT_RENAMED(["Classify: RENAMED: renamed=True · closed_at=None · carries tickers"])
        D_EDGE{"Has Stored Last Bar?: edge is not None (needed for proximity window)"}
        OUT_UNPRICE(["Classify: UNPRICEABLE (+ Form 15): is_unpriceable · mark_deregistered · mark_acknowledged"])
    end
    subgraph S3["3. Proximity Window & Form 25 Class Check"]
        WIN["Filter & Sort Window Candidates: [edge - before_days, edge + after_days] AND filed #lt;= asof"]
        D_CAND{"Next Candidate in Window?: Iterate nearest-first until one qualifies"}
        OUT_GAP(["Classify: PLAIN STALE GAP: closed_at=None · renamed=False · repair row"])
        D_F25{"Is Candidate Form 25 / 25-NSE?: f.form in FORM_25 vs 15-12B / 15-12G"}
        F15_COUNT["Form 15 Counts Directly: 15-12B / 15-12G · 0 document fetches"]
        F25_FETCH[["Fetch & Parse Form 25 Document: forms/{acc}/{doc} · class_description() -#gt; class_kind()"]]
        D_CLASS{"Form 25 Class Reading?: delisted_class_is_other(): EQUITY #124; OTHER #124; Unknown"}
        F25_OTHER("Skip Non-Common Form 25: Warrants / preferred / units / notes -#gt; try next")
        F25_UNK["Unknown Class -#gt; Warn & Count: Paper / fetch error / unrecognized -#gt; closed"]
        OUT_CLOSED(["Classify: CLOSED (Stopped Trading): closed_at = f.filed · StaleTape.closed=True"])
    end
    subgraph S4["4. Nightly Effects & Run Artifact"]
        QUIET_404["Quiet Inventory & Excuse Price 404: StaleTape.quiet=True · excuse_expected_misses()"]
        LOUD_DIFF["Loud Repair Path & Newly-Stale Diff: Key: kind:security_id · previous_stale_tapes()"]
        ENRICH_PROBES["Massive.com, Rename Probe & Auto-Adopt: mark_massive -#gt; run_rename_probe -#gt; run_auto_adopt"]
        ARTIFACT[("Write Cron Run Log Artifact: data/cron_runs/#lt;started#gt;.json · monitor-only")]
        HEALTH_PAGE(["Emit HealthEvent Page: assess_health -#gt; tape_stale_new (non-quiet only)"])
    end
    subgraph S5["5. Admin Triage & Secondary Consumers"]
        ADM_PANEL[/"Admin Status & Price Feed Repairs: GET /admin/status · _tape_out() · price_repairs_out()"/]
        ADM_ACT(["Ratifications & Known Limitations: Adopt · Set Symbol · Acknowledge · Limited History · Undo"])
        FLAGS_TR[/"Cockpit Data Flags & Track Record: pipeline/data_flags.py · dashboards/track_record.py"/]
        OTHER_CONS[/"Gardener Lifecycle · Stale Companies · Successor-CIK Relevance · SPAC Radar: gardener/detectors.py · platform_values/stale.py · ingest/edgar/succession.py · radar/spac.py"/]
    end

    T1 --> E1
    E1 --> E2
    E2 --> E3
    E3 --> D_STALE
    E2 -.->|"shared form25 / submissions"| OTHER_CONS
    D_STALE -->|"No (fresh)"| LIVE_SKIP
    D_STALE -->|"Yes (stale)"| D_RENAME
    D_RENAME -->|"Yes (other ticker)"| OUT_RENAMED
    D_RENAME -->|"No (ours / empty)"| D_EDGE
    D_EDGE -->|"No (edge=None)"| OUT_UNPRICE
    D_EDGE -->|"Yes (has last bar)"| WIN
    OUT_RENAMED --> LOUD_DIFF
    OUT_UNPRICE -.->|"if acknowledged"| QUIET_404
    OUT_UNPRICE -->|"if unacknowledged"| LOUD_DIFF
    WIN --> D_CAND
    D_CAND -->|"None left"| OUT_GAP
    D_CAND -->|"Next nearest"| D_F25
    D_F25 -->|"No (15-12B / 15-12G)"| F15_COUNT
    D_F25 -->|"Yes (25 / 25-NSE)"| F25_FETCH
    F25_FETCH --> D_CLASS
    D_CLASS -->|"OTHER (warrant etc.)"| F25_OTHER
    F25_OTHER -->|"try next"| D_CAND
    D_CLASS -->|"Unknown (None)"| F25_UNK
    D_CLASS -->|"EQUITY"| OUT_CLOSED
    F25_UNK -->|"count (fail-safe)"| OUT_CLOSED
    F15_COUNT --> OUT_CLOSED
    OUT_CLOSED --> QUIET_404
    OUT_GAP --> LOUD_DIFF
    QUIET_404 -->|"quiet inventory + 404s"| ARTIFACT
    LOUD_DIFF --> ENRICH_PROBES
    ENRICH_PROBES --> ARTIFACT
    ARTIFACT -->|"if newly stale"| HEALTH_PAGE
    ARTIFACT -->|"carried_inventory"| ADM_PANEL
    ADM_PANEL --> ADM_ACT
    ARTIFACT -->|"run_reads()"| FLAGS_TR
```

## Steps

### 1. Fact Gathering & Enumeration

Stage `S1`: pipeline/ingest_thesis.py::_stop_facts · ingest/edgar/submissions.py

- `T1` Nightly Live Pass & Ingest (pipeline/daily.py -> ingest_thesis.py), trigger.
  Evaluates stopped price tapes only on live nightly passes (`allow_live=True`) with `tape_stale_days > 0`. Cache-only `--no-live` runs skip tape evaluation (`tape_evaluated=false`) so they never reset the newly-stale baseline.
  - Deferred onboarding names (`onboarding_deferred=True`) are excluded from tape judgment because their price leg did not run tonight.
  - Under `nightly_walk_once`, `WalkMemo` reuses a clean company walk's state facts (`tape_edge`, `delisting_filings`, `deregistration`, `edgar_tickers`, `sec_map_tickers`) across theses holding the same company.
  - Even when another writer holds a company's advisory lock (`lock_busy`), `_held_result` still reads `_tape_edge` and `_stop_facts` so the monitor never misreads a held name as missing its tape.
  - Code: `backend/pipeline/daily.py::_run_daily_loop`, `backend/pipeline/ingest_thesis.py::_ingest_one`, `backend/pipeline/ingest_thesis.py::_held_result`
  - Invariants: #1 No lookahead, #9 Recall is sacred
- `E1` Submissions JSON & Ticker Map (submissions/CIK{10}.json · company_tickers_exchange.json), external.
  Reads the company's current CIK submissions JSON, normally a cache hit because the Form 4, 8-K and 13D/G legs fetched it moments earlier under the 5-minute `RECURRING_CACHE_TTL_S` (a held `lock_busy` name ran no leg and may fetch it), plus the cached weekly SEC ticker map on disk (never fetched here).
  - Current `sec.cik` only — deliberately never walks predecessor CIKs: a predecessor's Form 15 is the succession itself, never a stop of this security's tape.
  - SEC ticker map (`sec_tickers.cached_tickers_for_cik`): disk-only read of `company_tickers_exchange.json`, memoized per `(path, mtime_ns)`. Second rename source checked whenever `edgar_tickers` did not already fire `RENAMED`.
  - Fail-open toward loud: missing CIK or a read error degrades to empty stop facts (`delisting=()`, `edgar_tickers=None`) so no tape is ever silenced on a missing read (invariant #9).
  - Code: `backend/pipeline/ingest_thesis.py::_stop_facts`, `backend/ingest/edgar/submissions.py::fetch_submissions`, `backend/securities/sec_tickers.py::cached_tickers_for_cik`
  - Invariants: #9 Recall is sacred, #11 Exact membership
- `E2` Enumerate Forms 25 & 15 + Tickers (delisting_filings · deregistration · edgar_tickers), process.
  Walks `filings.recent` (~1,000 newest filings) with pure deterministic readers. Deliberately returns ALL delisting forms rather than picking the newest: a form on file alone is never a close.
  - `delisting_filings(subs)`: collects every row in `DELISTING_FORMS` (`25-NSE`, `25`, `15-12B`, `15-12G`) as `DelistingFiling(form, filed, accession, primary_doc, cik)`, sorted newest-first; skips blank or malformed dates.
  - `deregistration(subs)`: finds the newest Form 15 / 15F in `DEREGISTRATION_FORMS` (`15-12B`, `15-12G`, `15-15D`, `15F-12B`, `15F-12G`, `15F-15D`) plus 8-K-family events in the `DEREGISTRATION_EVENT_DAYS` (45) calendar days up to it carrying items `1.03`, `2.01`, `3.03`, `5.01` or forms `8-K15D5` / `8-K15D5/A`.
  - `edgar_tickers(subs)`: upper-cased current EDGAR `tickers` tuple (`()` = lists none; `None` = not read).
  - Code: `backend/ingest/edgar/submissions.py::DELISTING_FORMS`, `backend/ingest/edgar/submissions.py::delisting_filings`, `backend/ingest/edgar/submissions.py::DEREGISTRATION_FORMS`, `backend/ingest/edgar/submissions.py::deregistration`, `backend/ingest/edgar/submissions.py::edgar_tickers`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `E3` Attach Monitor Facts to NameResult (tape_edge · delisting_filings · deregistration · 404), process.
  Carries the raw listing, filing, and tape-edge facts on `NameResult` up to `pipeline/daily.py`, where `asof` is a parameter and time is never ambient.
  - `_tape_edge` runs `latest_bar_date` (`MAX(d)` on `fact_price_eod`) AFTER the price leg and OUTSIDE its `try/except`, so a failing price leg still reports where the stored tape actually ends.
  - Also carries `price_symbol`, `price_symbol_basis` (to detect `system:rename-pin`), `price_not_found` (HTTP 404 fact for expected-miss excusal), and rename display evidence (`edgar_name`, `former_names`, item `5.03` 8-Ks).
  - No judgment runs inside `ingest_thesis.py`: `pipeline/tape_health.py` stays pure.
  - Code: `backend/pipeline/ingest_thesis.py::NameResult`, `backend/pipeline/ingest_thesis.py::_tape_edge`, `backend/pipeline/ingest_thesis.py::_is_not_found`
  - Invariants: #1 No lookahead, #6 Explainability

### 2. Recency Gate & Rename Guard

Stage `S2`: pipeline/tape_health.py::stale_tapes / classify_stop

- `D_STALE` Price Tape Stale? (is_tape_stale(edge, asof, tape_stale_days)), decision.
  Deduplicates `NameResult` rows by `security_id` (first-seen order) and tests whether the price tape has gone silent. Classification runs ONLY for tapes already judged stale.
  - Stale when `edge is None` (never priced) OR `(asof - edge).days >= tape_stale_days` (calendar days, because `domain/market_time.py` has no trading calendar).
  - At the default threshold, a Friday close stays fresh through Tuesday's pass (4 days) and reads stale on Wednesday's (5 days), tolerating a weekend plus a Monday or Friday holiday.
  - `tape_stale_days <= 0` disables the price-tape monitor completely.
  - Code: `backend/pipeline/tape_health.py::is_tape_stale`, `backend/pipeline/tape_health.py::_stale`, `backend/pipeline/tape_health.py::stale_tapes`
  - Invariants: #1 No lookahead, #7 Inverse loudness
- `LIVE_SKIP` Live Tape — Not Classified (0 Form 25 fetches · not emitted), skip.
  A security whose bars are still arriving is never classified closed or renamed, even if it carries a recent Form 25-NSE for warrants or notes.
  - Saves every Form 25 document read for active names: `classify_stop` and its `removes_other_class` hook are invoked only after `is_tape_stale` returns `True`.
  - Code: `backend/pipeline/tape_health.py::_stale`
  - Invariants: #7 Inverse loudness
- `D_RENAME` Listed Under Another Symbol? (edgar_tickers OR sec_map_tickers disjoint from ours), decision.
  Runs BEFORE delisting proximity so a ticker rename or exchange-to-OTC move with a Form 25 at the edge is never mislabeled closed.
  - Builds `ours` = `{price_symbol}` when `is_rename_pin(price_symbol_basis)` (`system:rename-pin`, where master `ticker` is already SEC's new ticker that the price leg intentionally does not read), else `{ticker, price_symbol}`.
  - Checks case-insensitive MEMBERSHIP (never `tickers[0]`, because EDGAR lists multiple classes side by side) against `edgar_tickers` first, then against cached SEC map `sec_map_tickers` (`company_tickers_exchange.json`).
  - An empty (`()`) or unread (`None`) ticker list never fires the rename guard.
  - Code: `backend/pipeline/tape_health.py::classify_stop`, `backend/domain/price_feed_basis.py::is_rename_pin`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `OUT_RENAMED` Classify: RENAMED (renamed=True · closed_at=None · carries tickers), event.
  Marks the stopped tape as a rename-starved feed gap (never closed, even if a Form 25 sits on the exact last bar) and carries the listed symbols for the nightly splice probe.
  - When the rename fired via `sec_map_tickers` (when `edgar_tickers` did not trigger it), `edgar_tickers` on the result is set to `sec_map_tickers` so `run_rename_probe` splices those symbols.
  - Display-only marker inside `tape_health.py`: never mutates `security_master.price_symbol`.
  - Code: `backend/pipeline/tape_health.py::classify_stop`, `backend/pipeline/tape_health.py::StopClassification`
  - Invariants: #6 Explainability, #9 Recall is sacred
- `D_EDGE` Has Stored Last Bar? (edge is not None (needed for proximity window)), decision.
  Checks whether the security has at least one stored price bar (`edge`). Without a last bar there is no date to measure proximity against, so a never-priced name can never be closed by `classify_stop`.
  - `edge is None` -> routed to `OUT_UNPRICE` (`is_unpriceable` is True because `kind == 'price'`, `edge is None`, `closed_at is None`, and `not renamed`).
  - `edge is not None` -> enters Stage 3 proximity window evaluation.
  - Code: `backend/pipeline/tape_health.py::classify_stop`, `backend/pipeline/tape_health.py::is_unpriceable`
  - Invariants: #9 Recall is sacred
- `OUT_UNPRICE` Classify: UNPRICEABLE (+ Form 15) (is_unpriceable · mark_deregistered · mark_acknowledged), event.
  A price row with zero stored bars that is neither closed nor renamed. Attaches Form 15 deregistration evidence when EDGAR lists no ticker, and checks steward acknowledgments.
  - `mark_deregistered(row, evidence)`: attaches `deregistration` (newest Form `15`/`15F` + 45-day 8-K events with SEC item titles only) ONLY when `row.unpriceable` AND `row.edgar_tickers == ()`. Evidence, never a class — row stays unpriceable and loud.
  - `mark_acknowledged(rows, acknowledged)`: marks `acknowledged=True` ONLY on an unpriceable row whose security has an active `price_feed_ack` (`action='acknowledge'`). An acknowledgment can never silence a tape that once had bars and later stopped.
  - Unacknowledged -> loud repair path (pages once); acknowledged -> quiet path (404 excused, still listed).
  - Code: `backend/pipeline/tape_health.py::is_unpriceable`, `backend/pipeline/tape_health.py::mark_deregistered`, `backend/pipeline/price_feed.py::mark_acknowledged`
  - Invariants: #6 Explainability, #9 Recall is sacred, WB#3 Honest loudness

### 3. Proximity Window & Form 25 Class Check

Stage `S3`: pipeline/tape_health.py · ingest/edgar/form25.py

- `WIN` Filter & Sort Window Candidates ([edge - before_days, edge + after_days] AND filed <= asof), process.
  Filters `delisting_filings` (`25-NSE`, `25`, `15-12B`, `15-12G`) to filings near the tape's last bar and visible by `asof` (invariant #1), then sorts nearest-first so document reads stop at the first qualifying form.
  - Window bounds: `max(0, before_days)` before `edge` (Form 25 is filed ahead of removal) and `max(0, after_days)` after `edge` (Form 15 deregistration often lags delisting by weeks). Negative settings clamp to 0.
  - No-lookahead guard (invariant #1): requires `f.filed <= asof` so a filing the night could not have seen never explains the stop.
  - Sort key: `(abs((f.filed - edge).days), -f.filed.toordinal())` — nearest calendar distance to `edge` first; exact distance tie goes to the later filing.
  - Code: `backend/pipeline/tape_health.py::classify_stop`, `backend/domain/settings.py::Settings.tape_closed_before_days`
  - Invariants: #1 No lookahead, #3 Deterministic triggers
- `D_CAND` Next Candidate in Window? (Iterate nearest-first until one qualifies), decision.
  Walks the sorted window candidates one by one. Stops immediately on the first filing that counts as this security's close, minimizing Form 25 document reads.
  - If no candidate falls inside the window, or every Form 25 candidate in the window was rejected as another security class (`OTHER`), the loop exhausts and classifies the tape as a plain stale feed gap.
  - Code: `backend/pipeline/tape_health.py::classify_stop`
  - Invariants: #9 Recall is sacred
- `OUT_GAP` Classify: PLAIN STALE GAP (closed_at=None · renamed=False · repair row), event.
  Default loud classification when no qualifying delisting or deregistration filing explains the stopped tape. Keeps the row visible and pageable so a silent vendor gap is never hidden.
  - Covers stopped tapes with no delisting filings, filings outside the proximity window, or only warrant/preferred/unit/note Form 25s inside the window.
  - Code: `backend/pipeline/tape_health.py::classify_stop`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred
- `D_F25` Is Candidate Form 25 / 25-NSE? (f.form in FORM_25 vs 15-12B / 15-12G), decision.
  Applies the security-class document check ONLY to removal-from-listing forms (`25`, `25-NSE`). Deregistration forms (`15-12B`, `15-12G`) count directly with zero document fetches.
  - `FORM_25 = frozenset({'25', '25-NSE'})` (parity-pinned between `tape_health.py` and `form25.py` by test).
  - Because candidates are checked nearest-first, if a `15-12G` sits nearer `edge` than a `25-NSE`, the `15-12G` closes the tape immediately without opening the `25-NSE`.
  - Code: `backend/pipeline/tape_health.py::FORM_25`, `backend/ingest/edgar/form25.py::FORM_25`
  - Invariants: #3 Deterministic triggers
- `F15_COUNT` Form 15 Counts Directly (15-12B / 15-12G · 0 document fetches), process.
  A Form `15-12B` or `15-12G` inside the proximity window closes the tape without fetching a document, setting `closed_at = f.filed`.
  - Only `15-12B` and `15-12G` are members of `DELISTING_FORMS` for `classify_stop` (`15-15D` and `15F-*` are in `DEREGISTRATION_FORMS` for unpriceable evidence and secondary consumers).
  - Code: `backend/ingest/edgar/submissions.py::DELISTING_FORMS`, `backend/pipeline/tape_health.py::classify_stop`
  - Invariants: #3 Deterministic triggers
- `F25_FETCH` Fetch & Parse Form 25 Document (forms/{acc}/{doc} · class_description() -> class_kind()), external.
  Fetches the Form 25 / 25-NSE document once through the polite `EdgarClient` into the never-expiring `forms/` cache (`_IMMUTABLE_PREFIXES`), extracts the class description, and maps its leading phrase to `EQUITY`, `OTHER`, or `None`.
  - URL & cache: `form4_doc_url(cik, accession, primary_doc)` strips any `xsl.../` display prefix; cached forever at `forms/{accession}/{doc_name}`. Paper filings (`.paper` or blank doc), missing CIK, or any HTTP/decode error never raise — they return `Form25Class(text=None, kind=None, why=...)`.
  - Two document shapes (`class_description`): (1) XML `<descriptionClassSecurity>...</descriptionClassSecurity>` (exchange-filed `25-NSE`); (2) SEC HTML/text Form 25 template between `(Address...)` and `(Description of class of securities)` (issuer-filed `25`), stripping leading residue. Matches over 400 chars return `None`.
  - Leading-phrase classification (`class_kind`): splits on `;`, cuts each class before its explanation (`_HEAD_CUT`: `,`, `(`, `each`, `to purchase`, `exercisable`, `representing`, `consisting`, `convertible into`, `expiring`, `and`, `par value`, etc.), then matches in fixed order: (1) depositary (`ADS`/`ADR`/`Dep Shs`) -> `EQUITY` unless segment names preferred or debt -> `OTHER`; (2) preferred/pfd/preference, notes/debentures/bonds, warrants/rights -> `OTHER`; (3) units -> `OTHER` unless partnership/limited partner/beneficial interest/common units -> `EQUITY`; (4) common/ordinary/beneficial interest/capital stock -> `EQUITY`; (5) else `None`.
  - Multi-class reduction: ANY `EQUITY` segment -> `EQUITY`; else ANY `None` -> `None`; only ALL-`OTHER` -> `OTHER`.
  - Code: `backend/ingest/edgar/form25.py::fetch_form25_class`, `backend/ingest/edgar/form25.py::class_description`, `backend/ingest/edgar/form25.py::class_kind`, `backend/ingest/edgar/client.py::_IMMUTABLE_PREFIXES`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `D_CLASS` Form 25 Class Reading? (delisted_class_is_other(): EQUITY | OTHER | Unknown), decision.
  Applies the asymmetric fail-safe policy: only a positive `OTHER` reading skips the Form 25; both `EQUITY` and `None` (unknown) count as this security's delisting.
  - `EQUITY`: removed the common, ordinary, or ADS equity -> counts as closed.
  - `OTHER`: removed only warrants, units, rights, notes, debentures, or preferred shares -> `delisted_class_is_other` returns `True`, skipping this Form 25 and trying the next-nearest window filing.
  - `None` (unknown): fail-safe fallback -> prints one warning line naming ticker, accession, filed date, and `why`, returns `False`, and counts as closed.
  - Code: `backend/ingest/edgar/form25.py::delisted_class_is_other`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `F25_OTHER` Skip Non-Common Form 25 (Warrants / preferred / units / notes -> try next), skip.
  Rejects a Form 25 whose every listed class is `OTHER` (for example, expiring SPAC warrants or redeemed preferred depositary shares) so it cannot silence a common-stock feed gap.
  - Loops back to `D_CAND` to test the next-nearest candidate in the proximity window (for example, a slightly later `15-12G` or separate common-stock `25-NSE`).
  - Code: `backend/pipeline/tape_health.py::classify_stop`, `backend/ingest/edgar/form25.py::OTHER`
  - Invariants: #9 Recall is sacred
- `F25_UNK` Unknown Class -> Warn & Count (Paper / fetch error / unrecognized -> closed), process.
  When a Form 25 has no CIK, is a `.paper` filing, fails to fetch, has no class line, or names an unrecognized class, `delisted_class_is_other` prints one warning line with `why` and still counts it.
  - Never raises inside the nightly pass and never silences an unknown silently: the printed warning names the security, form, accession, filing date, and exact `why`.
  - Code: `backend/ingest/edgar/form25.py::fetch_form25_class`, `backend/ingest/edgar/form25.py::delisted_class_is_other`
  - Invariants: #6 Explainability
- `OUT_CLOSED` Classify: CLOSED (Stopped Trading) (closed_at = f.filed · StaleTape.closed=True), event.
  Marks the stopped price tape as legitimately closed on the qualifying filing's `filed` date. Kept in the monitor inventory forever (invariant #9) but treated as expected and quiet (#7, WB#3).
  - Derive-on-read only: nothing persisted to a database table. If a ticker relists or resumes pricing, bars arrive, `is_tape_stale` turns `False`, and the closed classification clears on its own.
  - Code: `backend/pipeline/tape_health.py::classify_stop`, `backend/pipeline/tape_health.py::StaleTape.closed`
  - Invariants: #6 Explainability, #7 Inverse loudness, #9 Recall is sacred, WB#3 Honest loudness

### 4. Nightly Effects & Run Artifact

Stage `S4`: pipeline/price_feed.py · pipeline/daily.py · pipeline/cron_run_log.py

- `QUIET_404` Quiet Inventory & Excuse Price 404 (StaleTape.quiet=True · excuse_expected_misses()), process.
  Handles `closed` and `acknowledged` unpriceable rows: keeps them off the newly-stale page and removes expected vendor HTTP 404s from `NameResult` errors so `ingest_fresh` stays meaningful.
  - `expected_miss_reasons` + `excuse_expected_misses` (`pipeline/price_feed.py`): strips the `price` leg error ONLY when `price_not_found` is `True` (HTTP 404) and records an auditable `ExpectedPriceMiss(reason='closed'|'acknowledged')`. Non-404 price errors (5xx, timeout) and other legs stay loud.
  - The nightly price fetch STILL runs for closed and acknowledged names so a relisted name or newly served ticker is noticed automatically instead of becoming self-perpetuating.
  - Code: `backend/pipeline/tape_health.py::StaleTape.quiet`, `backend/pipeline/price_feed.py::expected_miss_reasons`, `backend/pipeline/price_feed.py::excuse_expected_misses`
  - Invariants: #6 Explainability, #7 Inverse loudness, #9 Recall is sacred
- `LOUD_DIFF` Loud Repair Path & Newly-Stale Diff (Key: kind:security_id · previous_stale_tapes()), process.
  Computes the cross-run newly-stale diff for all non-quiet rows (`renamed`, unacknowledged `unpriceable`, plain `stale` gap) BEFORE tonight's artifact is written.
  - Diff key is `f'{kind}:{security_id}'` (never the ticker, so ticker-less names and renames diff accurately).
  - Both current and baseline (`cron_run_log.previous_stale_tapes`, per-thesis carry-forward) exclude quiet rows (`closed` and `acknowledged`). A name moving `closed -> repair` or whose acknowledgment is revoked pages ONCE as news.
  - Renamed and unacknowledged unpriceable vendor 404s stay in `NameResult.leg_errors` and mark `ingest_fresh=False` until repaired.
  - Code: `backend/pipeline/daily.py::_run_daily_pass_locked`, `backend/pipeline/cron_run_log.py::previous_stale_tapes`
  - Invariants: #7 Inverse loudness, #9 Recall is sacred, WB#3 Honest loudness
- `ENRICH_PROBES` Massive.com, Rename Probe & Auto-Adopt (mark_massive -> run_rename_probe -> run_auto_adopt), process.
  Runs serially after `tape_stale_new` diffing and before `write_cron_run_log` to attach third-party symbol reference evidence and splice-verified rename recommendations.
  - `run_massive_reference` (`mark_massive`): runs first on EVERY non-closed `PRICE` row (`tape_crosscheck.names_of`, including acknowledged unpriceable rows; capped per night and carried forward across passes) to attach Massive.com ticker overview (`listed`, `active`, `type`, `delisted_utc`) and grouped-day `traded_on`. Evidence, never a class.
  - `run_rename_probe`: fetches each EDGAR symbol for `renamed` rows into a throwaway cache and splices against stored bars (`>= 5` shared closes, median ratio within 1%); also probes other EDGAR symbols for unacknowledged `unpriceable` rows (excluding acknowledged), marking listing class by convention (`/ADR`, OTC 5th letter `Y`/`F`).
  - `run_auto_adopt`: automatically adopts ONLY a `system:rename-pin` row that passes the strict splice rule (`>= 20` shared bars, exact x1.000), logging an undoable `system:auto-adopt` change; all other renames wait for steward Adopt (invariant #10).
  - Code: `backend/pipeline/rename_probe.py::run_rename_probe`, `backend/pipeline/rename_probe.py::run_auto_adopt`, `backend/pipeline/massive_evidence.py::run_massive_reference`, `backend/pipeline/tape_health.py::mark_massive`
  - Invariants: #6 Explainability, #10 Model recommends; person decides
- `ARTIFACT` Write Cron Run Log Artifact (data/cron_runs/&lt;started>.json · monitor-only), store.
  Serializes every thesis's `tape_stale` inventory (including quiet closed/acknowledged rows, `deregistered`, and `massive_ref`), `expected_price_misses`, `tape_stale_new`, `rename_probe`, and the pass's exact thresholds.
  - Strictly isolated from the call engine: `tape_health.py` imports nothing from `calls/` or `signals/`, and no day-varying monitor field ever enters `CallCard` (preserving `record_if_changed` idempotency).
  - Serves as the durable per-thesis carry-forward inventory (`carried_inventory`) read by Admin, Cockpit data flags, Track Record, and the next pass's diff.
  - Code: `backend/pipeline/cron_run_log.py::build_run_payload`, `backend/pipeline/cron_run_log.py::write_cron_run_log`, `backend/pipeline/cron_run_log.py::carried_inventory`
  - Invariants: #1 No lookahead, #6 Explainability
- `HEALTH_PAGE` Emit HealthEvent Page (assess_health -> tape_stale_new (non-quiet only)), event.
  Notifies the env ops channel once when new non-quiet price tapes go stale. Benign class: the nightly cron did its job and a feed needs steward triage, so Admin's cron verdict does not turn `unhealthy`.
  - Closed tapes and acknowledged unpriceable tapes never appear in `HealthEvent.tape_stale_new`.
  - Sent to the environment notifier, never to individual user workspace webhooks.
  - Code: `backend/pipeline/daily.py::assess_health`, `backend/notify/__init__.py::HealthEvent`
  - Invariants: #7 Inverse loudness, WB#3 Honest loudness

### 5. Admin Triage & Secondary Consumers

Stage `S5`: app/routers/admin_price_feed.py · data_flags.py · gardener/ · platform_values/

- `ADM_PANEL` Admin Status & Price Feed Repairs (GET /admin/status · _tape_out() · price_repairs_out()), ui.
  Overlays the newest carried live run artifact with live Postgres repair tables (`price_symbol_change`, `price_feed_ack`, `security_master`) to present stopped tapes across Feed Freshness (`_tape_out`) and Price Feed Repairs (`price_repairs_out`).
  - `closed` (`price_repairs_out`): quiet list showing `closed_at` and last bar `edge` — no repair needed; top-level `expected_misses` counts excused 404s across both `closed` and `acknowledged` rows.
  - `renamed` (`price_repairs_out`): loud list with `edgar_tickers`, EDGAR entity name, `formerNames`, item `5.03` 8-Ks, splice-probe candidates, and `massive_ref`.
  - `unpriceable` (`price_repairs_out`): loud list with vendor error, `deregistered` (Form 15/15F + 45-day 8-K SEC item titles -> recommends removing in basket editor), unpriced probe candidates, and `massive_ref`.
  - Plain stale gaps (`OUT_GAP`): not in `price_repairs_out`; rendered in Feed Freshness (`tape`) via `admin.py::_tape_out`. `acknowledged` & `limitations` render as quiet lists with one-click revoke/undo.
  - Code: `backend/app/routers/admin_price_feed.py::price_repairs_out`, `backend/app/routers/admin.py::_tape_out`, `backend/app/main.py`
  - Invariants: #6 Explainability, #9 Recall is sacred, WB#3 Honest loudness
- `ADM_ACT` Ratifications & Known Limitations (Adopt · Set Symbol · Acknowledge · Limited History · Undo), trigger.
  Every steward repair under `/admin/price-feed/*` (`require_super_admin`) writes an append-only audit row in one transaction with an exact Undo/Revoke inverse (WB#1).
  - `POST /{id}/adopt` (`operator:adopt`): sets `price_symbol` from probed EDGAR candidates (refreshes entity name for renames; cross-class ADR/ordinary requires `confirm_class` when `price_feed_cross_class_adopt='confirm'`, or 409 when `'refuse'`). Undo restores prior columns byte-for-byte.
  - `POST /{id}/set-symbol` (`operator:set`): validates a steward-typed symbol with one live throwaway vendor pull (`>= 1` bar) before setting `price_symbol`.
  - `POST /{id}/acknowledge` (`operator:acknowledge`): appends `price_feed_ack` (`action='acknowledge'`) for an unpriceable row -> quiet + 404 excused until `/acks/{id}/revoke`.
  - `POST /{id}/limited-history` (`operator:limited-history`): marks a 1..5-bar vendor feed (`action='limited_history'`) with required reason; NEVER quiets a stale tape or excuses a 404. Basket removal for Form 15 rows stays in the basket editor (no second delete path).
  - Code: `backend/app/routers/admin_price_feed.py::adopt_successor`, `backend/app/routers/admin_price_feed.py::set_symbol`, `backend/app/routers/admin_price_feed.py::acknowledge_unpriceable`, `backend/app/routers/admin_price_feed.py::mark_limited_history`
  - Invariants: #10 Model recommends; person decides, WB#1 Reversibility
- `FLAGS_TR` Cockpit Data Flags & Track Record (pipeline/data_flags.py · dashboards/track_record.py), ui.
  Consumes the nightly carried `StopReading` (`closed_at`, `renamed`, `acknowledged`, `edge`) for display and evaluation without re-deriving EDGAR evidence on request.
  - Cockpit `stopped_flag` (`pipeline/data_flags.py`): emits `KNOWN_WRONG` `price_feed_stopped` naming why (`Stopped trading <edge>: a delisting form was filed <closed_at>` when `closed_at <= asof`, renamed, no price on file, or plain gap), or returns `None` for acknowledged unpriceable rows. Only today's view borrows the carried reading (history views never leak today's EDGAR state, #1), and a reading whose `edge` differs from the view's last bar is dropped. It marks price, volume and market cap cells; it changes no call.
  - Track Record `ended_companies` (`app/routers/dashboards/track_record.py`): counts a stopped-feed company as genuinely ended ONLY when carried `closed_at <= asof` matches this stop's `edge` (never uses the heuristic `security_master.status`). An ended company's episodes are counted (a horizon past the stop reads path ended); any other stopped feed leaves its episodes out. Evaluation display only: no call changes.
  - The basket dashboards (`dashboards/baskets.py`) read the same `price_feed_stopped` flag. Display only.
  - Code: `backend/pipeline/data_flags.py::stopped_flag`, `backend/pipeline/data_flags.py::run_reads`, `backend/app/routers/dashboards/track_record.py::ended_companies`
  - Invariants: #1 No lookahead, #6 Explainability
- `OTHER_CONS` Gardener Lifecycle · Stale Companies · Successor-CIK Relevance · SPAC Radar (gardener/detectors.py · platform_values/stale.py · ingest/edgar/succession.py · radar/spac.py), ui.
  Four additional backend modules reuse `form25.py`, `submissions.py`, or `fact_filing_index` for Form 25 and Form 15 detection outside the nightly tape-health monitor. None of them feeds a call.
  - Gardener Lifecycle (`gardener/detectors.py`, run by `python -m pipeline.gardener` or the Build Studio `POST /theses/{id}/gardener-check`, which runs cache-only; not part of the nightly): emits `delisting_form25` (suppressing `OTHER` classes via `make_form25_checker` -> `form25.delisted_class_is_other`; in cache-only mode with active tickers, an uncached Form 25 is suppressed too) and `deregistration_form15` via `deregistration()` (suppressed when `edgar_tickers` is non-empty), within a 180-day lookback. With apply it WRITES: appends each event to `fact_security_lifecycle` (DATA) and sets the card's `thesis_candidate` lifecycle alert; the Lifecycle Alerts roll-up (`radar/lifecycle.py`) displays them.
  - Stale Companies (`platform_values/stale.py`): reads stored `fact_filing_index` (0 SEC requests) for `DEREGISTRATION_FORMS` (`15-12B/G/15D`, `15F-*`) then `25`/`25-NSE` filed on or after the picked share count's date to propose `deregistered` or `delisted` on read (steward decides, #10).
  - Successor-CIK & Predecessor Links (`ingest/edgar/succession.py`, `pipeline/successor_cik.py`, nightly, off the same `_stop_facts` read): surfaces predecessor `15-12B/G/15D` (+ `/A`) as evidence; flags `wrong_direction` when a CIK files an exit form (`EXIT_FORMS`: `15*`/`25*`) on or after its succession report unless it later filed a non-amended periodic report while still listing a ticker. A steward Adopt CIK re-points `security_master.cik`, which every filing leg then reads.
  - SPAC Radar (`radar/spac.py`): includes `25` and `25-NSE` in `KNOWN_ONLY_FORMS` to record delisting/completion events for known blank-check shells.
  - Code: `backend/gardener/detectors.py::make_form25_checker`, `backend/gardener/detectors.py::detect_lifecycle_events`, `backend/pipeline/gardener.py::run_gardener`, `backend/platform_values/stale.py::propose`, `backend/ingest/edgar/succession.py::succession_context`, `backend/radar/spac.py::KNOWN_ONLY_FORMS`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #10 Model recommends; person decides

## Data extracted

| Source | Raw field | Derived or artifact field | Rules and notes | Node |
|---|---|---|---|---|
| submissions/CIK<10>.json (filings.recent) | form, filingDate, accessionNumber, primaryDocument, cik | DelistingFiling (in memory) | Matched against `DELISTING_FORMS` (`25-NSE`, `25`, `15-12B`, `15-12G`), sorted newest-first. Malformed dates skipped. The in-memory list is never stored; the same filings are stored separately as `fact_filing_index` rows by the submissions leg (see `submissions-json.md`). | `E2` |
| submissions/CIK<10>.json (filings.recent) | form, filingDate, accessionNumber, primaryDocument, items | Deregistration (artifact deregistered) | Newest Form 15 / 15F in `DEREGISTRATION_FORMS` (`15-12B`, `15-12G`, `15-15D`, `15F-12B`, `15F-12G`, `15F-15D`) plus 8-K-family events in the 45 days up to it (`1.03`, `2.01`, `3.03`, `5.01`, or `8-K15D5` / `8-K15D5/A`). Only item codes serialize; SEC item titles derive on read. | `E2` |
| submissions/CIK<10>.json | tickers | edgar_tickers (artifact) | Upper-cased current EDGAR ticker tuple (`()` = none listed; `None` = unread). Checked by membership, never `tickers[0]`. | `E2` |
| company_tickers_exchange.json (disk cache) | cik -> ticker rows | sec_map_tickers (in memory) | Disk-only memoized map (`sec_tickers.cached_tickers_for_cik`); second rename-guard source checked whenever `edgar_tickers` did not already fire `RENAMED`. | `E1` |
| fact_price_eod (Postgres) | MAX(d) | tape_edge (artifact edge) | Read after the price leg and outside its `try/except`; `None` when never priced. | `E3` |
| Form 25-NSE XML (forms/{acc}/{doc}) | &lt;descriptionClassSecurity> | Form25Class(text, kind, why) | Primary extraction shape for exchange-filed `25-NSE`; entities unescaped, tags stripped, whitespace collapsed, max 400 chars. | `F25_FETCH` |
| Form 25 HTML / text (forms/{acc}/{doc}) | Text between (Address...) and (Description of class of securities) | Form25Class(text, kind, why) | Fallback extraction shape for issuer-filed Form `25`; strips leading template residue, max 400 chars. | `F25_FETCH` |
| class_kind() leading-phrase parser | Semicolon-split class heads (cut at _HEAD_CUT) | EQUITY \| OTHER \| None | Fixed order: depositary (unless preferred/debt) -> preferred/debt/warrant/right -> unit (unless partnership/common/beneficial-interest) -> equity -> `None`. Any `EQUITY` wins; else any `None`; only all-`OTHER` yields `OTHER`. | `D_CLASS` |
| Price leg failure (HTTP 404) | httpx.HTTPStatusError status 404 | ExpectedPriceMiss (artifact) | Excused from `NameResult.leg_errors` ONLY for `closed` or `acknowledged` unpriceable rows; non-404 errors stay loud. | `QUIET_404` |
| Deliberately ignored | security_master.status heuristic | (never used for closed) | Ignored. `parse_identity` `status` (`active`/`inactive`) is a listing-presence heuristic, never a delisting verdict (`classify_stop` and `track_record.ended_companies` never trust it). | `D_STALE` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Gate | Price tape recency | `edge is None` OR `(asof - edge).days >= tape_stale_days` | Stale -> enter `classify_stop`; fresh -> skip with 0 Form 25 fetches | Settings.tape_stale_days | `D_STALE` |
| Classify | Rename guard (EDGAR + SEC map) | `edgar_tickers` or `sec_map_tickers` is non-empty and disjoint from `ours` (`{price_symbol}` if `system:rename-pin`, else `{ticker, price_symbol}`) | `renamed=True` (loud repair, never closed, even with a Form 25 at `edge`) | — | `D_RENAME` |
| Classify | Last bar required for close | `edge is None` (never priced) and not renamed | `is_unpriceable=True` (can never close by proximity); attaches Form 15 `deregistered` evidence when `edgar_tickers == ()` | — | `D_EDGE` |
| Classify | Proximity window & no-lookahead | Filing in `DELISTING_FORMS` with `filed <= asof` and `edge - before_days <= filed <= edge + after_days` | Sorted nearest to `edge` (tie -> later filing); out-of-window filings ignored | Settings.tape_closed_before_days, tape_closed_after_days | `WIN` |
| Class Check | Form 25 vs Form 15 scope | `f.form in {'25', '25-NSE'}` vs `15-12B` / `15-12G` | `15-12B` / `15-12G` count directly (0 fetches); `25` / `25-NSE` invoke `removes_other_class` | Fixed | `D_F25` |
| Class Check | Form 25 class policy | `class_kind` returns `EQUITY`, `OTHER`, or `None` (unknown) | `OTHER` -> skip filing and try next window candidate; `EQUITY` -> close; `None` -> warn once and close (fail-safe) | Fixed (invariant #3) | `D_CLASS` |
| Nightly | Quiet vs loud & 404 excusal | `StaleTape.closed` OR `StaleTape.acknowledged` (unpriceable only) | `quiet=True` (off newly-stale page) and vendor HTTP 404 moved to `ExpectedPriceMiss`; price fetch still runs nightly | — | `QUIET_404` |
| Nightly | Auto-adopt strict guard | `renamed` row with `price_symbol_basis == 'system:rename-pin'` passes strict splice | Adopts SEC's new ticker (`system:auto-adopt`, undoable); every other rename waits for steward Adopt (invariant #10) | — | `ENRICH_PROBES` |
| Admin | Cross-class unpriced adopt | Candidate `listing_class` differs from member's (ADR vs foreign ordinary) | Requires `confirm_class=True` when `confirm`; always 409 when `refuse` | Settings.price_feed_cross_class_adopt | `ADM_ACT` |
| Admin | Known feed limitation guard | Live vendor pull returns `1..5` bars and non-blank reason | Appends `price_feed_ack` (`action='limited_history'`); NEVER quiets stale rows or excuses 404s | LIMITED_HISTORY_MAX_VENDOR_BARS | `ADM_ACT` |

## Trace scenarios

1. Common Form 25-NSE -> Closed (good): A delisted company's tape stops (`>= tape_stale_days`). Neither EDGAR nor SEC's ticker map lists another symbol. A Form `25-NSE` inside the proximity window is fetched once into `forms/`, parses `'Common Stock'` -> `EQUITY`, sets `closed_at`, goes quiet, excuses any vendor 404, and surfaces on Admin, Cockpit data flags, and Track Record.
   Path: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [No (ours / empty)] -> D_EDGE [Yes (has last bar)] -> WIN -> D_CAND [Next nearest] -> D_F25 [Yes (25 / 25-NSE)] -> F25_FETCH -> D_CLASS [EQUITY] -> OUT_CLOSED -> QUIET_404 [quiet inventory + 404s] -> ARTIFACT [carried_inventory] -> ADM_PANEL -> FLAGS_TR`
2. Warrant Form 25-NSE -> Ignored (warn): A stale tape carries a recent Form `25-NSE` for expiring warrants (`'Redeemable Warrants...'`). `form25.class_kind` reads `OTHER`, `delisted_class_is_other` returns `True`, and `classify_stop` loops back to try the next window form. With none left, the tape stays a LOUD plain stale gap and pages once.
   Path: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [No (ours / empty)] -> D_EDGE [Yes (has last bar)] -> WIN -> D_CAND [Next nearest] -> D_F25 [Yes (25 / 25-NSE)] -> F25_FETCH -> D_CLASS [OTHER (warrant etc.)] -> F25_OTHER [try next] -> OUT_GAP -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT [if newly stale] -> HEALTH_PAGE -> ADM_PANEL`
3. Form 15-12G Near Last Bar (good): A company files Form `15-12G` within `tape_closed_after_days` of its last bar (or as the next-nearest candidate after a preferred-share Form 25 is skipped). Form 15 is outside `FORM_25`, so it closes the tape directly with 0 document fetches and excuses vendor 404s.
   Path: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [No (ours / empty)] -> D_EDGE [Yes (has last bar)] -> WIN -> D_CAND [Next nearest] -> D_F25 [No (15-12B / 15-12G)] -> F15_COUNT -> OUT_CLOSED -> QUIET_404 [quiet inventory + 404s] -> ARTIFACT [carried_inventory] -> ADM_PANEL`
4. Old Form 25 Outside Window (warn): A company carries a historical Form `25-NSE` filed well outside `[edge - before_days, edge + after_days]` (for example, an old warrant delisting months before the common tape stopped). A form on file alone never closes a tape: `WIN` excludes it and the row stays a LOUD plain stale gap.
   Path: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [No (ours / empty)] -> D_EDGE [Yes (has last bar)] -> WIN -> D_CAND [None left] -> OUT_GAP -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT [if newly stale] -> HEALTH_PAGE -> ADM_PANEL`
5. Unreadable Form 25 -> Unknown (warn): A window Form 25 is a `.paper` filing, lacks a CIK, fails to fetch, or has an unrecognized class description. `fetch_form25_class` never raises (`kind=None`), `delisted_class_is_other` prints one warning line naming `why`, and the fail-safe counts it as a close.
   Path: `D_EDGE [Yes (has last bar)] -> WIN -> D_CAND [Next nearest] -> D_F25 [Yes (25 / 25-NSE)] -> F25_FETCH -> D_CLASS [Unknown (None)] -> F25_UNK [count (fail-safe)] -> OUT_CLOSED -> QUIET_404 [quiet inventory + 404s] -> ARTIFACT`
6. Rename Overrides Form 25 (drop): A company exits an exchange (filing a Form `25-NSE` at its last bar) and trades under a new ticker listed in EDGAR or SEC's cached ticker map. The rename guard fires FIRST: the row is marked `renamed` (never closed), `run_rename_probe` splices candidates, and the steward ratifies via Admin Adopt.
   Path: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [Yes (other ticker)] -> OUT_RENAMED -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT [if newly stale] -> HEALTH_PAGE -> ADM_PANEL -> ADM_ACT`
7. Never-Priced + Form 15 Evidence (drop): A member with zero stored bars (`edge=None`) and empty EDGAR tickers (`()`) cannot close by proximity. It lands in `unpriceable`; `mark_deregistered` attaches its newest Form `15`/`15F` and 45-day 8-K events (SEC item titles only). Unacknowledged, it pages once; the steward either removes it in the basket editor or quiets it via `ADM_ACT` Acknowledge.
   Path: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [No (ours / empty)] -> D_EDGE [No (edge=None)] -> OUT_UNPRICE [if unacknowledged] -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT [if newly stale] -> HEALTH_PAGE -> ADM_PANEL -> ADM_ACT`

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| Nightly stopped-tape classification, Form 25 class read, Massive.com reference, rename probe, artifact write, health page | Machine (cron sidecar), steward (`POST /admin/run-daily`), or operator (`python -m pipeline.daily`) | Runs on live passes (`allow_live=True`) inside `pipeline.daily.run_daily_pass`; admin trigger guarded by `require_super_admin` |
| `GET /admin/status` (Feed Freshness `_tape_out` incl. plain stale gaps; Price Feed Repairs `price_repairs_out` for closed/renamed/unpriceable) | Steward | `require_super_admin` on admin routers (`backend/app/main.py`, pinned by `tests/app/test_auth_gate.py`) |
| `/admin/price-feed/{id}/adopt`, `/set-symbol`, `/acknowledge`, `/limited-history`, `/changes/{change_id}/undo`, `/acks/{ack_id}/revoke`, `/limitations/{mark_id}/revoke` | Steward | `require_super_admin` (`backend/app/main.py`); append-only tables (`price_symbol_change`, `price_feed_ack`) with exact Undo/Revoke (WB#1) |
| Basket removal for deregistered unpriceable names | The card's user, in their own workspace | Standard basket editor routes (no delete path inside Admin Price Feed Repairs) |
| `POST /theses/{thesis_id}/gardener-check` (cache-only Gardener run with apply) and `python -m pipeline.gardener --apply` | Any signed-in user on a card in their workspace; the CLI is the operator's | `require_user` and `get_thesis_or_404`; writes `fact_security_lifecycle` (DATA) and the card's `thesis_candidate` lifecycle alert |
| Cockpit `price_feed_stopped` data flag and Track Record `ended_companies` | Any signed-in user (own workspace) | `require_user`; display and evaluation read only |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_TAPE_STALE_DAYS`, `ALPHADECK_FUND_SHARES_STALE_DAYS` | `backend/domain/settings.py` | No |
| `ALPHADECK_TAPE_CLOSED_BEFORE_DAYS`, `ALPHADECK_TAPE_CLOSED_AFTER_DAYS` | `backend/domain/settings.py` | No |
| `ALPHADECK_PRICE_FEED_CROSS_CLASS_ADOPT` | `backend/domain/settings.py` | No |
| `ALPHADECK_MASSIVE_REFERENCE_MAX_NAMES` | `backend/domain/settings.py` | Yes |
| `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_USER_AGENT` | `backend/domain/settings.py` | Yes |
| `ALPHADECK_NIGHTLY_WALK_ONCE` | `backend/domain/settings.py` | Yes |

## Known limits

- Only `filings.recent` (~1,000 newest filings) on the security's current CIK is walked for delisting and deregistration forms; older `filings.files[]` archive pages and predecessor CIKs are not walked for stopped-tape classification.
- `DELISTING_FORMS` in `classify_stop` includes `25-NSE`, `25`, `15-12B`, and `15-12G`; `15-15D` and foreign-issuer `15F-*` forms are covered by `submissions.DEREGISTRATION_FORMS` (unpriceable evidence, Gardener, Stale Companies), while `ingest/edgar/succession.py` defines its own `EXIT_FORMS` for succession checks.
- Form 25 class parsing (`form25.py`) reads leading phrases per `;`-separated segment. A description that leads with another class and lists common stock after a comma (`"Warrants, Common Stock"`), or a company name carrying a class word (`"Preferred Bank Common Stock"`), reads `OTHER` (erring toward the loud direction so a genuine close stays visible rather than silencing a gap).
- Because `domain/market_time.py` deliberately has no trading calendar, `tape_stale_days` counts calendar days; a rare two-session market closure adjacent to a weekend can trip a live tape for one night before clearing on the next session.
- A never-priced company (`edge is None`) can never be classified closed by proximity, even with a Form 15 on file: it remains a loud unpriceable row carrying `deregistered` evidence until the steward acknowledges it or sets a symbol the vendor serves, or the user removes it in the basket editor.
- The nightly price fetch still executes for closed and acknowledged names (costing one vendor request per name per night) so a relisted security or a vendor that starts serving bars clears itself automatically.
- Cockpit `stopped_flag` borrows today's carried nightly classification only on the live record view (`clock == "record"`, never on history views, invariant #1). Track Record `ended_companies` checks `r.closed_at <= asof and r.edge == reads[sid].since` against `flags_reader.run_reads()` without a separate `clock == "record"` gate.

## Related

- Interactive flowchart: [form-25-and-15.html](./form-25-and-15.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Reaches no call. Reaches the price feed only by excusing a closed name's vendor 404. Display only: Admin, Cockpit and basket data flags, Track Record counting, Gardener lifecycle alerts, Stale Companies proposals, successor rows.
- Neighboring charts: [submissions-json.md](./submissions-json.md) (the cached submissions and `fact_filing_index`), [sec-ticker-files.md](./sec-ticker-files.md) (SEC's ticker map, the rename pin, auto-adopt), [form-8k.md](./form-8k.md) (the 8-K tape, whose item 1.03 is a risk signal of its own)
- Owning repo docs: `docs/FEED_MONITORS.md`, `docs/ADMIN.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`, `docs/STALE_COMPANIES.md`, `docs/BUILD_STUDIO.md` (the Gardener), `docs/SUCCESSION.md`, `docs/dashboards/track-record.md`, `docs/INVARIANTS.md`
