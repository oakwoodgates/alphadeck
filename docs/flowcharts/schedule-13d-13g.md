# Schedule 13D and 13G processing flowchart

> **Code changed since last check** (verified 2026-12-30). Changed since then: `backend/calls/assembler.py`, `backend/domain/enums.py`, `backend/signals/common.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

End-to-end processing of SEC beneficial ownership schedules (`SC 13D`, `SC 13D/A`, `SCHEDULE 13D`, `SCHEDULE 13D/A`, `SC 13G`, `SC 13G/A`, `SCHEDULE 13G`, `SCHEDULE 13G/A`) from submissions enumeration through `fact_activist_stake` storage, `activist_stake` detection, call composition, and UI overlays. The machine runs the ingest leg on the nightly pass, cold-name onboarding, and fast-lane promote; the operator runs repair and predecessor backfill CLIs; users see results through calls, filings dashboards, Ticker Lookup, and the Scoreboard drawer. Read this companion alongside the interactive visual flowchart in [schedule-13d-13g.html](./schedule-13d-13g.html) and the owning docs (`docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DATA_SOURCES.md`).

Where this filing reaches a call: only a live, unscreened 13D-family original, read point in time by `signals/activist_stake.py`, becomes a Key-1 conviction; its CORE grade and its liveness (`exit_by`) enter the call assembler. 13G rows and 13D/A amendments change a call only through that detector: a 13G enriches the label, a same-filer 13D/A under 5% ends the fire (with `activist_exit_terminates` on), and with `activist_affiliate_screen` on, a controlling stake or the filer's officer or director role on the Form 4 tape screens an original out (labeled and shown, never fired). Everything else is display only: the filings dashboards, Ticker Lookup and the episode drawers show every stored row, and none of them feeds a call.

Neighboring steps live in other charts: the submissions index and its cache in [submissions-json.md](./submissions-json.md); the Form 4 tape the holder screen reads in [form-4-and-4a.md](./form-4-and-4a.md); the shared acceptance helper (`filing_acceptance`) and the 8-K tape in [form-8k.md](./form-8k.md). The call assembler has no chart: `docs/CALL_LOGIC.md` owns it.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [schedule-13d-13g.html](./schedule-13d-13g.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

Beneficial ownership schedules filed with the SEC when a holder crosses 5% ownership. `13D` declares intent to influence (Key-1 conviction candidate); `13G` is passive ownership (stored for recall and 13G->13D switch enrichment).

- Table: `fact_activist_stake` (`DATA_TENANT_ID`, `no_update` trigger; append-only on ingest and date repairs).
- Signal: `SignalEvent(role=ENTRY_TRIGGER, kind=ACTIVIST_STAKE, grade=CORE)` — dials in `domain/config.py`.
- Call effect: Key-1 conviction — WARMS alone; ARMS with a co-located Key-2 confirmation (`TECHNICAL_BREAKOUT` or `LAGGARD`) unless a risk signal withholds it.
- Reaches a call only through `signals/activist_stake.py` (a live, unscreened 13D-family original). Display only: every 13G, every amendment, screened and stale originals, on the filings dashboards and episode drawers.
- Forms Matched (8 strings): `SC 13D`, `SC 13D/A`, `SCHEDULE 13D`, `SCHEDULE 13D/A`, `SC 13G`, `SC 13G/A`, `SCHEDULE 13G`, `SCHEDULE 13G/A`
- Destination Table: `fact_activist_stake` (`DATA_TENANT_ID`, `no_update` trigger)
- Natural Key & Version Unique: Identity: `(tenant_id, security_id, accession)` · Version unique: `(+ recorded_at)`
- Public Clock: `valid_from = public_date(accepted, filed)` — never in-document `dateOfEvent`
- Invariants: #1 No lookahead, #3 Deterministic triggers, #6 Explainability, #9 Recall is sacred, #11 Exact membership, #12 DATA tenant, WB#2 Keep it visible

## Path

- **1. Triggers & Enumeration** (pipeline/ingest_thesis.py::_schedule13_leg)
  - `T1` Ingest Entry Points: Invokes `_schedule13_leg` per resolved basket member, writing into the shared `DATA_TENANT_ID` so a company held in multiple workspaces is ingested once.
  - `E4` Still Onboarding Tonight?: Decided per company before its lock is taken.
  - `DEFER` Not Walked Tonight: A cold name past the pass's onboarding cap is listed on the result with its onboarding status and skipped; its 13D/G filings load when the onboarding job or a later pass walks it.
  - `E1` Resolve CIK Lineage: Enumerates every CIK belonging to the security's lineage, current CIK first, so re-registrations and reorganizations do not hide historical stakes.
  - `E2` Submissions JSON: Reads the company's own EDGAR submissions index.
  - `E3` Match 8 Form Strings: Filters `filings.recent` against `SCHEDULE13_FORMS` across both EDGAR naming eras so the Dec 2024 structured-XML rename never silently drops filings.
  - `E5` Filter filed >= filed_since: Always runs: with no window (`filed_since = None`) every schedule passes; for a windowed onboarding name only those filed on or after `filed_since` pass.
- **2. Identity & Subject Resolution** (ingest/edgar/schedule13.py::fetch_identity)
  - `P0` Load Latest Stored per Accession: Queries `DISTINCT ON (accession) ... ORDER BY accession, recorded_at DESC, id DESC` from `fact_activist_stake` for `(tenant_id, security_id)` to build the compare surface.
  - `D1` Prior Has Filer Identity?: Avoids re-fetching any document whose activist identity is already stored on the tape.
  - `P_REUSE` Reuse Stored Identity: Carries forward `filer_cik`, `filer_name`, and `pct_owned` from the latest stored version without touching disk cache or SEC.
  - `D2` Document Era & Form Family?: Applies Alpha Deck's bounded identity depth strategy so SEC traffic is only spent where structured covers exist or where 13D intent can fire.
  - `F_XML` Fetch & Parse primary_doc.xml: Strips the `xsl.../` display folder (`form4_doc_url`) to fetch the raw XML cover inline into the immutable `forms/` cache via the shared Postgres SEC budget (`sec_request_budget`).
  - `F_SGML` Fetch & Parse SGML {acc}.txt: Fetches `{accession}.txt` inline into the immutable `forms/` cache and parses machine-generated SEC SGML header key-value lines deterministically (no NLP).
  - `P_13G` No Document Fetch by Design: Non-XML passive 13G filings return `identity = None` without any SEC request.
  - `D_ERR` Fetch or Parse Exception?: Catches any HTTP, cache, or XML/SGML parse error inside `fetch_identity` so one bad document never aborts the security's leg or silently drops the filing.
  - `P_ERR` Keep Row with NULL Identity: Keeps the filing with NULL filer fields instead of dropping it, increments `identity_skipped`, and records a `SCHEDULE13_IDENTITY` skip.
- **3. Ingest Screens, Public Clock & Storage** (DATA tenant · fact_activist_stake)
  - `D_OUT` Outbound 13D Stake?: EDGAR indexes a 13D in both the filer's and the subject's feeds.
  - `DROP_OUT` Skip Outbound Stake: Keeps the filing off this security's tape because the feed owner is the FILER of a stake in someone else, not the subject company.
  - `D_CHG` Matches Latest Stored Surface?: Compares the candidate row's 5-field fact surface against the latest stored version for this accession. `accepted` is deliberately excluded from the compare surface (re-dating runs only via `repair_filing_dates`).
  - `SKIP_IDEM` Skip Duplicate Append: The tape already records this exact filing surface; nothing is written.
  - `CLK` Resolve Acceptance & valid_from: Dates the filing by when EDGAR made it public (rule `2026-11-filings-dated-by-acceptance`), never the in-document crossing date.
  - `DB` Append to fact_activist_stake: Inserts an immutable versioned row into `fact_activist_stake` with `source_ref` pointing to the EDGAR filing-index URL, then commits the leg's own transaction.
  - `REPAIR` Repair & Backfill Tools: Operator-run maintenance CLIs.
- **4. Read-Time Detection & Screening** (signals/activist_stake.py::detect / score)
  - `D_SW` activist_stake_enabled?: Top-level config switch checked FIRST in `detect()`.
  - `NOOP1` No Fire (None): Returns `None` before querying `pit.activist_stake_facts`, `pit.security_cik`, or `pit.insider_txns`.
  - `PIT` Point-in-Time Tape Read: Reads the latest bitemporal version per accession with `valid_from <= asof` through `SignalPointInTimeData` (plus `pit.security_cik` for the self-filed screen, and `pit.insider_txns` only if `activist_affiliate_screen` is on).
  - `SPLIT` Partition 13D vs. 13G Family: The SEC form type is the fire boundary (invariant #3): 13D indicates >5% with intent to influence; 13G is passive ownership and never anchors a fire.
  - `F4_IN` Subject Form 4 Tape: Read ONLY when `activist_affiliate_screen` is ON: fetches the subject's own point-in-time Form 4 rows to identify officers and directors filing 13Ds on their own company.
  - `HS` Outside Activist or Control / Insider?: Evaluates 13D originals (grouped by accession) on two tests only: a stake at or above `activist_control_pct` (a parent or controlling holder), or a filer who is an officer or director on the subject's own Form 4s (a CEO, say).
  - `SCREENED` Label as Control Holder / Insider: Screened originals cannot anchor a fire, but are never hidden: if another activist anchors an episode on or before this filing, it rides that episode's provenance and `_screened_note` label.
  - `CAND` Filter to Live Clean 13D Originals: Filters `d_family` down to original 13D filings eligible to anchor a Key-1 conviction signal (`live_originals`).
  - `EXIT` Has Holder Exited (< 5%)?: When `CallConfig.activist_exit_terminates` is ON (the default config), checks each eligible original for a subsequent sell-down below 5% by the SAME resolved filer.
  - `DROP_EX` Exclude Exited Original: Drops the exited 13D from `live_originals` before picking the anchor.
  - `D_ANY` Any Live Original Survives?: If at least one eligible, non-exited 13D original remains, selects the anchor and emits a signal; otherwise returns `None`.
  - `NOOP2` No Fire (None): No `ACTIVIST_STAKE` signal is emitted for this security on `asof`.
  - `ANCHOR` Pick Anchor & Enrich Provenance: Selects the newest surviving original by `(valid_from, accession)` (deterministic tie-break for live/replay parity), collects every 13D-family filing from the anchor on (amendments and other originals) into provenance, and applies two display enrichments.
- **5. Signal Event & Consumers** (calls/assembler.py · UI overlays · replay export)
  - `SIG` Emit SignalEvent: Emits a deterministic Key-1 conviction `SignalEvent` anchored on `anchor.valid_from` with full EDGAR provenance.
  - `ASM` Call Assembler (Key 1): Because `Kind.ACTIVIST_STAKE` is in `conviction_kinds` and `own_conviction_kinds`, it plugs directly into the two-key call gate with zero special-casing.
  - `CALL_OUT` CallCard, Editions, Notify & Replay: Drives live and historical CallCards across the Board, Cockpit, nightly Editions, Scoreboard, armed notifications, and backtest Replay.
  - `DIRECT` Filings Dashboards · Episode Drawers · Replay Mirror Export: Display and export consumers read `fact_activist_stake` directly without fire-policy filtering so users and replay mirrors see every 13D, 13G, amendment, and screened filing.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Onboarding nightly window / defer | Company still onboarding, nightly pass only (checked before the lock) | Windowed to `onboard_nightly_window_days`, or not walked tonight past `onboard_nightly_max_names` | `E4` |
| Cached identity reuse | Prior row has `filer_cik` or `filer_name` | Reuse stored identity; 0 SEC fetches | `D1` |
| Non-XML 13G depth cap | 13G-family with blank or non-`.xml` `primary_doc` | Skip fetch; store with NULL filer and `pct_owned` | `D2` |
| Identity fetch/parse fault | Exception in `fetch_identity` | Keep row with NULL filer (`#9`), `identity_skipped++`, retry next pass | `D_ERR` |
| Outbound stake screen | 13D-family AND resolved `subject_cik != owner_cik` | Drop row, `subject_skipped++`; unresolved subject kept (`#9`) | `D_OUT` |
| Idempotent append | `(form, filed, filer_cik, filer_name, pct_owned)` matches latest | Append 0 rows; else append new version at DB `now()` | `D_CHG` |
| Master switch (first check) | `activist_stake_enabled` is false | Detector returns `None` immediately (0 PIT reads) | `D_SW` |
| Form-type fire boundary | 13G-family or `/A` amendment | Never anchors a fire (13G powers switch; `/A` rides provenance and exit) | `SPLIT` |
| Holder screen: control | Any row of 13D original has `pct_owned >= activist_control_pct` | Labeled `'control holder'` (wins over insider), blocked from firing, visible in UI | `HS` |
| Holder screen: insider | `filer_cik` matches subject Form 4 officer/director within lookback prior (or after, once public) | Labeled `'insider'`, blocked from firing; bare `'10% owner'` NOT screened | `HS` |
| Liveness & mis-attribution | Next session past liveness OR `filer_cik == subject_cik` OR `pct_owned < 5.0` | Cannot anchor; NULL fields kept (`#9`) | `CAND` |
| Exit termination | Later same-filer 13D/A (`<= asof`) has present `pct_owned < 5.0` | Terminates that original before anchor pick | `EXIT` |
| 13G -> 13D switch | Earliest prior same-filer clean 13G at least min gap earlier | Enriches label and prepends to provenance (no fire/grade/score change) | `ANCHOR` |

