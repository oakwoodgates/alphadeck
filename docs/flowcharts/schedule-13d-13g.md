# Schedule 13D and 13G processing flowchart

End-to-end processing of SEC beneficial ownership schedules (`SC 13D`, `SC 13D/A`, `SCHEDULE 13D`,
`SCHEDULE 13D/A`, `SC 13G`, `SC 13G/A`, `SCHEDULE 13G`, `SCHEDULE 13G/A`) from submissions enumeration
through `fact_activist_stake` storage, `activist_stake` detection, call composition, and UI overlays.
The machine runs the ingest leg on the nightly pass, cold-name onboarding, and fast-lane promote; the
operator runs repair and predecessor backfill CLIs; users see results through calls, filings dashboards,
Ticker Lookup, and the Scoreboard drawer. Read this companion alongside the interactive visual flowchart
in [schedule-13d-13g.html](./schedule-13d-13g.html) and the owning docs (`docs/FILINGS.md`,
`docs/DETECTORS.md`, `docs/DATA_SOURCES.md`).

## Code

| Piece | Module and symbols |
|---|---|
| Submissions enumeration (8 form strings) | `backend/ingest/edgar/submissions.py` (`SCHEDULE13_FORMS`, `SCHEDULE13_D_FORMS`, `SCHEDULE13_G_FORMS`, `schedule13_filings`, `form4_doc_url`, `filed_on_or_after`) |
| Ingest leg, CIK lineage, walk memo, skips | `backend/pipeline/ingest_thesis.py` (`_schedule13_leg`, `_filers`), `backend/pipeline/walk_memo.py` (`is_clean`) |
| Cover/header parsing, outbound screen, append write | `backend/ingest/edgar/schedule13.py` (`ingest_schedule13`, `_fetch_identity`, `parse_structured_cover`, `parse_sgml_filed_by`, `parse_sgml_subject_cik`, `existing_schedule13`) |
| Public acceptance clock | `backend/ingest/edgar/form8k.py` (`filing_acceptance`, `filing_index_url`), `backend/ingest/edgar/acceptance.py` (`resolve_public_acceptance`, `listed_is_trusted_rolled`, `cached_header_acceptance`, `public_date`), `backend/db/public_clock.py` |
| Onboarding gate, nightly budget, fast-lane job | `backend/pipeline/onboarding.py` (`HISTORY_LEGS`, `plan_promote`), `backend/pipeline/daily.py` (`_OnboardingBudget`), `backend/workbench/ingest_jobs.py` (`start_ingest_job`) |
| Table schema and append-only trigger | `backend/db/migrations/0039_fact_activist_stake.sql`, `backend/db/migrations/0072_filing_acceptance_dates.sql` |
| Detector, holder screen, exit termination, 13G switch | `backend/signals/activist_stake.py` (`detect`, `score`, `holder_screen`, `_is_misattributed`, `_stake_exited`, `_switch_from_13g`, `_screened_note`, `horizons`) |
| Call assembly, replay Key-1, notifications | `backend/calls/assembler.py`, `backend/replay/key1.py` (`trigger_source`), `backend/notify/__init__.py` |
| Filings dashboards, overlays, mirror export | `backend/dashboards/filings.py` (`rows_from_stakes`), `backend/scoreboard/overlays.py` (`episode_activist_stakes`), `backend/replay/export.py` (`FACT_TABLES`) |
| Operator repair and backfill CLIs | `backend/pipeline/repair_filing_dates.py`, `backend/pipeline/repair_activist_misattribution.py`, `backend/pipeline/backfill_predecessor_filings.py` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Triggers and Enumeration"]
        T1(["Nightly | Onboarding | Fast-lane promote | Backfill"])
        E1["Resolve CIK lineage (_filers; empty CIK -> 0 fetches)"]
        E2[("Submissions JSON submissions/CIK{10}.json (shared cache)")]
        E3["Match 8 form strings (SCHEDULE13_FORMS)"]
        E4{"Onboarding in nightly pass?"}
        E5["Window filed >= filed_since (past cap deferred before leg)"]

        T1 --> E1 --> E2 --> E3 --> E4
        E4 -- "Yes (windowed)" --> E5 --> P0
        E4 -- "No" --> P0
    end

    subgraph S2["2. Identity and Subject Resolution"]
        P0["Load latest stored per accession (existing_schedule13)"]
        D1{"Prior has filer_cik or filer_name?"}
        P_REUSE["Reuse stored identity (0 fetches)"]
        D2{"Document era and form family?"}
        F_XML[("Fetch primary_doc.xml inline (forms/ cache + SEC budget)")]
        F_SGML[("Fetch {accession}.txt SGML inline (forms/ cache + SEC budget)")]
        P_13G["No fetch by design (non-XML 13G stays NULL filer)"]
        D_ERR{"Fetch or parse exception?"}
        P_ERR["Keep row with NULL filer (#9), identity_skipped++, retry next pass"]

        P0 --> D1
        D1 -- "Yes" --> P_REUSE --> D_OUT
        D1 -- "No" --> D2
        D2 -- ".xml (13D or 13G)" --> F_XML --> D_ERR
        D2 -- "Non-XML 13D/13D-A" --> F_SGML --> D_ERR
        D2 -- "Non-XML 13G/13G-A" --> P_13G --> D_OUT
        D_ERR -- "Yes" --> P_ERR --> D_OUT
        D_ERR -- "No" --> D_OUT
    end

    subgraph S3["3. Ingest Screens, Public Clock, and Storage"]
        D_OUT{"13D-family AND subject_cik resolved AND != owner_cik?"}
        DROP_OUT["Drop outbound stake (subject_skipped++, SCHEDULE13_OUTBOUND)"]
        D_CHG{"Matches latest (form, filed, filer_cik, filer_name, pct_owned)?"}
        SKIP_IDEM["Skip write (idempotent)"]
        CLK["Resolve acceptance and valid_from = public_date(accepted, filed)"]
        DB[("Append to fact_activist_stake (DATA tenant, no_update)")]
        REPAIR(["Operator CLIs: repair_filing_dates, misattribution DELETE, pred. backfill"])

        D_OUT -- "Yes" --> DROP_OUT
        D_OUT -- "No (inbound, unresolved #9, or 13G)" --> D_CHG
        D_CHG -- "Yes" --> SKIP_IDEM
        D_CHG -- "No" --> CLK --> DB
        REPAIR -. "repair / backfill" .-> DB
    end

    subgraph S4["4. Read-Time Detection and Screening"]
        D_SW{"activist_stake_enabled? (checked first in detect())"}
        NOOP1["No fire (None; 0 PIT reads)"]
        PIT["Point-in-time as_of read (valid_from <= asof, unbounded horizon)"]
        SPLIT["Partition: 13D -> candidate pool; 13G -> switch pool only"]
        F4_IN[("Subject Form 4 tape (pit.insider_txns, only if affiliate screen ON)")]
        HS{"Holder screen on 13D originals: control (>= pct) or Form 4 officer/dir?"}
        SCREENED["Exclude from firing; keep visible and labeled (WB#2)"]
        CAND["Filter live clean 13D originals (not /A, live, not misattributed, not screened)"]
        EXIT{"If activist_exit_terminates: later same-filer 13D/A with pct < 5.0?"}
        DROP_EX["Exclude exited original (before anchor pick)"]
        D_ANY{"Any live 13D original survives?"}
        NOOP2["No fire (None)"]
        ANCHOR["Pick newest (valid_from, accession) + enrich episode and 13G->13D switch"]

        DB --> D_SW
        D_SW -- "No" --> NOOP1
        D_SW -- "Yes" --> PIT --> SPLIT --> HS
        F4_IN -. "officer/director check" .-> HS
        HS -- "Screened" --> SCREENED -.-> D_ANY
        HS -- "Outside filer" --> CAND --> EXIT
        EXIT -- "Yes" --> DROP_EX -.-> D_ANY
        EXIT -- "No" --> D_ANY
        D_ANY -- "No" --> NOOP2
        D_ANY -- "Yes" --> ANCHOR
        SPLIT -. "13G switch check" .-> ANCHOR
    end

    subgraph S5["5. Signal Event, Call Assembly, and Consumers"]
        SIG(["Emit SignalEvent (ENTRY_TRIGGER, ACTIVIST_STAKE, CORE)"])
        ASM["Call Assembler: Key-1 conviction WARMS; co-located Key-2 breakout ARMS"]
        CALL_OUT["CallCard -> Board, Cockpit, Editions, Scoreboard, Notify, Replay (key1='activist')"]
        DIRECT["Direct tape readers: Filings dashboards (Evidence Ledger, Chain Map, Read-Throughs, Ticker Lookup), Episode Drawers (WB#2), Replay Mirror Export"]

        ANCHOR --> SIG --> ASM --> CALL_OUT
        DB -. "all 13D/G rows" .-> DIRECT
    end
