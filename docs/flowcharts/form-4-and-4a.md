# Form 4 and Form 4/A processing flowchart

> **Verified against code, 2027-01-02.** The 66 backend files this chart cites are unchanged since that check (docstrings, comments and whitespace aside).

How a Form 4 or Form 4/A moves through the platform: enumeration from each lineage CIK's submissions JSON, the XML parse, storage in `fact_insider_txn` (a row whose date cannot be true is held in `insider_txn_hold`), the 4/A's storage, link and system decision, the one read seam (`ResolutionInputs.resolve`), the detectors and the pages. The machine runs the legs, the pre-loop 4/A sweep and the nightly scans; the steward decides held rows, owed 4/As and history flags on Admin; the operator runs the repair CLIs.

Where it reaches a call and where it is display only: the Overview's first bullets. A Key-1 insider conviction arms its member only with a Key-2 confirmation; the sell risk never withholds an arm. Neighboring steps: the submissions read in [submissions-json.md](./submissions-json.md), the 13D tape in [schedule-13d-13g.md](./schedule-13d-13g.md), the call rules in `docs/CALL_LOGIC.md`.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [form-4-and-4a.html](./form-4-and-4a.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

Section 16 insider filings (`Form 4` originals and `Form 4/A` amendments) for every CIK in a basket member's lineage. Originals append to `fact_insider_txn` (a row whose date cannot be true is held in `insider_txn_hold`); amendments are stored apart in `insider_amendment` with an append-only link and decisions. Every Postgres and replay read passes through one pure seam (`ResolutionInputs.resolve`) before any detector or page sees a row.

- Tables (DATA tenant, `no_update`): `fact_insider_txn`, `insider_txn_hold`, `insider_txn_hold_decision`, `insider_amendment`, `insider_amendment_link`, `insider_amendment_decision`.
- Call inputs (through the seam only): `insider_conviction` (code P, `ENTRY_TRIGGER`, `Kind.INSIDER`, CORE or FLIP), `insider_sell` (code S, `RISK_SIGNAL`, capped below `risk_block_severity`), and `activist_stake`'s holder screen (roles on any code; it can keep a 13D from firing). The 4/A sweep and the steward's decisions change what the seam returns.
- Display only: `insider_flow_90d` (Cockpit `Ins 30d` / `Ins 90d` and six dashboards), Scoreboard overlays and the private-purchase note, the Filings reader and the dashboards built on it (Insider Buying, Daily Digest and others), Ticker Lookup, the insider history flag and the held-row data flag.
- Forms Matched: `4` (originals -> `fact_insider_txn` / `insider_txn_hold`) · `4/A` (amendments -> `insider_amendment*`)
- Primary Fact Natural Key: `(tenant_id, security_id, accession, insider_name, valid_from, txn_seq, recorded_at)`
- Shared Read-Time Seam: `ResolutionInputs.resolve()`: 4/A compose -> holds (6-step) -> joint collapse -> internal-transfer tag
- Public & Signal Clocks: History read: `accepted` (`db/public_clock.py`) · Buy cluster clock: latest filing night (`_public_night`)
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #7 Inverse loudness, #9 Recall is sacred, #10 Person decides, #11 Exact membership, #12 DATA tenant, WB#1 Reversibility, WB#2 Keep it visible

## Path

