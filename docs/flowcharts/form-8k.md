# Form 8-K family processing flowchart

> **Code changed since last check** (verified 2026-12-30). Changed since then: `backend/calls/assembler.py`, `backend/domain/enums.py`, `backend/signals/common.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

End-to-end processing of the SEC Form 8-K family (`8-K`, `8-K/A`, `8-K12B`, `8-K12B/A`, `8-K12G3`, `8-K12G3/A`, `8-K15D5`, `8-K15D5/A`) across all four platform pipelines: the zero-fetch item-code tape (`fact_corporate_event`) feeding `corporate_risk` and `corporate_catalyst`, nightly succession and predecessor-link scans (`security_predecessor`), full-submission stock-split extraction and call-off guards (`security_split`), and convertible-note term parsing (`fact_dilution` and `dilution_clock`). The machine runs the item-tape leg, stop-facts reads, succession scan, and split detection on the nightly pass and onboarding jobs; stewards ratify predecessor links and split reviews on Admin; the operator runs repair and backfill CLIs; users see results on calls, filings dashboards, Ticker Lookup, and the Scoreboard drawer. Read this companion alongside the interactive visual flowchart in [form-8k.html](./form-8k.html) and the owning docs (`docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DATA_SOURCES.md`, `docs/CALL_LOGIC.md`).

Where it reaches a call and where it is display only: the Overview's first bullets. An ordinary 8-K reaches a call through `corporate_risk` (a severe item withholds its member on timing, a moderate one trims confidence) and, if switched on, `corporate_catalyst` (a Key-1 conviction that arms only with a Key-2 confirmation). A split 8-K reaches a call only through the confirmed split's effect on the bars, and a succession report only through the predecessor link the steward confirms. Neighboring steps: the shared submissions read and filing index in [submissions-json.md](./submissions-json.md), the other lineage legs in [form-4-and-4a.md](./form-4-and-4a.md) and [schedule-13d-13g.md](./schedule-13d-13g.md), the Form 15 and Form 25 evidence in [form-25-and-15.md](./form-25-and-15.md), the split list's other sources in [periodic-filings.md](./periodic-filings.md), the SPAC radar in [daily-index.md](./daily-index.md), SEC's ticker map in [sec-ticker-files.md](./sec-ticker-files.md), and the call rules in `docs/CALL_LOGIC.md`.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [form-8k.html](./form-8k.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

Current reports (`8-K`, `8-K/A`) and successor-issuer reports (`8-K12B`, `8-K12G3`, `8-K15D5` and amendments) serve four distinct pipelines in Alpha Deck: the zero-fetch item-code tape (`fact_corporate_event`) powering corporate risk and catalyst signals, nightly succession and predecessor-link recommendations (`security_predecessor`), full-submission stock-split extraction and call-off guards (`security_split`), and convertible-note term parsing (`fact_dilution` -> `dilution_clock`).

- Tables: `fact_corporate_event`, `security_predecessor`, `security_split` (+ `split_vendor_pull`), and `fact_dilution` (all `DATA_TENANT_ID`, append-only `no_update`).
- Call inputs: the item tape through `corporate_risk` (`CORPORATE_RISK`, `Role.RISK_SIGNAL`, default ON) and `corporate_catalyst` (`CATALYST`, `Role.ENTRY_TRIGGER`, 5.02 only, parked OFF); a split the 8-K confirms, through the price leg's rescaled bars and the split-night hold; a standing predecessor link, through the lineage every filing leg walks; `fact_dilution` through `dilution_clock` (`DILUTION_RISK`), which only the demo seed writes today.
- Display only: the Filings reader's dashboards and Ticker Lookup, Scoreboard episode drawers, rename and deregistration evidence on Admin, the Thesis Gardener's lifecycle alerts, the SPAC radar, Admin Splits and Admin Successor CIK. The replay mirror exports the tape for backtests.
- Forms Stored (8 strings): `8-K`, `8-K/A`, `8-K12B`, `8-K12B/A`, `8-K12G3`, `8-K12G3/A`, `8-K15D5`, `8-K15D5/A`
- Item Tape & Public Clock: `fact_corporate_event` · `valid_from = public_date(accepted, filed)` · 0 extra fetches
- Event Detectors: `corporate_risk` (3.01, 3.02, 4.01, 4.02, 1.03) · `corporate_catalyst` (5.02, parked)
- Full-Text Readers: Splits (`3.03`, `5.03`, `7.01`, `8.01`) + Call-offs · Convertible notes (`converts.py`)
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #8 Single dilution overhang, #9 Recall is sacred, #10 Model recommends, person decides, #11 Exact membership, #12 DATA tenant, WB#1 Reversibility, WB#2 Keep it visible

## Path

- **1. Ingest & 8-K Tape** (pipeline/ingest_thesis.py::_form8k_leg · fact_corporate_event)
  - `T1` Ingest Entry Points: Invokes `_form8k_leg` per resolved basket member inside the shared `DATA_TENANT_ID`, immediately after `_form4_leg` and before `_schedule13_leg`, the filing-index leg and split detection.
  - `E1` Resolve CIK Lineage: Enumerates every CIK in the security's lineage (current CIK first) so reorganizations and redomiciles do not sever historical 8-Ks.
  - `E2` Submissions JSON: Reads the company's EDGAR submissions index already cached moments earlier by `_form4_leg` (and prefetched by `pipeline/fetch_ahead.py` across the CIK lineage).
  - `E3` Match 8 Forms & Parse Items: Filters `filings.recent` to `domain.edgar_forms.CORPORATE_EVENT_FORMS` and splits each row's comma-joined `items` string via `parse_item_codes`.
  - `P0` Load Latest per Accession: Queries `DISTINCT ON (accession) ... ORDER BY accession, recorded_at DESC, id DESC` on `fact_corporate_event` for `(tenant_id, security_id)` to build the append-if-changed compare surface.
  - `D_CHG` Matches Stored Surface?: Compares `(form, items, filed)` against the latest stored row for this accession. `accepted` is deliberately excluded so ingest never re-dates old rows on its own.
  - `SKIP_IDEM` Skip Duplicate Append: The tape already records this exact `(form, items, filed)` surface; nothing is written.
  - `CLK` Resolve Acceptance & valid_from: Dates the filing by when EDGAR made it public so evening 8-Ks submitted after 17:30 ET count that night instead of waiting for the next business day's `filingDate`.
  - `DB` Append to fact_corporate_event: Appends an immutable versioned row to `fact_corporate_event` with `source_ref` pointing to the EDGAR filing-index URL, then commits the leg's own transaction.
  - `REPAIR` Repair & Backfill CLIs: Operator maintenance CLIs.
- **2. Event Detectors & Calls** (signals/corporate_events.py · corporate_risk.py · corporate_catalyst.py · calls/assembler.py)
  - `D_SW` Detector Master Switch ON?: Each detector checks its own master switch FIRST in `detect()` before performing any point-in-time table read (`score()` stays ungated for pure tests).
  - `NOOP_SW` No Fire (0 PIT Reads): When a detector's switch is OFF, `detect()` returns `None` without touching `pit.corporate_event_facts`.
  - `D_SUCC` PIT Read: Succession Form?: Reads `pit.corporate_event_facts(security_id)` with unbounded horizon (`fact_corporate_event: None`), then filters out succession reports by FORM in `event_facts()`.
  - `SKIP_SUCC` Skip Succession Report: A successor issuer's reorganization report carries ordinary item codes (such as `3.01` listing transfer, `3.02` share exchange, `5.02` carried-over officers) that describe the reorganization rather than a risk or catalyst.
  - `D_ITEM` Live Policy-Mapped Item?: Matches each ordinary 8-K's `items` against `CallConfig.corporate_event_items` for the detector's role (`RISK_SIGNAL` or `ENTRY_TRIGGER`) and tests `entry_signal_is_live(valid_from, policy.liveness_days, asof)`.
  - `NOOP_EV` No Fire (Stored Only): Returns `None` from `score()`.
  - `SIG_RISK` Emit CORPORATE_RISK: Emits ONE `SignalEvent(role=RISK_SIGNAL, kind=CORPORATE_RISK, grade=None)` per security, headlined by the max-severity live item with every other live risk item enumerated in label and provenance.
  - `SIG_CAT` Emit CATALYST (FLIP): When `corporate_catalyst_enabled` is ON, emits ONE `SignalEvent(role=ENTRY_TRIGGER, kind=CATALYST)` from the strongest live trigger item (currently Item `5.02` officer/director departure or appointment, `CatalystType.PERSONNEL`, `Grade.FLIP`).
  - `ASM` Call Assembler: Composes `CORPORATE_RISK` and `CATALYST` purely by role, score, and kind membership with zero 8-K special-casing.
  - `CALL_OUT` CallCard, Editions, Scoreboard & Replay: Surfaces live and historical CallCards across the Board, Cockpit, nightly Editions, Scoreboard, and backtest Replay.
- **3. Succession & Predecessors** (ingest/edgar/succession.py · pipeline/successor_cik.py · _stop_facts)
  - `SUCC_RD` Read Succession & Stop-Facts: After the price leg in `_ingest_one` (and for a lock-busy name in `_held_result`), `_stop_facts` walks the current CIK's cached submissions JSON, never a predecessor's, to extract succession reports, succession context, item-5.03 name-change 8-Ks, and Form 15 deregistration 8-Ks.
  - `D_REL` Unlinked Successor & Relevance?: Nightly `run_successor_scan` (live passes only, read-only DB connection, fail-open) checks members with succession filings whose CIK lineage has no predecessor link, finds qualifying sibling master rows, and classifies relevance on pass `asof`.
  - `SUCC_QUIET` Quiet Fold on Admin: Non-owed predecessor rows move to the Admin panel's quiet fold with their exact reason, remain linkable by the steward, and never page.
  - `AUX_MON` Rename & Deregistration Evidence: Display-only evidence read from the same cached submissions walk:
  - `SUCC_ADM` Admin Successor CIK Panel: Owed new rows page once via `notify` (`carried_successors` diff key).
  - `DB_PRED` Append security_predecessor: Appends a `link` row to `security_predecessor` (migration 0225, `DATA_TENANT_ID`, `no_update`).
- **4. Split Filings & Call-Offs** (ingest/edgar/split_filing.py · split_calloff.py · pipeline/detect_splits.py · domain/splits.py)
  - `SP_CLI` Split Run Entry Points: Runs per company in `_ingest_one` after the 8-K, 13D/G and filing-index legs and BEFORE the price leg so confirmed splits rescale tonight's bars on night one.
  - `SP_SEL` Select Split-Item 8-Ks (6-K/Reg A): `SecReader.refs` merges two lists by accession: stored `fact_corporate_event` rows whose `items` meet `SPLIT_8K_ITEMS` (`3.03`, `5.03`, `7.01`, `8.01`), then the current CIK's `filings.recent` rows in `SEC_FORMS`: `8-K`/`8-K/A` with a split item or unresolved `items`, `6-K`/`6-K/A` and Reg A (`1-A`, `1-A/A`, `1-A POS`, `1-U`).
  - `SP_EXT` Fetch Full .txt & Deterministic Extract: Fetches `{accession}.txt` once ever into the immutable `forms/` cache (under shared SEC budget), caches readings in a SHA-1 module-versioned extraction memo, and extracts ratio, first session (`trading` or `legal`), call-offs, and verbatim passage.
  - `MASSIVE` Massive.com Splits & Tape: Supplies the second independent source required for auto-confirmation:
  - `SP_CO` Call-Off Wording or Abstain?: Runs `ingest/edgar/split_calloff.py::read_sentence` FIRST on every sentence (kinds `decision` and `failed_vote`, guarded against modals, conditions, covenants, completed splits, and status lines) and abstains whenever zero or >1 operative ratios remain.
  - `SP_UNP` Abstain (CALLED_OFF / Unplaced): Never silently dropped (invariant #9): unplaced split filings and call-offs are written to the run artifact (`unplaced`, `calloffs`) and served to Admin Splits (`pipeline/split_unplaced.py`).
  - `SP_DEC` Two-Source Exact Agreement?: Auto-confirms when two independent sources agree on the exact ratio (as fractions) and first session (exact for `trading` dates; within `SESSION_TOLERANCE` for `legal` dates), and no call-off demotes it.
  - `SP_CONF` Confirmed / Announced: Appends `status='confirmed'` (`effective_date <= asof`) or `'announced'` (future session) with `confirmed_via` (`auto:sec+polygon`, `auto:sec+tape`, `auto:polygon+tape`, or `auto:yahoo+price` from the nightly's price leg) to `security_split` (`no_update` + `no_delete`).
  - `SP_REV` Needs Review / Demoted -> Admin: Single-source candidates, source disagreements, and demoted splits append `status='needs_review'` on `security_split` for steward review on Admin Splits (never overwritten once the steward decides or once demoted).
- **5. Converts & Display** (ingest/edgar/converts.py · signals/dilution_clock.py · dashboards/filings.py · overlays.py)
  - `CONV_SCAN` Convertible-Note 8-K Parser: Deterministically parses boilerplate convertible senior notes issuance 8-Ks (and pricing press releases) into `ConvertTerms` via plain regex (`clean_filing_text` + `parse_convert_terms`).
  - `DB_DIL` Append to fact_dilution: Appends parsed `ConvertTerms` JSON (`instrument_kind='convertible_notes'`) plus `shares_outstanding` basis to `fact_dilution` (migration 0004, `no_update`) and stamps `mark_changed`.
  - `DIL_SIG` dilution_clock & Workbench Meter: Computes gross convertible overhang % ONCE (`overhang_read`, invariant #8) over non-matured `fact_dilution` rows (`maturity_date >= asof`), feeding both the Workbench dilution meter and `SignalEvent(Role.RISK_SIGNAL, Kind.DILUTION_RISK)` into the Call Assembler.
  - `DIRECT` Filings Dashboards · Episode Drawers · Replay Mirror · SPAC Radar: Display and export readers read `fact_corporate_event` and `fact_dilution` through the as-of view with no item cut and no form cut, so every 8-K, succession report, unmapped item, and `NULL`-item row remains visible.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Onboarding defer (no window) | Cold name past nightly onboarding cap | Company deferred before `_form8k_leg` runs; otherwise `_form8k_leg` walks full `filings.recent` at 0 extra fetches | `T1` |
| Append-if-changed surface | `(form, items, filed)` matches latest stored version | Append 0 rows; else resolve public acceptance and append new version (`reversioned++` when `items` resolves) | `D_CHG` |
| Detector master switches | `corporate_risk_enabled` or `corporate_catalyst_enabled` is false | Detector returns `None` immediately with 0 PIT reads; tape and UI untouched | `D_SW` |
| Succession-form exclusion | `form` in `SUCCESSION_8K_FORMS` (`is_succession_8k`) | Dropped by `event_facts()` before item matching; stays stored and visible (`#9`) | `D_SUCC` |
| Policy map & liveness | Item in `corporate_event_items` for role AND `entry_signal_is_live` | Emits 1 `CORPORATE_RISK` (max-severity headline; severe `>= risk_block_severity` withholds that member's arm on timing) or 1 `CATALYST` (5.02 FLIP); unmapped (`1.01`) & `NULL` items stay quiet | `D_ITEM` |
| Predecessor-link relevance | Unlinked successor: age, prior `PERIODIC_FORMS`, `EXIT_FORMS` / `CARRY_ON_FORMS`, or steward ack | `wrong_direction` stays loud (`recommended=None`); `stale_report`, `own_history`, or acked rows move to Admin quiet fold; owed new rows page once | `D_REL` |
| Split extraction screen | `screen_of`: 8-K items `3.03`/`5.03` or `NULL`, or a 6-K; `7.01`/`8.01` catch-all 8-K; any other form | Restatement screen (`extract_split_screened`); catch-all -> `extract_split(filed=...)`; any other form (Reg A, a stored succession report) -> no screen; all know `known_for` confirmed splits | `SP_SEL` |
| Call-off & abstain screen | `split_calloff.read_sentence` matches, or 0 / >1 operative ratios | Abstains (`CALLED_OFF` / unplaced on artifact); blocks tape confirm for stated ratio; warns/demotes listed splits under call-off rule | `SP_CO` |
| Two-source split match & demote | Exact ratio + session match across 2 independent sources, not called off or withdrawn | `confirmed` (`<= asof`) or `announced` (future); single source, disagreement, or demote -> `needs_review` on Admin Splits (the tape may still confirm a past SEC-only reverse split that states its trading session, `auto:sec+tape`; while `price_session_source` is `massive` the nightly's price leg may confirm one Yahoo's history and Massive.com's price both show, `auto:yahoo+price`, the price-data chart); small vendor-only forward splits auto-set-aside | `SP_DEC` |

## Scenarios

1. Corporate Risk Item Fires: `T1 -> E1 -> E2 -> E3 -> P0 -> D_CHG [No (new / items resolved)] -> CLK -> DB -> D_SW [Enabled (PIT read)] -> D_SUCC [No (8-K / 8-K/A)] -> D_ITEM [Risk item (ON)] -> SIG_RISK -> ASM -> CALL_OUT`
2. Corporate Catalyst 5.02 (If ON): `DB -> D_SW [Enabled (PIT read)] -> D_SUCC [No (8-K / 8-K/A)] -> D_ITEM [5.02 trigger (parked)] -> SIG_CAT -> ASM -> CALL_OUT`
3. Items NULL -> Re-Versioned: `T1 -> E1 -> E2 -> E3 -> P0 -> D_CHG [No (new / items resolved)] -> CLK -> DB [direct tape read] -> D_SW [Enabled (PIT read)] -> D_SUCC [No (8-K / 8-K/A)] -> D_ITEM [None / unmapped] -> NOOP_EV -> DIRECT`
4. Succession 8-K12B -> Predecessor Scan: `T1 -> E1 -> E2 [cached submissions] -> E3 -> P0 -> D_CHG [No (new / items resolved)] -> CLK -> DB [direct tape read] -> D_SW [Enabled (PIT read)] -> D_SUCC [Yes (8-K12B/12G3/15D5)] -> SKIP_SUCC -> SUCC_RD -> D_REL [Owed (loud)] -> SUCC_ADM [Steward links] -> DB_PRED -> DIRECT`
5. Charter 8-K Split Confirmed: `T1 -> E1 -> E2 [submissions (6-K/8-K)] -> E3 -> P0 -> D_CHG [No (new / items resolved)] -> CLK -> DB [8-K split items] -> SP_CLI -> SP_SEL -> SP_EXT -> SP_CO [No (ratio+date)] -> MASSIVE [Massive.com + tape] -> SP_DEC [Yes (2 sources)] -> SP_CONF`
6. Split Call-Off Abstains & Demotes: `DB [8-K split items] -> SP_CLI -> SP_SEL -> SP_EXT -> SP_CO [Yes (abstain)] -> SP_UNP [demote / warn] -> SP_REV`
7. Convertible-Note 8-K -> Dilution: `CONV_SCAN -> DB_DIL [dilution & export] -> DIL_SIG -> DIRECT`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| 8-K family form constants | `backend/domain/edgar_forms.py` | `ORDINARY_8K_FORMS, SUCCESSION_8K_FORMS, CORPORATE_EVENT_FORMS, is_succession_8k` | `E3` |
| Submissions enumeration & item/dereg/rename parsers | `backend/ingest/edgar/submissions.py` | `form8k_filings, parse_item_codes, name_change_filings, deregistration` | `E3` |
| 8-K append-if-changed ingest & public acceptance helper | `backend/ingest/edgar/form8k.py, acceptance.py` | `ingest_form8k, existing_8k_events, filing_acceptance, filing_index_url, public_date` | `CLK` |
| Nightly leg, CIK lineage, stop-facts & split hook | `backend/pipeline/ingest_thesis.py, onboarding.py` | `_form8k_leg, _filers, _stop_facts, _ingest_one, HISTORY_LEGS` | `T1` |
| Item tape schema & acceptance column | `backend/db/migrations/` | `0038_fact_corporate_event.sql, 0072_filing_acceptance_dates.sql` | `DB` |
| Corporate risk & catalyst detectors + policy map | `backend/signals/corporate_events.py, corporate_risk.py, corporate_catalyst.py` | `event_facts, live_policy_items, detect, score, horizons; CallConfig.corporate_event_items` | `D_ITEM` |
| Succession reader, predecessor scan & Admin routes | `backend/ingest/edgar/succession.py, pipeline/successor_cik.py, app/routers/admin_price_feed.py` | `succession_filings, succession_context, run_successor_scan, security_predecessor (0225)` | `D_REL` |
| Split extractor, SGML submission splitter, call-off reader & matcher | `backend/ingest/edgar/split_filing.py, submission.py, split_calloff.py, domain/splits.py, domain/split_calloffs.py` | `extract_split_screened, submission_documents, FilingDocument, read_sentence, decide, with_tape, refuse_called_off` | `SP_EXT` |
| Nightly split detector, backfill & Admin Splits | `backend/pipeline/detect_splits.py, backfill_splits.py, split_history.py, app/routers/admin_splits.py` | `detect_security, plan_against, SPLIT_8K_ITEMS, security_split (0052/0061/0236)` | `SP_DEC` |
| Convertible-note parser & dilution detector | `backend/ingest/edgar/converts.py, signals/dilution_clock.py` | `parse_convert_terms, discover_convert_issuance, ingest_convert_terms, overhang_pct, score` | `CONV_SCAN` |
| Display readers, replay Key-1, mirror export & SPAC radar | `backend/dashboards/filings.py, scoreboard/overlays.py, replay/key1.py, replay/export.py, radar/spac.py` | `rows_from_corporate_events, episode_corporate_events, trigger_source, FACT_TABLES` | `DIRECT` |
| Operator repair & predecessor backfill CLIs | `backend/pipeline/` | `repair_filing_dates, backfill_predecessor_filings, backfill_splits, detect_splits` | `REPAIR` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| Nightly `_form8k_leg`, `_stop_facts`, `run_successor_scan`, `detect_splits`; onboarding `HISTORY_LEGS`, `split_history`; fast-lane `start_ingest_job` | Machine (cron sidecar, background thread) | `pipeline/daily.py`, `pipeline/onboarding.py`, `db/write_lock.py`, `routers/workbench.py` (`require_user`, daily allowance for plain users) |
| Admin Successor CIK (`/admin/price-feed/...`: adopt CIK, link predecessor, undo, acknowledge no link needed) | Steward | `require_super_admin` on router mount in `backend/app/main.py` |
| Admin Splits (`/admin/splits/...`: confirm SEC/Massive.com/cited, reject, revoke, restore, add, dismiss unplaced) | Steward | `require_super_admin` on router mount in `backend/app/main.py`; optimistic version check (`SplitConflict` -> 409) |
| `python -m pipeline.repair_filing_dates` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), cache-only append, stamps `security_change`, writes `data_repair` journal |
| `python -m pipeline.backfill_predecessor_filings` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), runs lineage filing legs, writes `data_repair` journal |
| `python -m pipeline.backfill_splits`, `python -m pipeline.detect_splits`, `python -m pipeline.split_history` | Operator | Dry run by default; `--apply` holds `run_lock` (or onboarding lock for `split_history`), verifies table count, writes `data_repair` journal on backfill and when `split_history` appends rows |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `corporate_risk_enabled`, `corporate_catalyst_enabled`, `corporate_event_items`, `risk_block_severity`, `dilution_overhang_severe_pct`, `dilution_severe_score` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `ALPHADECK_CORPORATE_RISK`, `ALPHADECK_CORPORATE_CATALYST` (replay force-on; CLI `--no-*` forces off) | `backend/replay/run.py` | No |
| `ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS` | `backend/domain/settings.py` | Yes |
| `ALPHADECK_SPLIT_DISTRIBUTION_AUTO_SET_ASIDE`, `ALPHADECK_SPLIT_DISTRIBUTION_MAX_FACTOR`, `ALPHADECK_SPLIT_DISTRIBUTION_LABEL_OVERRIDES_ABSTAIN`, `ALPHADECK_SPLIT_SEC_RESTATE_DAYS`, `ALPHADECK_SPLIT_LEGAL_DATE_NEXT_SESSION` | `backend/domain/settings.py` | Yes |
| `ALPHADECK_SPLIT_CALLOFF_WARN`, `ALPHADECK_SPLIT_CALLOFF_FORMS`, `ALPHADECK_SPLIT_CALLOFF_AFTER_DAYS`, `ALPHADECK_SPLIT_CALLOFF_RATIO`, `ALPHADECK_SPLIT_CALLOFF_DEMOTE` | `backend/domain/settings.py` | Yes |
| `ALPHADECK_ONBOARD_NIGHTLY_MAX_NAMES`, `ALPHADECK_NIGHTLY_WALK_ONCE`, `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_USER_AGENT`, `MASSIVE_API_KEY` | `backend/domain/settings.py` | Yes (except `ALPHADECK_ONBOARD_NIGHTLY_MAX_NAMES`: No) |