```

## Data extracted

| Source document | Raw field | Stored column (`fact_activist_stake`) | Rules and notes |
|---|---|---|---|
| `submissions/CIK<10>.json` (`filings.recent`) | `form` | `form` | Matched across all 8 form strings in `SCHEDULE13_FORMS` (both classic and structured XML eras). |
| `submissions/CIK<10>.json` | `accessionNumber` | `accession` | Natural identity key with `(tenant_id, security_id)` (`_FACT_IDENTITY`); version unique constraint adds `recorded_at`. Builds `source_ref` EDGAR index URL. |
| `submissions/CIK<10>.json` | `filingDate` | `filed` | Verbatim SEC filing date; fallback for `valid_from` when no trusted acceptance exists. |
| Submissions JSON or cached `*-index-headers.html` | `acceptanceDateTime` or `ACCEPTANCE-DATETIME` | `accepted`, `valid_from` | Stored only when passing `listed_is_trusted_rolled` (06:00-22:00 ET on `filed`, or 17:30-22:00 ET on the prior SEC business day). `valid_from = public_date(accepted, filed)`. |
| `primary_doc.xml` (structured era, post-Dec 2024) | `reportingPersonName` | `filer_name` | First non-empty element by localname across `root.iter()` (lead filer); NULL if absent or fetch/parse fails. |
| `primary_doc.xml` (structured era) | `reportingPersonCIK` (fallback: `cik`) | `filer_cik` | First non-empty element by localname; normalized to 10-digit zero-padded string; NULL if non-numeric or absent. |
| `primary_doc.xml` (structured era) | `percentOfClass` | `pct_owned` | Parsed float (strips `%`); NULL if non-numeric. Evidence plus deterministic input to `_is_misattributed`, `holder_screen`, and `_stake_exited`. |
| `primary_doc.xml` (structured era) | `issuerCIK` | *(ingest screen only)* | First non-empty `issuerCIK` localname; compared against `owner_cik` on 13D-family filings to drop outbound stakes; not stored as a column. |
| `{accession}.txt` SGML header (non-XML 13D only) | `FILED BY` (`COMPANY CONFORMED NAME`, `CENTRAL INDEX KEY`) | `filer_name`, `filer_cik` | Truncated before `SUBJECT COMPANY` so subject fields are never misread as filer. `pct_owned` stays NULL. |
| `{accession}.txt` SGML header (non-XML 13D only) | `SUBJECT COMPANY` (`CENTRAL INDEX KEY`) | *(ingest screen only)* | Truncated before `FILED BY`, `FILER:`, or `REPORTING`; used to drop outbound 13D stakes. |
| Deliberately ignored | `dateOfEvent` | *(never read)* | In-document stake crossing predates public dissemination by up to 10 days; reading it violates invariant #1. |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob |
|---|---|---|---|---|
| Ingest | Onboarding nightly window or defer | Company still onboarding during a nightly pass | Windowed to `filed_since` up to cap; names past cap are deferred before the leg runs (no lock, fetch, or write) | `Settings.onboard_nightly_window_days`, `onboard_nightly_max_names` |
| Ingest | Cached identity reuse | Prior row exists with `filer_cik` or `filer_name` | Reuse stored identity with 0 SEC fetches | None |
| Ingest | Non-XML 13G depth cap | 13G-family with blank or non-`.xml` `primary_doc` | Skip document fetch; store with NULL filer and `pct_owned` | Fixed by design |
| Ingest | Identity fault isolation | Exception inside `_fetch_identity` | Keep row with NULL filer (invariant #9), increment `identity_skipped`, retry next pass | None |
| Ingest | Outbound stake screen | 13D-family AND resolved `subject_cik != owner_cik` | Drop row, increment `subject_skipped` (`SCHEDULE13_OUTBOUND`); unresolved subject kept (invariant #9) | None |
| Ingest | Idempotent append | `(form, filed, filer_cik, filer_name, pct_owned)` matches latest stored version | Append 0 rows; otherwise append new version at DB `now()` (`accepted` excluded from compare surface) | None |
| Detect | Master switch (checked first) | Switch disabled | Detector returns `None` immediately with 0 PIT reads; stored tape and UI remain intact | `CallConfig.activist_stake_enabled` |
| Detect | Form-type fire boundary | 13G-family or `/A` amendment | Never anchors a fire (13G powers switch enrichment; 13D/A rides provenance and exit check) | Fixed (invariant #3) |
| Detect | Holder screen: control | Any row of 13D original has `pct_owned >= activist_control_pct` | Labeled `"control holder"` (wins when both control and insider hold), excluded from firing, kept visible in provenance and drawer (WB#2) | `CallConfig.activist_affiliate_screen`, `activist_control_pct` |
| Detect | Holder screen: insider | `filer_cik` matches subject Form 4 `rpt_owner_cik` with officer/director role within lookback prior (or after, once public) | Labeled `"insider"`, excluded from firing; bare `"10% owner"` is NOT screened; NULL-safe; Form 4 read runs only when screen is on | `CallConfig.activist_insider_lookback_days`, `activist_insider_role_keywords` |
| Detect | Liveness and mis-attribution | Next session past liveness, OR `filer_cik == subject_cik`, OR present `pct_owned < 5.0` | Cannot anchor; NULL fields kept (invariant #9) | `CallConfig.activist_13d_liveness_days` |
| Detect | Exit termination | Later same-filer 13D/A (`valid_from > anchor.valid_from`, `<= asof`) has present `pct_owned < 5.0` | Excludes that original before anchor selection so other activists are not silenced | `CallConfig.activist_exit_terminates` |
| Detect | 13G-to-13D switch | Earliest prior same-filer non-misattributed 13G at least `activist_switch_min_gap_days` earlier | Prepends 13G to provenance and appends `" — ESCALATED from a prior 13G passive stake filed <YYYY-MM-DD>"` to label; never changes fire, grade, or score | `CallConfig.activist_switch_min_gap_days` |

## Trace scenarios

1. **New activist 13D (XML):** `T1 -> E1 -> E2 -> E3 -> E4 (No) -> P0 -> D1 (No) -> D2 (.xml) -> F_XML -> D_ERR (No) -> D_OUT (No) -> D_CHG (No) -> CLK -> DB -> D_SW (Yes) -> PIT -> SPLIT -> HS (Outside) -> CAND -> EXIT (No) -> D_ANY (Yes) -> ANCHOR -> SIG -> ASM -> CALL_OUT`.
2. **13G-to-13D escalation:** Same detection path as above, with `SPLIT` supplying the prior 13G to `ANCHOR` (`_switch_from_13g`) to enrich the label and prepend the 13G to provenance.
3. **Outbound 13D dropped:** `T1 -> ... -> F_XML -> D_ERR (No) -> D_OUT (Yes) -> DROP_OUT` (nothing stored on this security's tape).
4. **Control holder or insider screened:** Stored in `DB`, passes `D_SW -> PIT -> SPLIT`, enters `HS` (using `F4_IN` for officer/director check), routed to `SCREENED -> D_ANY -> NOOP2` when no other activist survives, and rendered grayed and labeled via `DIRECT` (`episode_activist_stakes`, WB#2).
5. **Activist exit via sub-5% 13D/A:** Stored in `DB`, passes `D_SW -> PIT -> SPLIT -> HS -> CAND`, caught by `EXIT (Yes) -> DROP_EX -> D_ANY -> NOOP2` when no other activist remains live.
6. **Non-XML 13G (no fetch):** `D2 (Non-XML 13G) -> P_13G -> D_OUT (No) -> D_CHG (No) -> CLK -> DB -> DIRECT` (stored with NULL filer, never fires, grayed in UI).
7. **Fetch or parse failure:** `F_XML/F_SGML -> D_ERR (Yes) -> P_ERR -> D_OUT (No) -> D_CHG (No) -> CLK -> DB` (stored with NULL filer and retried on the next pass; under `nightly_walk_once`, `WalkMemo` also retries later in the same pass).

## Who can do what

| Entry point or CLI | Who | Enforced by |
|---|---|---|
| Nightly `_schedule13_leg`, onboarding `HISTORY_LEGS`, fast-lane promote background job (`start_ingest_job`) | Machine (cron sidecar, background thread) | `pipeline/daily.py`, `pipeline/onboarding.py`, `db/write_lock.py`, `routers/workbench.py` (`require_user`, daily allowance for plain users) |
| `python -m pipeline.repair_filing_dates` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), cache-only append, stamps `security_change`, writes `data_repair` journal |
| `python -m pipeline.repair_activist_misattribution` | Operator | Dry run by default; `--apply` takes `repair_lock_or_exit` (exit 75 if busy), executes hard `DELETE` on legacy self-filed rows, writes `data_repair` journal |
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
- A filer whose Form 4 rows were collapsed under a co-reporter (`domain/insider_joint_reports.py`) has no Form 4 row under its own CIK for the insider half of `holder_screen`.
- Standard backtest mirrors exported with `identity=False` return `None` from `ReplayPointInTimeData.security_cik()`, disabling the self-filed half of `_is_misattributed` while keeping the sub-5% half (edition mirrors pass `identity=True` for full parity).
- A malformed `filed` string passes `filed_on_or_after` (invariant #9) and then fails `date.fromisoformat` inside `ingest_schedule13`, rolling back the leg into `leg_errors` rather than skipping only that row.

## Related

- Interactive flowchart: [schedule-13d-13g.html](./schedule-13d-13g.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Owning repo docs: `docs/FILINGS.md`, `docs/DETECTORS.md`, `docs/DATA_SOURCES.md`, `docs/INGEST.md`, `docs/CALL_LOGIC.md`, `docs/INVARIANTS.md`
