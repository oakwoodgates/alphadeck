# 10-Q, 10-K, 20-F, 40-F, and 6-K periodic filings processing flowchart

> **Code changed since last check** (verified 2026-12-29). Changed since then: `backend/ingest/edgar/extract.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

End-to-end processing of SEC periodic and annual filings (`10-Q`, `10-K`, `20-F`, `40-F`) and inline-XBRL foreign interim reports (tagged `6-K`) from trigger selection through deterministic share-count and cash/burn extraction, confidence-tier gating, append-only platform storage, steward curation, cache-only nightly share-count auditing, business-corpus indexing, and wide-form split confirmation. The machine runs background extraction and complete-submission cache warming during the nightly pass, runs the read-only share-count audit after the pass, and extracts after onboarding batches; the operator runs backfill, rescan, corpus, and split CLIs; the steward curates flagged readings, audit findings, value flags, and stale companies; plain users read verified and filing-applied platform values in Build Studio, the Cockpit, Ticker Lookup, and dashboards. The platform values (`fact_shares_outstanding`, `fact_cash_burn`) are display-only: no signal detector can read either table (`signals/base.py::SignalPointInTimeData` exposes neither), and a market-cap tier drawn from them is a slicing dimension only (invariant #4). The same filing's XBRL numbers do reach calls by a separate path: `fact_fundamentals`, read by `share_creep` and `revenue_acceleration` ([companyfacts-xbrl.md](./companyfacts-xbrl.md)). Read this companion alongside [periodic-filings.html](./periodic-filings.html) and the owning docs (`docs/FILINGS.md`, `docs/EXTRACTOR.md`, `docs/EXTRACTOR_ANNUAL.md`, `docs/PLATFORM_VALUES.md`, `docs/PLATFORM_EXTRACTION.md`, `docs/SHARE_CLASSES.md`, `docs/VALUE_FLAGS.md`, `docs/STALE_COMPANIES.md`).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [periodic-filings.html](./periodic-filings.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

End-to-end processing of SEC periodic and annual reports (`10-Q`, `10-K`, `20-F`, `40-F`) and inline-XBRL foreign interim reports (tagged `6-K`). Feeds shared platform values (shares outstanding and cash/burn), nightly cache-only share-count auditing, the business-description corpus for Discovery, and the targeted wide-form split fallback. The platform values (`fact_shares_outstanding`, `fact_cash_burn`) are display-only: no signal detector can read either table (`signals/base.py::SignalPointInTimeData` exposes neither), and a market-cap tier drawn from them is a slicing dimension only (invariant #4). The same filing's XBRL numbers do reach calls by a separate path: `fact_fundamentals`, read by `share_creep` and `revenue_acceleration` (`./companyfacts-xbrl.html`).

- Fact tables: `fact_shares_outstanding` and `fact_cash_burn` (`DATA_TENANT_ID`, append-only `no_update`; never call inputs).
- Review tables: `extraction_candidate`, `platform_value_decision`, `steward_pin`, `stale_company_decision`, `platform_extraction_attempt`, `value_flag`.
- Secondary outputs: `security_business_profile` / `security_business_chunk` embeddings (Discovery) and `security_split` / `security_split_history` (`WIDE_FORMS` split confirmation).
- Key Forms Matched: `10-Q`, `10-K`, `20-F`, `40-F` (exact) + `6-K` (`isXBRL=true` only); amendments never drive selection
- Platform Fact Tables: `fact_shares_outstanding` & `fact_cash_burn` (`DATA_TENANT_ID`, `no_update`, display-only)
- Natural Identity Key: `(tenant_id, security_id, source_ref)` · Live pick: `pick_current` (latest `valid_from`, tie -> newest write)
- Public Clock: Shares: `PublicTime('published', 'filing_accepted')` · Cash/Burn: `PublicTime('recorded', 'recorded_at')`
- Invariants: #1 No lookahead, #3 Deterministic triggers, #4 Opinionated on timing, #6 Explainability, #9 Recall is sacred, #10 Person decides, #11 Exact membership, #12 DATA tenant, WB#1 Reversibility

## Path

- **1. Triggers & Filing Selection** (platform_values/extraction.py · cik_lineage · _takes_annual_path)
  - `T1` Extraction Entry Points: Five entry points drive periodic-filing extraction under the global SEC request budget (`sec_request_budget`): four run the platform writer (`extract_one`), and Workbench interactive runs read-only.
  - `G1` Due & Extractable Gate?: Pure gate (`platform_values.extraction.due` + `work_list`) decides which live-card companies need extraction from stored `fact_filing_index` rows and prior `platform_extraction_attempt` rows.
  - `SKIP_DUE` Not Due / Held / Skipped: Company is left out of this run with zero SEC fetches. `held` and `waiting` counts surface on the nightly Admin block; missing CIK logs a `skipped` attempt.
  - `WB_PUR` Plain-User Purity Extract: Plain users never receive unverified extracted share counts or cash/burn.
  - `LIN` CIK Lineage & Submissions: Fetches `submissions/CIK{10}.json` (with the company write lock FREE) across the security's confirmed CIK lineage, recomputes `inputs_key`, and selects which CIK's filings to read.
  - `D_PATH` Domestic Periodic or Annual Path?: Compares the newest `10-Q`, `10-K`, `20-F`, and `40-F` strictly by when each became public (`_public_at`, never by period of report) to route domestic vs foreign-annual extraction.
- **2. Fetch & Share-Count Extraction** (forms/ cache · extract.py · annual_shares.py · interim_6k.py · shares_publication)
  - `F_DOM` Fetch 10-Q / 10-K & companyfacts: Fetches `companyfacts/CIK{10}.json` (filing-gated on recurring passes via `companyfacts_gate.py`) and the newer of the latest `10-Q` and `10-K` (`_newer` by `_public_at`) into the immutable `forms/` cache.
  - `F_ANN` Fetch 20-F / 40-F, EX-99 & Tagged 6-K: Once `D_PATH` has chosen the annual path by public time, picks between the newest `20-F` and the newest `40-F` by period of report, a tie keeping the 20-F (`_latest_annual_filing`; fetched ONCE into `forms/`), reads `companyfacts` tolerating HTTP 404 (`_companyfacts_or_none`), resolves statement exhibits, and checks for a newer tagged `6-K`.
  - `SH_DOM` Domestic Shares: Cover, Inline XBRL & Classes: Reads `dei:EntityCommonStockSharesOutstanding` cross-checked against the raw filing's inline XBRL cover, share-class economics, basic EPS share base, and printed cover date.
  - `SH_ANN` Annual & 6-K Shares (FLAG-Only): Structurally `Tier.FLAG`-only reader (no `AUTO` token in module): parses strict SEC cover instructions, pairs per-sentence dates, cross-checks statements, extracts exact ADS ratios, and checks newer tagged `6-K`s.
  - `SH_GUARD` Share Age Limit & Publication Clock: Applies the universal share-count age limit on every path and resolves when a share count became public using cache-only filing proofs (never early, invariant #1).
- **3. Cash, Burn & Runway Extraction** (extract.py (_cash_burn) · annual_runway.py · statement_sources.py)
  - `CB_DOM` Domestic Cash & Quarterly Burn: Composes single-date balance-sheet cash + marketable securities and derives quarterly operating cash burn from `companyfacts`, falling back to raw inline XBRL when companyfacts lags.
  - `CB_ANN` Annual Cash & Runway (FLAG-Only): Structurally `Tier.FLAG`-only parser over the winning statement text (primary `20-F`/`40-F` or single `EX-99` exhibit): normalizes OCF burn by span days, settles currency/scale, and cross-checks companyfacts.
  - `CB_GUARD` Numbers Settle & Composition Guards?: Enforces Alpha Deck's filing-reader discipline: clean AUTO requires settled, reconciled numbers on the cited period; missing inputs stay `None` (never fake `$0`), and unlocated/generative annuals emit explicit empty reasons.
  - `CB_EMPTY` Empty or Generative State: Fail-closed non-value outcomes recorded honestly with a distinct `runway_empty_reason` or `empty_reason` so nothing is fabricated.
- **4. Confidence Tiers & Platform Storage** (platform_values/machine.py · steward.py · stale.py · DATA tenant)
  - `D_TIER` Plan Tier & Annual Auto Rule: Maps each value type (shares, cash/burn) to `auto`, `flag`, or `nothing` before taking the company write lock.
  - `SKIP_WR` Skip Fact Write (No-Op): Writes zero fact rows when the filing is already recorded (including set-aside undone versions), older than the shown value, dated after today, or repeats an identical/decided candidate.
  - `D_ACT` Split-Basis Settle & Action Gate: Fetches and `plan()` finish BEFORE taking `acquire_company_lock`; under the lock, `_decide_and_write` runs split-basis `settle()`, re-reads current state, per-fact-type pin status, and stored filings in one transaction to decide apply vs queue vs skip.
  - `CAND_Q` Extraction Candidate Queue: Stores `flag` and `nothing` outcomes in `extraction_candidate` outside every fact table.
  - `ATTEMPT` Log Extraction Attempt: Every `extract_one` call appends exactly one row to `platform_extraction_attempt` recording `run_kind`, `inputs_key`, `status`, per-type reasons, bounded one-line `error`, and `live_fetches`.
  - `DB_PV` Append Platform Fact Tables: Appends immutable versioned rows in `DATA_TENANT_ID` (protected by `no_update` triggers and `ratified_by` check constraint) and stamps `mark_changed` in the same transaction.
  - `STEW` Admin Steward Queue & Stale Tab: Super-admin routes (`require_super_admin`) review flagged candidates, user Value Flags, audit findings, vendor share checks, and stale companies under the company write lock.
- **5. Secondary Uses & Downstream Consumers** (Workbench meters · Ticker Lookup · Value Flags · Scoreboard · Corpus · Splits)
  - `UI_WB` Workbench Meters, Ticker Lookup & Value Flags: Serves shared platform values to plain users via `platform_values/user_view.py`: powers market-cap and runway meters, Ticker Lookup, Peer Table, Market Map, and user Value Flags.
  - `REPLAY` Scoreboard Tiers, Dashboards & Replay Mirrors: Exports `fact_shares_outstanding` and `fact_cash_burn` into Replay Parquet mirrors on their public clocks and computes event-time market-cap tiers on Scoreboard outcome reports.
  - `CORPUS` Business Corpus & Discovery Embeddings: Reuses the same immutable `forms/` periodic documents to extract business descriptions and segment footnotes deterministically (zero LLM), chunk, and embed for thematic Discovery.
  - `SPLITS` Wide-Form Split Fallback (WIDE_FORMS): When a Massive.com split has no agreeing `8-K`/`6-K`/Reg A in its primary window, `pipeline/backfill_splits.py` performs a targeted confirmation look across `WIDE_FORMS`.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Due gate & companyfacts hold | New periodic or tagged 6-K public < `hold_h` hours, ETF, or `retry_max` unattended errors | Skip this run (`held`, `waiting`, `up to date`); a steward's failed clicks do not count toward the cap | `G1` |
| Company with no CIK | Company carries no CIK | `due()` does not check the CIK; then `extract_one` skips it before any fetch and still appends a `skipped` attempt row (`no CIK`) | `SKIP_DUE` |
| Backfill unlock gate | Company has never been extracted and no `done` backfill attempt exists | Withhold `never` companies from nightly and onboarding until backfill runs once | `G1` |
| Predecessor CIK fallback | Current CIK has no 10-Q/10-K/20-F/40-F; confirmed predecessor does | Read newest predecessor CIK; force every AUTO candidate to FLAG (`predecessor-filing`) | `LIN` |
| Domestic vs annual path | Newest periodic filing by public time (`_public_at`) is 20-F or 40-F (or none) | Route to annual path (`annual_facts_for_security`), tolerating companyfacts 404 | `D_PATH` |
| Cover date after filing | Cover count `asof > filed` (companyfacts or inline XBRL) | Refuse bad row and flag `cover-after-filing` | `SH_DOM` |
| Inline multi-class EPS agreement | Weighted inline cover (all classes 0 or 1) within `cover_eps_tolerance` of basic EPS base | Promote domestic inline/multi-class count to `AUTO`; else queue `FLAG` | `SH_DOM` |
| Share-count age limit | Count `event_date` older than `shares_max_age_days` | Clear `value=None`, set `Tier.FLAG` + `no-current-sec-count` (keeps passage) | `SH_GUARD` |
| Domestic cash & burn AUTO guards | Reconciled cash on `period_end`, burn span within quarter window ending on `period_end`, no `possible-one-time` | Emit `Tier.AUTO`; any breach or missing input (`None`) emits `Tier.FLAG` | `CB_GUARD` |
| Annual exhibit resolution | Primary 20-F/40-F lacks cash + OCF row signature | Scan up to `exhibit_scan_max` EX-99 docs; >1 match stops chain (`exhibit-ambiguous`) | `CB_ANN` |
| Annual share-count auto rule | `annual-cover` share count has `statements-agree`, only annual flags, ADS `None` or `known` with `ads_ratio >= 1`, `0 <= age <= cap` | Promote to `auto` plan; annual cash/burn never auto-applies | `D_TIER` |
| Split-basis settle hold | Live split sits after count date with no settled basis, or split not yet in force (`settle()` under company lock, on every share-count reading, FLAG included, before the flag/auto branch) | Hold as `FLAG` (`count-basis-open` / `count-basis-unread`); `p.held == 'auto'` skips `already_on_file`/`older` before queuing; a FLAG reading can come out with an open basis, and steward Approve is then refused (`no_basis`) until a Fix names the basis | `D_ACT` |
| Machine action & pin protection | `after_today`, filing `already_on_file` (incl. set-aside), `older_than_on_file`, else `(security_id, fact_type)` is `pinned` | Skip write, else queue a `pinned` candidate once per filing; shares and cash/burn pin independently; otherwise a strictly newer filing the machine settles replaces a steward-verified value unless that company's fact type is pinned (`machine_action` rule 5) | `D_ACT` |
| Candidate dedup | Reading repeats the company's newest candidate for that fact type, or matches a flagged reading a steward already decided (approve, Fix or dismiss) | Not queued again; an undone decision decides nothing, so its reading queues again (WB#1) | `CAND_Q` |
| Mandatory decision note & isolation | Steward clicks Approve or Fix (`correct`) on shares or cash/burn, or closes an audit finding (`kept`/`fixed`) | Approve and Fix require a note >= `DECISION_NOTE_MIN` chars stored only on `platform_value_decision.reason` (steward-only); Fix never copies note onto shared fact row. Closing an audit finding needs a note of the same minimum, stored on `value_flag.outcome_note`; `kept` writes no decision row, `fixed` names the Fix decision | `STEW` |
| Nightly share-count audit & cache warm | Standing share count re-checked cache-only (`live_fetches == 0`) with complete-submission fallback (`audit_submissions` warms missing `.txt`) | Classifies loud values into `must_see` (incl. `vendor-gap`), `needs_reader`, `quiet`; writes `data/share_audit/latest.json`; open findings key per `fact_id` (`0241`) | `STEW` |

## Scenarios

1. Clean 10-Q / 10-K Auto-Apply: `T1 [platform / steward] -> G1 [Yes / forced] -> LIN [filer CIK picked] -> D_PATH [10-Q / 10-K newest] -> F_DOM [shares leg] -> SH_DOM -> SH_GUARD [shares candidate] -> CB_DOM -> CB_GUARD [cash AUTO / FLAG] -> D_TIER [AUTO / annual-agree] -> D_ACT [apply (auto)] -> DB_PV [attempt row] -> ATTEMPT -> UI_WB -> REPLAY`
2. 20-F Shares Auto + Runway Flag: `T1 [platform / steward] -> G1 [Yes / forced] -> LIN [filer CIK picked] -> D_PATH [20-F / 40-F (or none)] -> F_ANN [shares leg] -> SH_ANN -> SH_GUARD [shares candidate] -> CB_ANN -> CB_GUARD [cash AUTO / FLAG] -> D_TIER [AUTO / annual-agree] -> D_ACT [apply (auto)] -> DB_PV -> CAND_Q [steward review] -> STEW`
3. Tagged Foreign 6-K Interim Shares: `T1 [platform / steward] -> G1 [Yes / forced] -> LIN [filer CIK picked] -> D_PATH [20-F / 40-F (or none)] -> F_ANN [shares leg] -> SH_ANN -> SH_GUARD [shares candidate] -> D_TIER [FLAG / nothing (basis settled first)] -> CAND_Q [steward review] -> STEW [approve / Fix (#10)] -> DB_PV [live user_view] -> UI_WB`
4. Predecessor CIK Fallback (FLAG): `T1 [platform / steward] -> G1 [Yes / forced] -> LIN [filer CIK picked] -> D_PATH [10-Q / 10-K newest] -> F_DOM [shares leg] -> SH_DOM -> SH_GUARD [shares candidate] -> D_TIER [FLAG / nothing (basis settled first)] -> CAND_Q [steward review] -> STEW [approve / Fix (#10)] -> DB_PV`
5. Split-Basis Hold / User Flag -> Fix: `SH_GUARD [shares candidate] -> D_TIER [AUTO / annual-agree] -> D_ACT [pinned / held / no-basis] -> CAND_Q [steward review] -> STEW [approve / Fix (#10)] -> DB_PV [live user_view] -> UI_WB [value flag]`
6. Held or Not-Due Short-Circuit: `T1 [platform / steward] -> G1 [No (held / waiting)] -> SKIP_DUE`
7. Secondary: Corpus & Wide Splits: `F_DOM [10-K (corpus CLI)] -> F_ANN [20-F / 40-F (corpus CLI)] -> CORPUS -> SPLITS`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Due gate, work list, rescans & per-company runner | `backend/platform_values/extraction.py` | `due, inputs_key, work_list, rescan_list, annual_rescan_list, extract_one, run_extraction` | `G1` |
| Nightly legs (submission warm, extraction), onboarding & CLI | `backend/pipeline/audit_submissions.py, nightly_extraction.py, onboarding.py, extract_values.py` | `audit_submissions.run, run_nightly_extraction, _extraction_step, run, plan_company` | `T1` |
| Domestic 10-Q/10-K extractor, lineage & purity | `backend/ingest/edgar/extract.py` | `extract_with_annual_fallback, extract_for_security, _shares, _cash_burn, lineage_filer, from_predecessor, extract_purity_for_security` | `SH_DOM` |
| Inline XBRL, class economics, cover dates & statements | `backend/ingest/edgar/inline_xbrl.py, class_economics.py, cover_dates.py, cover_statements.py` | `read_cover, eps_share_base, weigh, date_cover, cross_check, decide` | `SH_DOM` |
| Annual 20-F/40-F shares, ADS ratio & tagged 6-K | `backend/ingest/edgar/annual_shares.py, ads_ratio.py, interim_6k.py, share_age.py` | `extract_annual_shares, with_interim, read_changes, fetch_interim, apply_age_limit` | `SH_ANN` |
| Annual runway & EX-99 statement-source seam | `backend/ingest/edgar/annual_runway.py, statement_sources.py` | `annual_facts_for_security, extract_annual_runway, resolve_statements, has_statement_rows` | `CB_ANN` |
| Cached filing reader & companyfacts filing gate | `backend/ingest/edgar/cached_filing.py, companyfacts_gate.py` | `read, find, window, companyfacts_due` | `F_DOM` |
| Machine writer, split-basis settle & domain rules | `backend/platform_values/machine.py, basis.py, backend/domain/platform_values.py` | `plan, settle, record_extraction, machine_action, annual_shares_auto_eligible, pick_current` | `D_TIER` |
| Steward curation, decision notes, stale companies & Value Flags | `backend/platform_values/steward.py, stale.py, flags.py, backend/domain/text_types.py, backend/db/migrations/0241_value_flag_open_finding_per_fact.sql` | `approve, correct, dismiss, undo, pin, DECISION_NOTE_MIN, stale_decide, raise_flag, raise_audit_finding` | `STEW` |
| Nightly share-count audit, stored artifact, routes & submission splitter | `backend/platform_values/audit.py, audit_artifact.py, backend/pipeline/share_audit.py, backend/app/routers/admin_share_audit.py, backend/ingest/edgar/submission.py` | `must_see, needs_reader, raise_targets, build, open_must_see, submission_documents` | `STEW` |
| Fact writers & share publication clock (3 bases) | `backend/ingest/shares.py, cash_burn.py` | `ingest_shares_outstanding, shares_publication, count_publication, ingest_cash_burn` | `DB_PV` |
| User read, Workbench meters, Ticker Lookup & Replay | `backend/platform_values/user_view.py, market_cap.py, backend/app/routers/platform_values.py, backend/replay/export.py` | `values_for, live_caps, shares_at_event, FACT_TABLES` | `UI_WB` |
| Corpus section extractor & wide-form split fallback | `backend/corpus/extract_sections.py, backend/pipeline/business_corpus.py, backfill_splits.py` | `extract_profile_for_cik, WIDE_FORMS, PRIMARY_ONLY_FORMS` | `CORPUS` |

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| Nightly late legs (`pipeline/audit_submissions.py`, then `pipeline/nightly_extraction.py`, before `vendor_share_evidence`), post-pass `pipeline/share_audit.py` cron step, and onboarding post-queue step (`pipeline/onboarding.py`) | Machine (cron sidecar) | `audit_submissions`: `MAX_FETCHES_PER_NIGHT`, `RESERVE_S` of `cron_run_timeout_s`, `MAX_FAILURES_IN_A_ROW`, size & `</SEC-DOCUMENT>` guards (reads only); `nightly_extraction`: kill switch (`platform_extraction_max_names`), pass budget, company write lock (`db/write_lock.py`); `share_audit`: read-only DB conn, cache-only (`live_fetches == 0`), refuses exit 75 while lock 1 is held, writes `data/share_audit/latest.json` and `data/cron_steps/share_audit.json` |
| `POST /admin/platform-values/{security_id}/extract` (any extractable security with CIK in `security_master`), `/candidates/{candidate_id}/approve` & `/dismiss`, `/{security_id}/correct`, `/decisions/{decision_id}/undo`, `/{security_id}/pin` & `/unpin`, `/flags/{flag_id}/close` & `/reopen`, `/admin/stale-companies/...`, and `/admin/share-audit` (`GET`, `GET /rows?list=needs_reader\|unaudited`, `POST /raise`) | Steward | `require_super_admin` (`app/main.py`), `platform_values/steward.py` (company write lock, correction rule, `DECISION_NOTE_MIN` note stored only on `platform_value_decision.reason`), `admin_share_audit.py` (`POST /raise` refuses inside nightly window, active pass, stale run, or code mismatch), `tests/app/test_workspace_isolation.py` |
| `GET /platform-values/theses/{thesis_id}`, `GET /platform-values/{security_id}` (`app/routers/platform_values.py`) | Anyone signed in | `require_user`; serves `user_view.values_for` (never unverified awaiting/pending numbers or steward emails) |
| `GET /workbench/securities/{security_id}/extract` (read-only for values; never calls `extract_one`, `due()`, or `record_extraction`; its only write is a plain user's allowance unit, a `user_action_count` row) | Anyone signed in (role-split) | Plain users: `require_own_security` + `allowance.charge("extract")` -> purity-only (`extract_purity_for_security`); stewards: exempt from ownership/allowance checks -> read-only `extract_with_annual_fallback` + optional LLM `propose_purity` |
| `POST /value-flags` and `GET /admin/filings/...` (`cached_filing.py`) | Plain user (flags) / Steward (cached filing reader) | Flags: `_plain_user_only` (403 for stewards), `_require_own_security`, transactional `allowance.take(conn, user.id, "flag")`; cached reader: `require_super_admin` + path/slot guards |
| `python -m pipeline.extract_values` (`--apply`, `--rescan awaiting`, `--rescan annual`) | Operator | Dry run by default; `--apply` takes job lock 7 (`LOCK_ID_EXTRACTION`), refuses inside nightly window or active pass (exit 75) |
| `python -m pipeline.nightly_extraction --apply` | Operator | Refuses inside nightly window or active pass via `_refusal(conn)` (exit 75); does not take lock 7 |
| `python -m pipeline.business_corpus`, `python -m pipeline.backfill_splits` | Operator | Dry run by default; `--apply` writes under `DATA_TENANT_ID` (`backfill_splits` takes call-of-record lock, exit 75) |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_PLATFORM_EXTRACTION_MAX_NAMES`, `ALPHADECK_PLATFORM_EXTRACTION_BUDGET_S`, `ALPHADECK_PLATFORM_EXTRACTION_ONBOARD_MAX_NAMES`, `ALPHADECK_PLATFORM_EXTRACTION_HOLD_H`, `ALPHADECK_PLATFORM_EXTRACTION_RETRY_MAX` | `backend/domain/settings.py` | Yes (API and cron) |
| `ALPHADECK_CRON_RUN_TIMEOUT_S`, `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_USER_AGENT` | `backend/domain/settings.py` | Yes (API and cron) |
| `ALPHADECK_ALLOWANCE_EXTRACT_PER_DAY`, `ALPHADECK_ALLOWANCE_FLAG_PER_DAY` | `backend/domain/settings.py` | Yes (API only) |
| `SHARE_AUDIT`, `SHARE_AUDIT_TIMEOUT_S` | `docker-compose.yml` -> `backend/scripts/daily_cron.sh` (`ALPHADECK_SHARE_AUDIT*`) | Yes (cron only) |
| `quarterly_span_min_days`, `quarterly_span_max_days`, `one_time_line_fraction`, `one_time_cash_positive_quarter`, `investments_reconcile_tolerance`, `pace_ratio_low`, `pace_ratio_high`, `cover_eps_tolerance`, `cash_auto_companyfacts_behind`, `debt_securities_counted`, `investments_equity_guard`, `investments_statement_guard`, `annual_shares_auto_max_age_days`, `shares_max_age_days`, `interim_scan_max`, `annual_stale_runway_days`, `exhibit_scan_max` | `backend/domain/config.py` (`ExtractorConfig`) | No (config, not environment) |

## Known limits

- Only `filings.recent` in `submissions/CIK<10>.json` is inspected for periodic forms, tagged `6-K`s, and `F-6` ADR evidence; older archive pages are not walked.
- Amendments (`10-Q/A`, `10-K/A`, `20-F/A`, `40-F/A`, `6-K/A`) never trigger periodic selection or path switching (though a newer companyfacts cover count from an amendment blocks domestic `AUTO` via `newer-count-other-filing`, and `WIDE_FORMS` includes periodic `/A` forms for split fallback).
- Annual `20-F`/`40-F` cash and burn readings and tagged `6-K` interim share counts never auto-apply; they always wait for steward ratification.
- Untagged foreign `6-K` filings (press releases without `isXBRL`) are never parsed for interim share counts or cash/burn because narrative tables lack machine-tagged period dates.
- Share counts without an exact match across the three disk-cache publication bases (such as weighted multi-class totals or manually edited values) store `filing_accepted=NULL` and count from `recorded_at` on historical public-clock reads (late, never early).
- `fact_cash_burn` carries no filing acceptance column and always gates on `recorded_at` on the public clock; `stale.py` `withhold` decisions apply only to live views and never rewrite past-as-of history (invariant #1).
- `cached_filing.py` refuses documents larger than `MAX_DOCUMENT_BYTES` and serves only already-cached files under `forms/` without issuing live SEC requests.
- `audit_submissions` warms complete submissions (`forms/<accession>/<accession>.txt`) behind steward-set standing share counts only when both the cited doc and complete submission are absent from disk cache, skipping bodies past `SUBMISSION_BOUND_MULTIPLE * MAX_DOCUMENT_BYTES` (`too_large_accessions`) and rejecting truncated bodies not ending `</SEC-DOCUMENT>` (`InvalidBody`, uncached).
- Admin company and cash pages distinguish why a market cap is missing (`unknown` when no price or share count is available vs. `withheld` when the platform withholds the count).

## Acceptance questions

1. Can a share count or a cash and burn value read from a 10-Q change a call?
2. A 10-Q is accepted by EDGAR today. When is the company first extracted, and from when does its share count count on the public clock?
3. A company files a 10-Q/A amending last quarter. Does the amendment trigger a new extraction?
4. A foreign filer files a 20-F, then a 6-K tagged as inline XBRL. Which of their values can apply without a steward?
5. A split takes effect after the date of the share count a 10-Q reports. What happens to that reading?
6. A steward fixed a company's share count; a newer 10-Q then arrives and the machine reads it cleanly. Does the machine replace the steward's value?

## Related

- Interactive flowchart: [periodic-filings.html](./periodic-filings.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/EXTRACTOR.md`, `docs/EXTRACTOR_ANNUAL.md`, `docs/PLATFORM_VALUES.md`, `docs/PLATFORM_EXTRACTION.md`, `docs/SHARE_CLASSES.md`, `docs/VALUE_FLAGS.md`, `docs/STALE_COMPANIES.md`, `docs/INVARIANTS.md`