## Known limits

- Tape evidence for a split reads first-served bars and skips a bar filled from Massive.com (`price_bar_fill`); when Yahoo's own print for that session is recorded beside a protected bar (`price_bar_vendor_read`) it reads the first priced one. A filled bar that was later rescaled for a split keeps a fill row and is still skipped.
- Only `filings.recent` (~1,000 newest filings) is enumerated by `_form8k_leg`, `_stop_facts`, and split candidate selection; older `filings.files[]` archive pages are not walked.
- `corporate_catalyst` stays parked off by default and covers Item `5.02` only; Item `1.01` is stored on `fact_corporate_event` for recall and display but fires nothing because many `1.01` filings are financing agreements rather than bullish commercial deals.
- `fact_corporate_event` stores item codes only, never located document passages; readers link to the EDGAR filing-index URL for human inspection.
- An `8-K/A` is stored as its own accession row; current existence-based detectors do not double-count it, so any future cadence-counting reader over `fact_corporate_event` must deduplicate amendments and read through `event_facts()`.
- Convertible-note 8-K parsing (`ingest/edgar/converts.py`) is not wired into any nightly, onboarding or repair path; only the demo seed (`pipeline/seed.py`) writes `fact_dilution`, so `dilution_clock` fires only for a seeded name. `discover_convert_issuance` has no caller outside its tests.
- The split reader's tape path admits a stored succession report carrying a split item and reads it with no restatement screen (`screen_of` returns `SCREEN_NONE` for a form outside `8-K`/`8-K/A`/`6-K`).
- The Thesis Gardener's lifecycle read walks every 8-K-family form, succession reports included, so a successor's own report carrying Item `5.01` raises a `merger_close_8k` alert (display only).
- Split call-off detection ignores postponements and adjournments by design, and requires a split mention near the cue in the same sentence.
- A malformed `filed` string in `submissions/CIK<10>.json` raises `ValueError` in `date.fromisoformat` inside `ingest_form8k`, rolling back only `_form8k_leg` into `leg_errors`.

