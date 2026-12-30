# Form 25 / 25-NSE and Form 15 processing flowchart

> **Verified against code, 2026-12-29.** The 24 backend files this chart cites are unchanged since that check (docstrings, comments and whitespace aside).

End-to-end processing of SEC delisting notifications (`25-NSE`, `25`) and deregistration forms (`15-12B`, `15-12G`, plus `15-15D` and `15F-*` for unpriceable evidence and secondary consumers). Unlike signal tapes, these forms feed no detector and never reach a `CallCard`. Instead, the machine derives stopped-tape classifications on read during each live nightly pass from the cached EDGAR submissions JSON, fetches Form 25 documents at most once into the immutable `forms/` cache to verify the delisted security class, excuses expected vendor 404s, and writes the inventory to the cron run artifact (the classification is stored nowhere else). The filings themselves are stored as `fact_filing_index` rows by the submissions leg, and the Thesis Gardener appends its lifecycle events to `fact_security_lifecycle`. The steward triages open rows on Admin Price Feed Repairs, while users see derived stopped-feed status through Cockpit data flags and Track Record. Read this companion alongside the interactive visual flowchart in [form-25-and-15.html](./form-25-and-15.html) and the owning docs (`docs/FEED_MONITORS.md`, `docs/ADMIN.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`).

Where this filing reaches a call or the price feed: it reaches no call. `calls/` and `signals/` read none of it, and the CallCard carries no monitor field. It reaches the price feed only as a judgment about a feed that already stopped: a `closed` reading excuses that name's vendor 404 (the fetch still runs every night), and nothing here writes `security_master.price_symbol`. The rename probe's auto-adopt and the steward's Adopt and Set do write it, but they act on the rename and probe evidence, which the rename guard reads before any Form 25. On the successor rows a Form 15 or 25 marks a predecessor link wrong direction, so no Link is offered; a steward's Link or Adopt CIK changes which CIKs the filing legs read, but the form only shapes that recommendation (invariant 10). The 8-K events paired with a Form 15 are read here as evidence words only; an item 1.03 8-K reaches a call on its own, through the 8-K tape. A Form 15 on a never-priced name is a recommendation to remove it in the basket editor; only the user's own removal changes the card. Everything else is display only: the Admin panels, the Cockpit and basket data flags, the Track Record (which counts an ended company's episodes instead of leaving them out), the Gardener's lifecycle alerts, the Stale Companies proposal and the successor rows.

Neighboring steps live in other charts: the submissions fetch, its cache and `fact_filing_index` in [submissions-json.md](./submissions-json.md); SEC's ticker map, the rename pin and the auto-adopt hand-off in [sec-ticker-files.md](./sec-ticker-files.md); the 8-K tape, where an item 1.03 filing is a risk signal of its own, in [form-8k.md](./form-8k.md). The price leg and its vendor have no chart: `docs/DATA_SOURCES.md` owns them.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [form-25-and-15.html](./form-25-and-15.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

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

## Path

- **1. Fact Gathering & Enumeration** (pipeline/ingest_thesis.py::_stop_facts · ingest/edgar/submissions.py)
  - `T1` Nightly Live Pass & Ingest: Evaluates stopped price tapes only on live nightly passes (`allow_live=True`) with `tape_stale_days > 0`.
  - `E1` Submissions JSON & Ticker Map: Reads the company's current CIK submissions JSON, normally a cache hit because the Form 4, 8-K and 13D/G legs fetched it moments earlier under the 5-minute `RECURRING_CACHE_TTL_S` (a held `lock_busy` name ran no leg and may fetch it), plus the cached weekly SEC ticker map on disk (never fetched here).
  - `E2` Enumerate Forms 25 & 15 + Tickers: Walks `filings.recent` (~1,000 newest filings) with pure deterministic readers.
  - `E3` Attach Monitor Facts to NameResult: Carries the raw listing, filing, and tape-edge facts on `NameResult` up to `pipeline/daily.py`, where `asof` is a parameter and time is never ambient.