- **1. Triggers, Lineage & Form 4 Parse** (pipeline/ingest_thesis.py::_form4_leg · fetch_ahead.py · ingest/edgar/form4.py)
  - `T1` Ingest Entry Points: Each entry runs `_form4_leg` for one security in the DATA tenant, so a company several workspaces hold ingests once.
  - `E1` Resolve CIK Lineage: The lineage: the master's current CIK first, then the prior CIK of each standing successor-CIK adopt and each standing confirmed predecessor link (`securities/cik_lineage.py`).
  - `E2` Submissions & FetchAhead: Reads `submissions/CIK{10}.json` per lineage CIK (the 8-K, 13D/G and filing-index legs reuse the cached copy).
  - `E3` Enumerate Form 4 & 4/A: One rule for which documents the leg reads, shared by `_form4_filer` and `FetchAhead`, so the prefetch and the writer read the same set.
  - `D_ONB` Onboarding Window Active?: In a nightly pass, a name still queued, in progress or failed in `security_onboarding` is windowed (`filed_since` = asof minus `onboard_nightly_window_days`) for the first `onboard_nightly_max_names` such names, and deferred after that (`OnboardingWindow.defer`: no lock, no fetch, no leg tonight).
  - `P_ONB` Filter Form 4s; Skip 4/A: Keeps Form 4s filed on or after `filed_since` (an unreadable `filed` is kept, #9) and reads no 4/A, since its original may predate the window and not be stored yet.
  - `D_SEEN` Form 4 Accession Already Seen?: `existing_accessions`: the security's accessions in `fact_insider_txn` plus its Form 4 holds (`form='4'`), so a filing whose every row is held is read once.
  - `SKIP_SEEN` Skip Already Handled: The accession is already stored or held for this security: no fetch, no row, so a re-run never grows the tables.
  - `F_XML` Fetch & Parse Form 4 XML: Fetches the raw XML (`form4_doc_url` drops the `xsl.../` folder) into the immutable `forms/` cache. `parse_form4`: one row per Table I `nonDerivativeTransaction`, all under the first `<reportingOwner>`, so a joint filing never double-counts inside one document.
  - `D_OTHER` Other Issuer or Parse Error?: Skips a filing whose `issuerCik` is outside the lineage `own` set (the member was the reporting owner of another company's stock), and one whose fetch or parse fails with a tolerable error (`ET.ParseError`, `ValueError`, `httpx.HTTPError`).
  - `SKIP_F4` Skip Filing (Reported): Reports the filing to the name's skip tally (`FORM4_OTHER_ISSUER` or `FORM4_UNPARSEABLE`, with its form and filed date) and stores nothing.
- **2. Acceptance Clock, Holds & Storage** (ingest/edgar/acceptance.py · insider_txn_hold · fact_insider_txn)
  - `D_ACC` Listed Acceptance Trusted?: `resolve_filing_acceptance` -> `resolve_acceptance`: the listed `acceptanceDateTime` is trusted when its ET date is the filing date and its ET time is within EDGAR's hours, 06:00-22:00 inclusive (`listed_is_trusted`).
  - `F_HDR` Header Fetch -> Date Bound: A listed time that fails the test is set aside.
  - `D_DATE` Implausible Transaction Date?: Per dated row (`filing_held_rows` -> `implausible_txn_date_code`), so one filer typo never costs the filing its good rows (invariant #9).
  - `DB_F4` Append to fact_insider_txn: Each plausible row appends (`append_fact`): `valid_from` = the transaction date, `txn_seq` = its position in the filing, the filing's `accepted` on every row, `recorded_at = now()`.
  - `DB_HOLD` Write to insider_txn_hold: Each refused row is written once to `insider_txn_hold` (0082, `no_update`, `ON CONFLICT DO NOTHING` on `(tenant_id, security_id, accession, txn_seq, form)`) in the transaction that stores the filing's good rows.
  - `HOLD_SCAN` Nightly Hold Scan & Page-Once: After the thesis loop, on a read-only connection, `run_hold_scan` reads the whole table, buckets each row as the read would (`insider_hold_repo.items` -> `hold_state`) and diffs the keys against the last evaluated pass.
  - `HOLD_ADM` Steward Holds (/admin/insider-holds): The steward's queue (`require_super_admin`): every hold with its bucket and a suggested date (`suggest`: a cited footnote, a sibling row, the period of report, the month/day arithmetic, a one-row filing's period of report, peer filings; bounded by the balance chain).
- **3. Form 4/A Ingest & Linking** (ingest/edgar/form4a.py · domain/insider_amendments.py · daily.py sweep)
  - `A1` Fetch & Parse Unseen 4/A: `ingest_amendments` runs in `_form4_filer` after that lineage CIK's originals, from the same submissions document (never on a windowed walk), so an original and its 4/A arriving together link.
  - `A2` Screen, Hold 4/A & Store: `ingest_form4a` skips a 4/A whose issuer CIK is not the CIK being walked (only that one CIK, not the lineage `own` set), then stores it as filed in `insider_amendment` with the rows the date rule accepts.
  - `A3` Link 4/A to Original Form 4: `_cascade` over the security's stored Form 4 rows plus its held Form 4 rows, undated (`stored_rows_by_accession` -> `with_held_rows`).
  - `A4` Classify, Match & Void Read: `classify` compares the 4/A's rows with the linked original's: `no_rows`, `void` (zero rows), `addition`, `clerical`, `field_change`, `correction`, `restatement`, `consolidation` or `partial`.
  - `D_RES` Needs Steward Review?: Where the amendment sits (`review_bucket`, read by the scan and the Admin panel, not at ingest).
  - `DB_AM` Write Link & System Decision: Every stored 4/A appends one `insider_amendment_link` (unlinked and rowless ones too) in the transaction that stores it (`write_link`).
  - `A_REV` Inside Review Line (Owed)?: Does the item change a buy or sell row a live call or a published edition page can still read? `review_line`: per signal code, `min(asof, first edition night) - horizons[code]` from the detectors' declarations (`signals.horizons.insider_signal_codes`); `insider_amendment_review_horizon_days` pins one flat window instead.
  - `A_SWEEP` Nightly Pre-Loop Sweep: Before the per-thesis loop of a live pass, `insider_amendment_repo.sweep` writes the system decision (or sole-match pick) for every stored 4/A that has no decision at all, so tonight's calls read the resolved state.
  - `A_ADM` Steward Panel (/admin/insider-amendments): The nightly `run_amendment_scan` (read-only, the active cards' members) pages once per newly owed item, naming every in-window one.
  - `A_HIST` Unresolved — Historical (Quiet): Listed in the panel's `historical` group, still decidable, never paged.
- **4. Read-Time Resolution Seam** (ResolutionInputs.resolve (Postgres & Replay parity) · instrument & private notes)
  - `R_LOAD` PIT Load (Postgres / Mirror): Postgres (`db/insider_resolution.py::load_inputs`) and the replay mirror (`replay/pit.py::_resolution_inputs`) load the same inputs, each gated at `known_at` on the read's clock (`recorded_at` on the record clock, the public instant on the public one), and hand them with the as-of `fact_insider_txn` rows to `ResolutionInputs.resolve`.
  - `R_AMEND` 1. Compose Form 4/As: `resolve_insider_rows`: each amendment's effective state (newest link plus standing decisions) suppresses the rows it voids or replaces, and the applied 4/As of each original are composed in SEC-acceptance order (`statement_order`, `compose_statements`).
  - `R_HOLD` 2. Resolve Held Rows: `resolve_holds` runs each visible Form 4 hold through `hold_state`, the ladder the steward's queue also reads.
  - `R_JOINT` 3. Collapse Joint Reports: One trade reported in separate Form 4s by several owners (a fund and its partner, a spouse, a trust) counts once, on the 0054 evidence.
  - `R_XFER` 4. Tag Internal Transfers: A code-P and a code-S row sharing date, shares and price, whose filings link their owners, are tagged `internal_transfer` and kept on the read (WB#2).
  - `R_INST` Non-Common Instrument Screen: Not a seam step: a pure predicate each reader applies after the seam. `insider_conviction`, `insider_sell`, `insider_flow_90d` (and through its characters the Scoreboard chips) leave a row whose own title names preferred, notes, debentures, bonds, warrants, rights or warrant-bearing units out of common-stock totals; the row stays shown (WB#2), and the Filings reader tags its Form 4.
  - `R_PRIV` Private-Purchase Display Note: Display only, never a call, score or screen input: a code-P row that is not a transfer leg gets a Scoreboard Event Ledger note when a footnote it cites matches `PRIVATE_PHRASES` and not `NOT_PRIVATE`.
- **5. Detectors, Calls & Consumers** (insider_conviction · insider_sell · activist_stake · display · repair CLIs)
  - `DET_BUY` Insider Conviction (Buy, Code P): Key 1 (`ENTRY_TRIGGER`, `Kind.INSIDER`).
  - `DET_SELL` Insider Sell Risk (Code S): A risk (`RISK_SIGNAL`, `Kind.INSIDER_SELL`, no grade; off when `insider_sell_enabled` is false).
  - `DET_ACT` 13D Holder Screen (Roles): With `activist_affiliate_screen` on, `activist_stake` reads the member's resolved Form 4 rows of every code for roles only (`reads_insider_roles`).
  - `DISP_FLOW` Display Insider Flow (30d/90d): Display only, never a call input: `insider_flow_90d` states 90 days of open-market buys and sells with a 30-day buy slice (Cockpit `Ins 30d` / `Ins 90d`), and gives each code-P buy one character (`BUY_SCREEN_CHARACTERS`) that the Scoreboard chips reuse.
  - `ASM` Call Assembler (Key 1 + Risk): Pure (invariant #13). `Kind.INSIDER` is a Key-1 conviction (`conviction_kinds`, `own_conviction_kinds`): a live entry trigger that counts toward Warming, and arms its member when a Key-2 confirmation is live on the same member and no risk blocks it. `Kind.INSIDER_SELL` is a risk below `risk_block_severity`: counter-case and setup-strength haircut only (invariant #5).
  - `UI_CALLS` Board, Cockpit, Editions, Notify & Replay: Live and edition CallCards; an armed name's notification (`insider buy`); the page-once health lines for newly owed 4/As and newly held uncounted rows (`notify/__init__.py`); the backtest's Key-1 attribution, where `insider` wins over every other source (`replay/key1.py`).
  - `UI_TAPE` Scoreboard, Insider Buying, Filings & Ticker: Display only.
  - `REPAIR` Repair & Backfill CLIs: The operator's CLIs (the `data-repair` skill).

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Onboarding window / defer | A name still onboarding, met in a nightly pass | Windowed to `filed_since` with no 4/A for the first `onboard_nightly_max_names`; deferred after that | `D_ONB` |
| Incremental accession skip | Accession in `fact_insider_txn` or `insider_txn_hold` (`form='4'`) | Skip with 0 fetches and 0 writes (`existing_amendment_accessions` for 4/A) | `D_SEEN` |
| Other-issuer & fault isolation | `issuerCik` outside lineage `own`, or tolerable fetch/parse error | Skip and count (`FORM4_OTHER_ISSUER` / `FORM4_UNPARSEABLE`); any other error fails the leg | `D_OTHER` |
| Acceptance trust & fallback | ET date == `filed` and 06:00-22:00 ET | Trust the listed time; else the filing's header (cache-first); else 23:59:59 ET of the filing date | `D_ACC` |
| Implausible transaction date | Year before 1934, after the accession's year, or after the acceptance's market date and the last signature date | Hold the row; the filing's other rows still store (invariant #9) | `D_DATE` |
| 2-step linker & tie-breaks | `orig_date_owner` -> `owner_txn_date`, excluding `made_public_after` | One original (directly or by `row_tie_break`), `duplicates`, `ambiguous` (rule 2b `sole_match` may pick), or `unlinked` / `no_rows` | `A3` |
| Row match & void reading | Matched disposition (`match_rows`) or zero-row `void` (`void_reading`) | Compute `replaced_rows` (exact shapes -> sums -> `FIX`/`ADD` words) or `retract`/`no_retraction`/`held` | `A4` |
| Supersede sentence, by date | A row-level 4/A's words say it replaces an earlier 4/A, and the sentence gives a full month name, ISO or m/d/yyyy date (`supersede_dates`) | Removes an earlier 4/A filed or accepted that day; a date that matches none still counting removes nothing by itself and goes to the number match | `R_AMEND` |
| Supersede sentence, by numbers | The sentence is there and no date in it removed an earlier 4/A (`same_reported_trade`) | Each later row replaces at most one earlier row with the same owner, date, code, shares and price (acquired/disposed, title, direct/indirect and ownership nature must not conflict), newest earlier 4/A first. The match is exact: a blank date, code, shares or price never matches, and no sum of lots or `FIX` wording decides here. Every other earlier trade still counts, and this 4/A's Admin card names its filing for as long as that earlier 4/A has a trade counting through any original (an undated trade, or one in another company's stock, is in no read and does not keep the card), even after a later 4/A replaces this one's own rows (for an earlier 4/A of this original alone, it ends when the steward applies or keeps, or a later filing removes the trade). Two 4/As that correct the same row of the original are compared by `match_rows` instead, sentence or not; there the later one wins even with blank codes | `R_AMEND` |
| Supersede sentence with no date read | No date read in the sentence when the 4/A is ingested | Counted for that night (`FORM4A_SUPERSEDE_UNDATED`): Skipped filings and a Nightly issues line on Admin, and the count in the Issues log. A date that reads and matches nothing is not counted, only shown on the card | `A2` |
| Steward settles a flagged 4/A | The card says an earlier 4/A still counts | Use the correction on this 4/A: it replaces the original and every earlier 4/A with only its own trades. Keep the original on the earlier 4/A: that one is set aside, and any of the original's trades it had replaced count again unless this 4/A or a later one replaces them. Use the correction is on the card only where it can still be applied. An earlier 4/A that also amends another Form 4 keeps counting there, so a trade both filings report counts twice, and it stays named until it is set aside | `A_ADM` |
| Review line (owed vs historical) | Unresolvable 4/A changes a signal row vs `review_line` | Inside line -> `owed` (pages once); outside -> `historical` (quiet, originals stand) | `A_REV` |
| 6-step held-row ladder | Visible Form 4 hold at read time | Drop legacy fact -> 4/A withdrawn/replaced -> 4/A same trade -> steward decision -> on-time `filing_night` -> omitted | `R_HOLD` |
| Joint-report collapse | 2+ owners in 2+ filings match on date, code, shares, price and holding; not two direct; filings linked | One survivor carrying `joint_reporters`, `joint_roles`, `joint_accessions` | `R_JOINT` |
| Internal-transfer tag | Same `(date, shares, price)` P+S linked by `same_filer` / `shared_holding` / `named_holding` | Tag `INTERNAL_TRANSFER` (never drop); detectors exclude and name it (WB#2) | `R_XFER` |
| Buy conviction screens & grade | A code-P cluster of kept buys clears `insider_min_usd` and is live from its filing night for its grade | Key-1 `INSIDER`, CORE or FLIP; CORE first, then the newest anchor | `DET_BUY` |
| Sell risk screens & cap | `insider_sell_enabled`, and a fresh kept code-S cluster clears the dollar, distinct-seller and senior floors | `INSIDER_SELL` risk dated at the anchor trade date, capped at `insider_sell_max_score` (never withholds an arm) | `DET_SELL` |

## Scenarios

1. Open-Market Buy -> Key-1 Call: `T1 -> E1 -> E2 -> E3 -> D_ONB [No (full recent)] -> D_SEEN [No (new)] -> F_XML -> D_OTHER [No (keep)] -> D_ACC [Yes (trusted)] -> D_DATE [No (plausible)] -> DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY -> ASM -> UI_CALLS`
2. Discretionary Sell Risk (Code S): `DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_SELL -> ASM -> UI_CALLS`
3. Impossible Date -> Hold -> Filing Night: `F_XML -> D_OTHER [No (keep)] -> D_ACC [Yes (trusted)] -> D_DATE [Yes (held #3)] -> DB_HOLD -> HOLD_ADM [holds + steward decisions] -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY`
4. Form 4/A Auto-Applied Correction: `DB_F4 [after originals (full walk)] -> A1 -> A2 -> A3 -> A4 -> DB_AM [link + sys] -> D_RES [No (auto/inert)] -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> DET_BUY`
5. Ambiguous 4/A -> Steward Review: `A1 -> A2 -> A3 -> A4 -> DB_AM [link + sys] -> D_RES [Yes (review)] -> A_REV [Yes (owed)] -> A_ADM [verdict / undo] -> R_AMEND`
6. Joint Collapse & Internal Transfer: `DB_F4 -> R_LOAD -> R_AMEND -> R_HOLD -> R_JOINT -> R_XFER -> R_INST -> R_PRIV -> DISP_FLOW -> UI_TAPE`
7. Other-Issuer Filing Skipped: `T1 -> E1 -> E2 -> E3 -> D_ONB [No (full recent)] -> D_SEEN [No (new)] -> F_XML -> D_OTHER [Yes (skip)] -> SKIP_F4`
8. Onboarding Window + Header Fallback: `T1 -> E1 -> E2 -> E3 -> D_ONB [Yes (windowed)] -> P_ONB -> D_SEEN [No (new)] -> F_XML -> D_OTHER [No (keep)] -> D_ACC [No (drifted)] -> F_HDR -> D_DATE [No (plausible)] -> DB_F4`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Ingest leg, CIK lineage, per-filing tolerance | `backend/pipeline/ingest_thesis.py` | `_form4_leg, _form4_filer, _filers, _tolerable_filing_error` | `T1` |
| Concurrent prefetch pool & replay handoff | `backend/pipeline/fetch_ahead.py` | `FetchAhead, ReplayingEdgar, Handoff, fetch_workers` | `E2` |
| Submissions enumeration & Form 4/4A filter | `backend/ingest/edgar/submissions.py, form4a.py` | `form4_filings, form4_leg_filings, form4_doc_url, filed_on_or_after` | `E3` |
| Onboarding window, nightly plan & fast-lane job | `backend/domain/onboarding.py, pipeline/onboarding.py, pipeline/daily.py, workbench/ingest_jobs.py` | `OnboardingWindow, HISTORY_LEGS, plan_promote, _OnboardingPlan, start_ingest_job` | `D_ONB` |
| Form 4 XML parser, sanity bound, fact & hold writers | `backend/ingest/edgar/form4.py` | `parse_form4, ingest_form4, implausible_txn_date_code, filing_held_rows, write_hold, other_issuer_cik, existing_accessions` | `F_XML` |
| Acceptance clock trust test, header fetch & bound | `backend/ingest/edgar/acceptance.py` | `resolve_acceptance, listed_is_trusted, read_header_acceptance, filing_date_bound, trusted_listed` | `D_ACC` |
| Form 4/A ingest, linking persistence & system decisions | `backend/ingest/edgar/form4a.py` | `ingest_amendments, ingest_form4a, parse_form4a, stored_rows_by_accession, write_link, write_pick` | `A1` |
| Pure 4/A rules, linker, row match, composition & seam | `backend/domain/insider_amendments.py` | `link_amendment, _cascade, classify, match_rows, void_reading, sole_match, compose_statements, ResolutionInputs.resolve, review_line` | `R_AMEND` |
| Pure held-row 6-step ladder & deterministic suggestions | `backend/domain/insider_holds.py` | `resolve_holds, hold_state, placement_night, suggest, peer_matches` | `R_HOLD` |
| Joint-report collapse & internal-transfer screen | `backend/domain/insider_joint_reports.py, insider_internal_transfers.py` | `collapse_joint_reports, filing_links, screen_internal_transfers, names_owner` | `R_JOINT` |
| Non-common instrument screen & private-purchase note | `backend/domain/insider_instrument.py, insider_private_purchases.py` | `is_other_security, is_non_common_title, private_purchase_note` | `R_INST` |
| Dual-engine PIT loaders & public clock | `backend/db/insider_resolution.py, db/public_clock.py, replay/pit.py` | `load_inputs, aux_public_sql, hold_accepted_sql, _resolution_inputs` | `R_LOAD` |
| Nightly scans, pre-loop sweep & steward Admin APIs | `backend/pipeline/insider_*_scan.py, app/routers/admin_insider_*.py` | `run_amendment_sweep, run_amendment_scan, run_hold_scan, /admin/insider-amendments, /admin/insider-holds, /admin/insider-history-flags` | `A_ADM` |
| Detectors, display flow, overlays, dashboards & export | `backend/signals/, dashboards/, scoreboard/, replay/` | `insider_conviction, insider_sell, activist_stake, insider_flow, episode_insider_overlays, insider_tracker, export` | `DET_BUY` |
| Operator repair & backfill CLIs | `backend/pipeline/` | `backfill_accepted, backfill_predecessor_filings, relink_amendments, rederive_amendment_matches, repair_insider_*, backfill_aff10b5_1, backfill_insider_holds, repair_impossible_txn_dates` | `REPAIR` |

## Who can do what

| Entry point, route, or CLI | Who | Enforced by |
|---|---|---|
| Nightly `_form4_leg`, `run_amendment_sweep`, `run_amendment_scan`, `run_hold_scan`, onboarding `HISTORY_LEGS`, fast-lane promote (`start_ingest_job`) | Machine (cron sidecar, background thread) | `pipeline/daily.py`, `pipeline/onboarding.py`, `db/write_lock.py`, `routers/workbench.py` (`require_user`, daily allowance for plain users; stewards exempt) |
| `GET/POST /admin/insider-holds` (`approve`, `dismiss`, `decisions/{id}/revoke`) | Steward | `require_super_admin` (`backend/app/routers/admin_insider_holds.py`); append-only `insider_txn_hold_decision` with single-revoke trigger |
| `GET/POST /admin/insider-amendments` (`apply`, `keep`, `add`, `link`, `undo-pick`, `decisions/{id}/revoke`) | Steward | `require_super_admin` (`backend/app/routers/admin_insider_amendments.py`); append-only `insider_amendment_decision` |
| `GET/POST /admin/insider-history-flags` (set and undo tracking-stock cutoff flags) | Steward | `require_super_admin` (`backend/app/routers/admin_insider_history.py`) |
| `python -m pipeline.backfill_predecessor_filings`, `relink_amendments`, `rederive_amendment_matches`, `repair_insider_ownership`, `repair_insider_filer_text`, `repair_insider_trading_symbol`, `repair_adr_insider_misattribution`, `backfill_insider_holds` | Operator | Dry run by default; `--apply` takes the repair lock (exit 75 if busy) and journals a `data_repair` row |
| `python -m pipeline.backfill_accepted`, `python -m pipeline.backfill_aff10b5_1` | Operator | Dry run by default; `--execute` takes the repair lock (exit 75 if busy), appends re-versions and journals a `data_repair` row |
| `python -m pipeline.repair_impossible_txn_dates` | Operator | Dry run by default; an explicit `DATABASE_URL`; `--apply` takes the repair lock and deletes the pre-0082 rows the year rule refuses, journaled |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `insider_cluster_window_days`, `insider_min_usd`, `insider_core_min_distinct`, `insider_core_min_usd`, `insider_strong_single_usd`, `insider_senior_role_keywords`, `insider_offmarket_below_low_frac`, `insider_offmarket_above_high_frac`, `insider_max_plausible_txn_usd`, `insider_hold_on_time_days`, `insider_core_alpha_liveness_days`, `insider_flip_alpha_liveness_days`, `insider_10b5_1_buy_weight` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `insider_sell_enabled`, `insider_sell_cluster_window_days`, `insider_sell_min_usd`, `insider_sell_min_distinct`, `insider_sell_require_senior`, `insider_sell_liveness_days`, `insider_sell_max_score` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `activist_affiliate_screen`, `activist_insider_lookback_days`, `activist_insider_role_keywords` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES` | `backend/domain/settings.py` | Yes (API and cron) |
| `ALPHADECK_INSIDER_AMENDMENT_REVIEW_HORIZON_DAYS` | `backend/domain/settings.py` | No |
| `ALPHADECK_INGEST_FETCH_CONCURRENCY`, `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_USER_AGENT`, `ALPHADECK_NIGHTLY_WALK_ONCE` | `backend/domain/settings.py` | Yes (backend and cron) |
| `ALPHADECK_ONBOARD_NIGHTLY_WINDOW_DAYS`, `ALPHADECK_ONBOARD_NIGHTLY_MAX_NAMES`, `ALPHADECK_ONBOARD_FAST_LANE_MAX` | `backend/domain/settings.py` | No |

## Known limits

- Only `filings.recent` (about the 1,000 newest filings of all forms) is read. A Form 4 or 4/A listed only on an older `filings.files[]` page is never ingested; `backfill_accepted --deep` reads those pages only to date stored rows.
- A Table I row with no `transactionDate` is neither stored nor held, so no reader sees it.
- A filing that stored and held nothing (no Table I row, or every row undated) is not marked seen; every walk re-reads it from the `forms/` cache.
- The 4/A other-issuer screen compares the issuer with the one CIK being walked, not the lineage, so a 4/A listed under one lineage CIK about another is skipped as another issuer's. Each lineage CIK's 4/As link before the next CIK's originals are stored.
- A supersede sentence is cut at its first period and a date before the noun is not looked at, so `Jan. 20, 2026` or `the January 20, 2026 Form 4/A` reads as no date and goes to the number match. `the 1/20/2026 Form 4/A` does not match the phrase at all: it removes nothing, and is neither counted nor flagged.
- A supersede sentence whose date matches removes the earlier 4/A only from the chain of the original the later 4/A amends. An earlier 4/A that also amends another Form 4 still counts through that one, so a trade both report counts twice, and no card says so; with no matching date the card does name it.
- The number match can remove one earlier 4/A row that a still-later 4/A had been replacing together with another row as a sum of lots (`match_rows`). The sum then no longer forms, so the other row stays counted; the card of the 4/A with the supersede sentence names its filing.
- A supersede sentence is weighed only against earlier 4/As of the same original. A 4/A that amends a different Form 4 is neither removed nor named by it.
- A held 4/A row (`amendment_row`) is paged once and never applied (not built).
- A forward split missing from the split list restates pre-split bars down against an as-traded buy price, so a real pre-split buy can trip `insider_offmarket_above_high_frac`; the stale-split monitors guard the list.
- A pre-XML-era filing never parses (`FORM4_UNPARSEABLE`); it is counted each pass and retried.
- A co-reporter collapsed into a joint survivor keeps its role in `joint_roles` for seniority, but `activist_stake.holder_screen` reads only the surviving row's `rpt_owner_cik`.
- The buy detector's CORE size test compares the cluster total with `insider_strong_single_usd`; the dial's comment in `domain/config.py` describes a single buy.

## Acceptance questions

1. An insider buys on Monday and the Form 4 is accepted by EDGAR at 21:30 ET on Wednesday. What date does the stored row carry as `valid_from`, and from which point does the buy count for the call?
2. A Form 4 row carries a transaction date that cannot be true (a year after the filing). What happens to that row and to the filing's other rows, and how can the row still reach the detectors?
3. A Form 4/A amends an original buy. Where is it stored, when does it change what the buy detector sees, and when does it wait on the steward?
4. A Form 4/A says it replaces the earlier Form 4/A and gives no date. What happens to the earlier one's trades, and where does the steward learn of it?
5. Two earlier Form 4/As report the same trade, and a later one that says it replaces an earlier amendment, with no date, reports it once. How many times does the trade count, and what can the steward do?
6. Can a cluster of insider open-market sells withhold an arm on a member's call?
7. A cluster of insider open-market buys clears the dollar floor. Does that alone arm the member, and what grade can it carry?
8. A Form 4 is listed in the company's submissions JSON only on an older `filings.files[]` page, past the newest filings. Is it read?

## Related

- Interactive flowchart: [form-4-and-4a.html](./form-4-and-4a.html)
- Neighboring charts: [submissions-json.md](./submissions-json.md) (the shared submissions read and filing index), [schedule-13d-13g.md](./schedule-13d-13g.md) (the 13D tape the holder screen reads), [form-8k.md](./form-8k.md), [form-25-and-15.md](./form-25-and-15.md)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning docs: `docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DISPLAY_SIGNALS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/CALL_LOGIC.md`, `docs/CLI.md`, `docs/INVARIANTS.md`