## Acceptance questions

1. An ordinary 8-K is accepted by EDGAR at 18:00 ET on a Tuesday. What date does its tape row carry as `valid_from`, and is the in-document event date ever used?
2. A live 8-K carries Item 4.02. What does it do to that member's call, and which items reach a call by default?
3. An 8-K/A amends an earlier 8-K. How is it stored, and can the pair fire two risks?
4. A successor issuer's 8-K12B carries Item 3.01. Does it fire corporate risk, and how can it reach a call instead?
5. An 8-K announces a 1-for-10 reverse split. What must agree before the split is confirmed automatically, and what happens when only the 8-K reports it?
6. An 8-K with Item 5.02 (an officer departure) is filed. Does it reach a call by default?

## Related

- Interactive flowchart: [form-8k.html](./form-8k.html)
- Neighboring charts: [submissions-json.md](./submissions-json.md) (the shared submissions read and filing index), [form-4-and-4a.md](./form-4-and-4a.md) and [schedule-13d-13g.md](./schedule-13d-13g.md) (the other lineage legs), [form-25-and-15.md](./form-25-and-15.md) (tape health), [periodic-filings.md](./periodic-filings.md) (the split list's other filings), [daily-index.md](./daily-index.md) (the SPAC radar), [sec-ticker-files.md](./sec-ticker-files.md) (the ticker map)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/CALL_LOGIC.md`, `docs/ADMIN.md`, `docs/INVARIANTS.md`