## Scenarios

1. New Activist 13D (XML): `T1 -> E4 [Walk] -> E1 -> E2 -> E3 -> E5 -> P0 -> D1 [No (new / NULL)] -> D2 [.xml (13D / 13G)] -> F_XML -> D_ERR [No] -> D_OUT [No (keep)] -> D_CHG [No (new / changed)] -> CLK -> DB -> D_SW [Yes] -> PIT -> SPLIT -> HS [Outside filer] -> CAND -> EXIT [No (active)] -> D_ANY [Yes] -> ANCHOR -> SIG -> ASM -> CALL_OUT`
2. 13G -> 13D Escalation: `DB -> D_SW [Yes] -> PIT -> SPLIT [13G switch check] -> HS [Outside filer] -> CAND -> EXIT [No (active)] -> D_ANY [Yes] -> ANCHOR -> SIG -> ASM -> CALL_OUT`
3. Outbound 13D Dropped: `T1 -> E4 [Walk] -> E1 -> E2 -> E3 -> E5 -> P0 -> D1 [No (new / NULL)] -> D2 [.xml (13D / 13G)] -> F_XML -> D_ERR [No] -> D_OUT [Yes (outbound)] -> DROP_OUT`
4. Control / Insider Screened: `DB [direct tape read] -> D_SW [Yes] -> PIT -> SPLIT -> F4_IN [role check] -> HS [Screened] -> SCREENED -> D_ANY [No] -> NOOP2 -> DIRECT`
5. Activist Exit (<5% /A): `DB -> D_SW [Yes] -> PIT -> SPLIT -> HS [Outside filer] -> CAND -> EXIT [Yes (exited)] -> DROP_EX -> D_ANY [No] -> NOOP2`
6. Non-XML 13G (No Fetch): `T1 -> E4 [Walk] -> E1 -> E2 -> E3 -> E5 -> P0 -> D1 [No (new / NULL)] -> D2 [Non-XML 13G] -> P_13G -> D_OUT [No (keep)] -> D_CHG [No (new / changed)] -> CLK -> DB [direct tape read] -> DIRECT`
7. Fetch Error -> Keep NULL: `P0 -> D1 [No (new / NULL)] -> D2 [.xml (13D / 13G)] -> F_XML -> D_ERR [Yes] -> P_ERR -> D_OUT [No (keep)] -> D_CHG [No (new / changed)] -> CLK -> DB`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Submissions enumeration (8 form strings) | `backend/ingest/edgar/submissions.py` | `SCHEDULE13_FORMS, schedule13_filings, form4_doc_url, filed_on_or_after` | `E3` |
| Ingest leg, CIK lineage, WalkMemo, skips | `backend/pipeline/ingest_thesis.py, walk_memo.py` | `_schedule13_leg, _filers, is_clean` | `T1` |
| Cover/header parsing, outbound screen, append write | `backend/ingest/edgar/schedule13.py` | `ingest_schedule13, fetch_identity, parse_structured_cover, parse_sgml_filed_by, parse_sgml_subject_cik` | `F_XML` |
| Public acceptance clock | `backend/ingest/edgar/acceptance.py` | `resolve_public_acceptance, listed_is_trusted_rolled, cached_header_acceptance, public_date` | `CLK` |
| Acceptance helper shared with 8-K | `backend/ingest/edgar/form8k.py` | `filing_acceptance, filing_index_url` | `CLK` |
| Onboarding gate, nightly budget, fast-lane job | `backend/pipeline/onboarding.py, daily.py, workbench/ingest_jobs.py` | `HISTORY_LEGS, plan_promote, _OnboardingPlan, start_ingest_job` | `E4` |
| Table schema & no_update trigger | `backend/db/migrations/0039_fact_activist_stake.sql` | `fact_activist_stake (+ 0072 accepted column)` | `DB` |
| Detector, holder screen, exit termination, 13G switch | `backend/signals/activist_stake.py` | `detect, score, holder_screen, _is_misattributed, _stake_exited, _switch_from_13g, horizons` | `HS` |
| Config dials & conviction kind membership | `backend/domain/config.py` | `CallConfig (activist_* dials, conviction_kinds)` | `D_SW` |
| Call assembly, replay Key-1, notifications | `backend/calls/assembler.py, replay/key1.py, notify/__init__.py` | `conviction_kinds, trigger_source` | `ASM` |
| Filings dashboards, episode overlays, mirror export | `backend/dashboards/filings.py, scoreboard/overlays.py, replay/export.py` | `rows_from_stakes, episode_activist_stakes, FACT_TABLES` | `DIRECT` |
| Operator repair & backfill CLIs | `backend/pipeline/` | `repair_filing_dates, repair_activist_misattribution, repair_outbound_stakes, backfill_predecessor_filings` | `REPAIR` |