- **2. Recency Gate & Rename Guard** (pipeline/tape_health.py::stale_tapes / classify_stop)
  - `D_STALE` Price Tape Stale?: Deduplicates `NameResult` rows by `security_id` (first-seen order) and tests whether the price tape has gone silent.
  - `LIVE_SKIP` Live Tape — Not Classified: A security whose bars are still arriving is never classified closed or renamed, even if it carries a recent Form 25-NSE for warrants or notes.
  - `D_RENAME` Listed Under Another Symbol?: Runs BEFORE delisting proximity so a ticker rename or exchange-to-OTC move with a Form 25 at the edge is never mislabeled closed.
  - `OUT_RENAMED` Classify: RENAMED: Marks the stopped tape as a rename-starved feed gap (never closed, even if a Form 25 sits on the exact last bar) and carries the listed symbols for the nightly splice probe.
  - `D_EDGE` Has Stored Last Bar?: Checks whether the security has at least one stored price bar (`edge`).
  - `OUT_UNPRICE` Classify: UNPRICEABLE (+ Form 15): A price row with zero stored bars that is neither closed nor renamed.
- **3. Proximity Window & Form 25 Class Check** (pipeline/tape_health.py · ingest/edgar/form25.py)
  - `WIN` Filter & Sort Window Candidates: Filters `delisting_filings` (`25-NSE`, `25`, `15-12B`, `15-12G`) to filings near the tape's last bar and visible by `asof` (invariant #1), then sorts nearest-first so document reads stop at the first qualifying form.
  - `D_CAND` Next Candidate in Window?: Walks the sorted window candidates one by one.
  - `OUT_GAP` Classify: PLAIN STALE GAP: Default loud classification when no qualifying delisting or deregistration filing explains the stopped tape.
  - `D_F25` Is Candidate Form 25 / 25-NSE?: Applies the security-class document check ONLY to removal-from-listing forms (`25`, `25-NSE`).
  - `F15_COUNT` Form 15 Counts Directly: A Form `15-12B` or `15-12G` inside the proximity window closes the tape without fetching a document, setting `closed_at = f.filed`.
  - `F25_FETCH` Fetch & Parse Form 25 Document: Fetches the Form 25 / 25-NSE document once through the polite `EdgarClient` into the never-expiring `forms/` cache (`_IMMUTABLE_PREFIXES`), extracts the class description, and maps its leading phrase to `EQUITY`, `OTHER`, or `None`.
  - `D_CLASS` Form 25 Class Reading?: Applies the asymmetric fail-safe policy: only a positive `OTHER` reading skips the Form 25; both `EQUITY` and `None` (unknown) count as this security's delisting.
  - `F25_OTHER` Skip Non-Common Form 25: Rejects a Form 25 whose every listed class is `OTHER` (for example, expiring SPAC warrants or redeemed preferred depositary shares) so it cannot silence a common-stock feed gap.
  - `F25_UNK` Unknown Class -> Warn & Count: When a Form 25 has no CIK, is a `.paper` filing, fails to fetch, has no class line, or names an unrecognized class, `delisted_class_is_other` prints one warning line with `why` and still counts it.
  - `OUT_CLOSED` Classify: CLOSED (Stopped Trading): Marks the stopped price tape as legitimately closed on the qualifying filing's `filed` date.
- **4. Nightly Effects & Run Artifact** (pipeline/price_feed.py · pipeline/daily.py · pipeline/cron_run_log.py)
  - `QUIET_404` Quiet Inventory & Excuse Price 404: Handles `closed` and `acknowledged` unpriceable rows: keeps them off the newly-stale page and removes expected vendor HTTP 404s from `NameResult` errors so `ingest_fresh` stays meaningful.
  - `LOUD_DIFF` Loud Repair Path & Newly-Stale Diff: Computes the cross-run newly-stale diff for all non-quiet rows (`renamed`, unacknowledged `unpriceable`, plain `stale` gap) BEFORE tonight's artifact is written.
  - `ENRICH_PROBES` Massive.com, Rename Probe & Auto-Adopt: Runs serially after `tape_stale_new` diffing and before `write_cron_run_log` to attach third-party symbol reference evidence and splice-verified rename recommendations.
  - `ARTIFACT` Write Cron Run Log Artifact: Serializes every thesis's `tape_stale` inventory (including quiet closed/acknowledged rows, `deregistered`, and `massive_ref`), `expected_price_misses`, `tape_stale_new`, `rename_probe`, and the pass's exact thresholds.
  - `HEALTH_PAGE` Emit HealthEvent Page: Notifies the env ops channel once when new non-quiet price tapes go stale.