## Who can do what

| Entry point or CLI | Who | Enforced by |
|---|---|---|
| Nightly `_schedule13_leg`, onboarding `HISTORY_LEGS`, fast-lane promote background job (`start_ingest_job`) | Machine (cron sidecar, background thread) | `pipeline/daily.py`, `pipeline/onboarding.py`, `db/write_lock.py`, `routers/workbench.py` (`require_user`, daily allowance for plain users) |
| `python -m pipeline.repair_filing_dates` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), cache-only append, stamps `security_change`, writes `data_repair` journal |
| `python -m pipeline.repair_activist_misattribution` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), executes hard `DELETE` on legacy self-filed rows, writes `data_repair` journal |
| `python -m pipeline.repair_outbound_stakes` | Operator | Dry run by default, from the cache only (`--live` may fetch); `--apply` appends an `other_subject_cik` version for each stored no-filer 13D that is about another company |
| `python -m pipeline.backfill_predecessor_filings` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), runs `_schedule13_leg`, writes `data_repair` journal |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `activist_stake_enabled`, `activist_13d_score`, `activist_13d_liveness_days`, `activist_switch_min_gap_days`, `activist_exit_terminates`, `activist_affiliate_screen`, `activist_control_pct`, `activist_insider_role_keywords`, `activist_insider_lookback_days` | `backend/domain/config.py` (`CallConfig`) | No (config, not environment) |
| `ALPHADECK_ACTIVIST_STAKE` (replay force-on; CLI `--no-activist-stake` forces off) | `backend/replay/run.py` | No |
| `ALPHADECK_ONBOARD_NIGHTLY_WINDOW_DAYS`, `ALPHADECK_ONBOARD_NIGHTLY_MAX_NAMES`, `ALPHADECK_ONBOARD_FAST_LANE_MAX`, `ALPHADECK_NIGHTLY_WALK_ONCE` | `backend/domain/settings.py` | No (`ALPHADECK_NIGHTLY_WALK_ONCE`: Yes) |
| `ALPHADECK_SEC_GLOBAL_RATE_PER_SEC`, `ALPHADECK_USER_AGENT` | `backend/domain/settings.py` | Yes |