- **5. Admin Triage & Secondary Consumers** (app/routers/admin_price_feed.py · data_flags.py · gardener/ · platform_values/)
  - `ADM_PANEL` Admin Status & Price Feed Repairs: Overlays the newest carried live run artifact with live Postgres repair tables (`price_symbol_change`, `price_feed_ack`, `security_master`) to present stopped tapes across Feed Freshness (`_tape_out`) and Price Feed Repairs (`price_repairs_out`).
  - `ADM_ACT` Ratifications & Known Limitations: Every steward repair under `/admin/price-feed/*` (`require_super_admin`) writes an append-only audit row in one transaction with an exact Undo/Revoke inverse (WB#1).
  - `FLAGS_TR` Cockpit Data Flags & Track Record: Consumes the nightly carried `StopReading` (`closed_at`, `renamed`, `acknowledged`, `edge`) for display and evaluation without re-deriving EDGAR evidence on request.
  - `OTHER_CONS` Gardener Lifecycle · Stale Companies · Successor-CIK Relevance · SPAC Radar: Four additional backend modules reuse `form25.py`, `submissions.py`, or `fact_filing_index` for Form 25 and Form 15 detection outside the nightly tape-health monitor.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Price tape recency | `edge is None` OR `(asof - edge).days >= tape_stale_days` | Stale -> enter `classify_stop`; fresh -> skip with 0 Form 25 fetches | `D_STALE` |
| Rename guard (EDGAR + SEC map) | `edgar_tickers` or `sec_map_tickers` is non-empty and disjoint from `ours` (`{price_symbol}` if `system:rename-pin`, else `{ticker, price_symbol}`) | `renamed=True` (loud repair, never closed, even with a Form 25 at `edge`) | `D_RENAME` |
| Last bar required for close | `edge is None` (never priced) and not renamed | `is_unpriceable=True` (can never close by proximity); attaches Form 15 `deregistered` evidence when `edgar_tickers == ()` | `D_EDGE` |
| Proximity window & no-lookahead | Filing in `DELISTING_FORMS` with `filed <= asof` and `edge - before_days <= filed <= edge + after_days` | Sorted nearest to `edge` (tie -> later filing); out-of-window filings ignored | `WIN` |
| Form 25 vs Form 15 scope | `f.form in {'25', '25-NSE'}` vs `15-12B` / `15-12G` | `15-12B` / `15-12G` count directly (0 fetches); `25` / `25-NSE` invoke `removes_other_class` | `D_F25` |
| Form 25 class policy | `class_kind` returns `EQUITY`, `OTHER`, or `None` (unknown) | `OTHER` -> skip filing and try next window candidate; `EQUITY` -> close; `None` -> warn once and close (fail-safe) | `D_CLASS` |
| Quiet vs loud & 404 excusal | `StaleTape.closed` OR `StaleTape.acknowledged` (unpriceable only) | `quiet=True` (off newly-stale page) and vendor HTTP 404 moved to `ExpectedPriceMiss`; price fetch still runs nightly | `QUIET_404` |
| Auto-adopt strict guard | `renamed` row with `price_symbol_basis == 'system:rename-pin'` passes strict splice | Adopts SEC's new ticker (`system:auto-adopt`, undoable); every other rename waits for steward Adopt (invariant #10) | `ENRICH_PROBES` |
| Cross-class unpriced adopt | Candidate `listing_class` differs from member's (ADR vs foreign ordinary) | Requires `confirm_class=True` when `confirm`; always 409 when `refuse` | `ADM_ACT` |
| Known feed limitation guard | Live vendor pull returns `1..5` bars and non-blank reason | Appends `price_feed_ack` (`action='limited_history'`); NEVER quiets stale rows or excuses 404s | `ADM_ACT` |

## Scenarios

1. Common Form 25-NSE -> Closed: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [No (ours / empty)] -> D_EDGE [Yes (has last bar)] -> WIN -> D_CAND [Next nearest] -> D_F25 [Yes (25 / 25-NSE)] -> F25_FETCH -> D_CLASS [EQUITY] -> OUT_CLOSED -> QUIET_404 [quiet inventory + 404s] -> ARTIFACT [carried_inventory] -> ADM_PANEL -> FLAGS_TR`
2. Warrant Form 25-NSE -> Ignored: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [No (ours / empty)] -> D_EDGE [Yes (has last bar)] -> WIN -> D_CAND [Next nearest] -> D_F25 [Yes (25 / 25-NSE)] -> F25_FETCH -> D_CLASS [OTHER (warrant etc.)] -> F25_OTHER [try next] -> OUT_GAP -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT [if newly stale] -> HEALTH_PAGE -> ADM_PANEL`
3. Form 15-12G Near Last Bar: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [No (ours / empty)] -> D_EDGE [Yes (has last bar)] -> WIN -> D_CAND [Next nearest] -> D_F25 [No (15-12B / 15-12G)] -> F15_COUNT -> OUT_CLOSED -> QUIET_404 [quiet inventory + 404s] -> ARTIFACT [carried_inventory] -> ADM_PANEL`
4. Old Form 25 Outside Window: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [No (ours / empty)] -> D_EDGE [Yes (has last bar)] -> WIN -> D_CAND [None left] -> OUT_GAP -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT [if newly stale] -> HEALTH_PAGE -> ADM_PANEL`
5. Unreadable Form 25 -> Unknown: `D_EDGE [Yes (has last bar)] -> WIN -> D_CAND [Next nearest] -> D_F25 [Yes (25 / 25-NSE)] -> F25_FETCH -> D_CLASS [Unknown (None)] -> F25_UNK [count (fail-safe)] -> OUT_CLOSED -> QUIET_404 [quiet inventory + 404s] -> ARTIFACT`
6. Rename Overrides Form 25: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [Yes (other ticker)] -> OUT_RENAMED -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT [if newly stale] -> HEALTH_PAGE -> ADM_PANEL -> ADM_ACT`
7. Never-Priced + Form 15 Evidence: `T1 -> E1 -> E2 -> E3 -> D_STALE [Yes (stale)] -> D_RENAME [No (ours / empty)] -> D_EDGE [No (edge=None)] -> OUT_UNPRICE [if unacknowledged] -> LOUD_DIFF -> ENRICH_PROBES -> ARTIFACT [if newly stale] -> HEALTH_PAGE -> ADM_PANEL -> ADM_ACT`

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

## Acceptance questions

1. A company's price bars stop, and a Form 25-NSE for its common stock was filed two days before its last bar. How does the nightly pass classify the tape, which date does it record as the close, and where is that kept?
2. The only Form 25 near a stopped tape's last bar removes the company's warrants from listing. Does it close the common stock's tape?
3. A stopped tape has a Form 25 at its last bar, but SEC lists the company under a different ticker. Is it classified closed or renamed?
4. Can a Form 25 or Form 15 filed after the as-of date, or months before the last bar, close a tape?
5. Once a tape is classified closed, does that change any call, and does the nightly price fetch for that name stop?
6. A name that was never priced has a Form 15 on file. What does the pass do with it, and who can clear it?

## Related

- Interactive flowchart: [form-25-and-15.html](./form-25-and-15.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Reaches no call. Reaches the price feed only by excusing a closed name's vendor 404. Display only: Admin, Cockpit and basket data flags, Track Record counting, Gardener lifecycle alerts, Stale Companies proposals, successor rows.
- Neighboring charts: [submissions-json.md](./submissions-json.md) (the cached submissions and `fact_filing_index`), [sec-ticker-files.md](./sec-ticker-files.md) (SEC's ticker map, the rename pin, auto-adopt), [form-8k.md](./form-8k.md) (the 8-K tape, whose item 1.03 is a risk signal of its own)
- Owning repo docs: `docs/FEED_MONITORS.md`, `docs/ADMIN.md`, `docs/DATA_SOURCES.md`, `docs/FILINGS.md`, `docs/STALE_COMPANIES.md`, `docs/BUILD_STUDIO.md` (the Gardener), `docs/SUCCESSION.md`, `docs/dashboards/track-record.md`, `docs/INVARIANTS.md`