## Known limits

- Only `filings.recent` (~1,000 newest filings) is enumerated; older `filings.files[]` archive pages are not walked.
- Individual 13D/G identity documents are fetched serially inline during `_schedule13_leg`; `pipeline/fetch_ahead.py` prefetches only the submissions JSON (and Form 4/4A), not 13D/G covers or SGML headers.
- Group filings record only the lead reporting person (`reportingPersonName` or first `FILED BY` block); other group members are visible via the EDGAR provenance URL and cannot be matched individually by `holder_screen`.
- Non-XML 13G filings keep NULL filer identity by design and do not participate in 13G-to-13D switch matching.
- The outbound screen checks 13D-family filings only: a structured-era 13G that a member files about another company is stored on the member's own tape and shows in its filings rows as a stake about it. It never fires, and `_is_misattributed` keeps a self-filed one out of the switch.
- A filer whose Form 4 rows were collapsed under a co-reporter (`domain/insider_joint_reports.py`) has no Form 4 row under its own CIK for the insider half of `holder_screen`.
- Standard backtest mirrors exported with `identity=False` return `None` from `ReplayPointInTimeData.security_cik()`, disabling the self-filed half of `_is_misattributed` while keeping the sub-5% half (edition mirrors pass `identity=True` for full parity).
- A malformed `filed` string passes `filed_on_or_after` (invariant #9) and then fails `date.fromisoformat` inside `ingest_schedule13`, rolling back the leg into `leg_errors` rather than skipping only that row.
- An outbound 13D whose first identity read failed is stored on the member's tape with NULL filer, pct and subject, and can fire on the member until a later read resolves it. That read appends a version with `other_subject_cik`, and from then on every read skips the filing. Rows stranded before this rule need `pipeline.repair_outbound_stakes`.
- A row reused from the tape (filer already stored) returns no `subject_cik`, so an outbound 13D stored before the outbound screen existed is never re-checked.

## Acceptance questions

1. A holder's 13D states an event date of the 1st, and EDGAR accepts it on the 10th. Which date does the platform count it from?
2. A holder files a passive 13G on a member. Can it reach a call, and what does it change?
3. An activist whose 13D fired later files a 13D/A showing 4% ownership. What happens to the signal?
4. A 13D original is filed by the company's CEO, or by a holder owning a controlling stake. Does it fire, and is it hidden?
5. A fresh outside 13D fires on a member. What does it do to the call alone, and when does it stop counting?
6. A member company files a 13D about a different company. Is that filing on the member's tape?

## Related

- Interactive flowchart: [schedule-13d-13g.html](./schedule-13d-13g.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Neighboring charts: [submissions-json.md](./submissions-json.md) (enumeration and the shared cache), [form-4-and-4a.md](./form-4-and-4a.md) (the Form 4 tape the holder screen reads), [form-8k.md](./form-8k.md) (the shared acceptance helper)
- Owning repo docs: `docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/CALL_LOGIC.md`, `docs/INVARIANTS.md`
