# Scoreboard and Track Record flowchart

> **Code changed since last check** (verified 2026-12-29). Changed since then: `backend/repositories/thesis_repo.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

How the platform scores itself, traced from the code: which edition a read serves, which rows of the `calls` log count, how the record is cut into arm episodes, how each is scored and flagged, which episodes enter the seven metrics behind the n >= 10 gate, how a user's decisions and overrides ride beside them, and how the Track Record slices the same episodes by market-cap tier. Read this companion beside the interactive chart, [scoreboard.html](./scoreboard.html); the owning docs are `docs/SCOREBOARD.md` and `docs/dashboards/track-record.md`.

In one line: the Scoreboard scores what the platform said, never a recompute; an episode is one company's armed run scored to its own `exit_by` on prices capped at the as-of; only matured, uncensored, clean episodes shape a number, a return metric is read against IWM, and below ten the number is withheld.

Upstream, [record-and-push.md](./record-and-push.md) covers how a `calls` row and a decision row are written. A stored edition, the other source a read can serve, is [editions.md](./editions.md).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [scoreboard.html](./scoreboard.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

How the platform scores itself, computed on every read and never stored. `GET /scoreboard` picks one edition: Edition 0 is the `calls` log (what the platform said), a stored Edition N is a frozen re-run (the `editions` chart). For Edition 0 it drops reconstructed rows always and late rows under the late policy, keeps the final card per thesis-night, and cuts the timeline into arm episodes: one company's contiguous run in `armed_members`. Each episode is scored over its own horizon, from the first close on or after the arm date to the last bar on or before `exit_by`, on prices capped at the as-of. Only matured, uncensored, clean-ingest episodes with a price result feed the seven claim-tied metrics, and each metric reports `insufficient_n` below ten, the Track Record's cutoff. Each metric states its comparison: the three return metrics carry the Track Record's cell against IWM over the same dates, the other four compare the record with itself. The user's decision log rides beside the episodes it answered. The Track Record dashboard reads the same episodes and slices what the tape did after each arm by market-cap tier at the event, at 5, 10, 20 and 60 sessions and `exit_by`, against IWM and SPY, with n and how often it held; a cell under ten is too small to read. Neither read computes a null baseline: the random-draw nulls belong to the backtest.

- `ScoreboardResponse`: one `ThesisRecord` per thesis (archived included by default) with its scored episodes, their flags, evidence and the user's operator slot, the off-record spans, and a summary: counts, the seven metrics with n and `insufficient_n`, the banner, the maturity countdown, the reconstructed and late nights, the record's freshness and the edition served.
- `GET /dashboards/track-record`: one row per episode with its cap and liquidity at the event and both entry rules' horizon spans, the left-out counts, and the opening table (next-session entry, excess over IWM, by cap tier, unpinned, then pooled last).
- Nothing is written: no table, no cache row of record, no model call.
- What counts (Edition 0): The final card per thesis-night, never a reconstructed row, and never a late row while the late policy excludes them (the default)
- The horizon: Each episode's own `[arm_date, exit_by]`: entry is the first close on or after the arm date, exit the last bar inside the window
- Enters a metric: Matured (`exit_by <= asof`), not `censored_start`, not `ingest_flagged`, with a price result; `insufficient_n` below 10
- Track Record cell: Tier at the event, 5/10/20/60 sessions or `exit_by`, excess over IWM or SPY on the same two dates, hit = above zero; n < 10 prints n only
- Invariants: #1 No lookahead, #4 Deferential on the thesis, #6 Explainability, #7 Inverse loudness, #12 Two tenant scopes

## Path

- **1. Which Edition a Read Serves** (app/routers/scoreboard.py::get_scoreboard · _resolve_edition · _default_edition)
  - `IN_READ` A Scoreboard Read at an As-Of: Any signed-in user reads their own workspace's Scoreboard as of a date; the as-of caps both the record and the prices.
  - `D_EDITION` Which Edition?: Omitted: the default, which is `Settings.scoreboard_default_edition` when set (0 pins the record; an unpublished N falls back), else the newest published edition, else Edition 0. `edition=0` is the record.
  - `NOTFOUND` Edition N Not Found: Only an explicit number fails, with "edition N not found".
  - `REC_SRC` RecordSource: Edition 0 scores what the platform actually said: the cards in the `calls` log.
  - `ED_SRC` EditionSource: A stored edition is read from its own pages, never a `calls` row, by the same scoring code.
- **2. Which Rows Count** (scoreboard/record.py::scoreboard_records · calls_repo.latest_records_for_theses · scoreboard/late.py)
  - `CALLS` The calls Log: The nightly appends a row per thesis per recorded night (more when a same-night re-run changed the card), with `ingest_fresh`, `ingest_errors`, `config_hash`, `code_sha` and `run_kind` beside the card.
  - `D_RECON` Reconstructed Row?: A row the backfill reconstructed on the public clock is a recompute, not what the platform said: it is dropped before the per-night pick, so it never arms, de-arms or stamps a flag.
  - `RECON_SKIP` summary.reconstructed_nights: Each night with nothing honest is named once in a quiet banner line, scoped to the workspace and capped at the as-of.
  - `D_LATE` Late Row, and Late Rows Excluded?: A non-reconstructed row recorded at or after its night's on-time window closed may have read a filing that night could not.
  - `LATE_SKIP` summary.late_nights: Every thesis-night holding a late row is listed under both readings, with the on-time row the policy scores or none.
  - `WINNER` The Final Card per Thesis-Night: For every thesis in the workspace, one query returns the highest-`seq` surviving row per night up to the as-of, with its card, ingest stamp and run identity from that same row.
  - `PAGES` edition_call: An edition's pages, one per thesis-night by the table's key, so there is nothing to dedup and no filter to apply.
- **3. Arm Episodes and Their Flags** (replay/episodes.py::derive_episodes · scoreboard/provenance.py · record._assemble_thesis_record)
  - `EPIS` Arm Episodes: One company's contiguous run in `armed_members`, keyed (thesis, company, arm date), with the verdict, grades, `exit_by` and `arm_until` captured on the arm card.
  - `TRIG` Why It Armed, and What Followed: The company's own fired triggers on the arm card, the member's risk signals over the run (deduped by kind and date), the verdict and grade changes between armed nights, and for a `dearmed_other` close the reason read off the de-arm card.
  - `PROV` Ingest Provenance Flags: Flagged when the arm-night row says a partial ingest, the arm falls in the July 2026 EDGAR freeze window, or a Form 4 the arm cited became public more than 7 days after its event date.
  - `D_CENSOR` Arm Date Unknowable?: Edition 0: an episode already armed on the thesis's first scored card began before the record did, so its arm date is unknowable.
  - `CENSORED` Censored Start: A flag, not a detour: the episode is still scored like any other and only the eligibility gate leaves it out.
- **4. Forward Returns** (replay/scoring.py::score_episode · scoreboard/prices.py::PgRealizedPrices · record.inked_outcome)
  - `D_INK` An Inked Score Applies?: An edition freezes a final score once: a `matured` ink applies once `exit_by <= asof`, a `running_at_close` ink from the night its edition closed.
  - `INKED` The Edition's Inked Outcome: A later price correction never moves an inked score.
  - `PRICES` PgRealizedPrices: One shared reader per request: the latest version of each bar recorded by `known_at` (now, by default), no bar after the as-of, null closes and NYSE closures skipped.
  - `SCORE` score_episode over [arm_date, exit_by]: `forward_return` is the window's last close over the entry close.
  - `INSUFF` insufficient_prices: The episode stays on the ledger with no return, worded as awaiting a bar or as a window with none; it never enters a metric.
  - `STATUS` ScoredEpisode: The episode, its outcome (inked or on read) and its flags, plus the evidence and the operator slot.
- **5. Eligibility, Metrics and the n >= 10 Gate** (scoreboard/assemble.py::assemble_scoreboard · replay/metrics.py::compute_metrics · scoreboard/comparison.py · MIN_N)
  - `D_ELIG` Matured, Uncensored, Clean?: Only an episode whose own `exit_by` has passed can shape a number, so a running return never drifts inside a metric before its deadline.
  - `LEDGER` Not Yet Matured, Censored or Flagged: These rows still carry their running return and badges.
  - `WITHHELD` Withheld-Arm Counterfactual: For a thesis with one member, the move over each warming-with-conviction run the gate withheld: first close on or after its start to the last close through its end.
  - `METRICS` compute_metrics: Arm-timing forward return; early-vs-armed delta (warm return minus arm return); grade calibration (core median vs flip median); name-selection lift (headline vs the rest of the basket); `false_arm_rate` (its summary gives the adverse count, the total and the rate; a return at or below zero is adverse; Managing closes left out); withheld-arm; exit-by vs rollover.
  - `NONULL` No Null Baseline: Neither the Scoreboard nor the Track Record draws a null: the timing null (random entry sessions) and the name-selection null (random other members) run only in a backtest pass, which is never pooled with the record.
  - `SUMMARY` ScoreboardSummary: The banner names when the record began and how many episodes are eligible. `next_maturity`, `n_maturing_30d` and `projected_min_n_date` turn an empty gate into a countdown, a projection over recorded episodes, never a promise.
  - `D_GATE` n Below MIN_N?: Every metric carries its `n` and `insufficient_n`; below ten the page withholds the number.
  - `INSUFF_N` An Instrument, Not a Claim: The metric still ships with its n and summary on the wire.
  - `SHOWN` The Metric, With Its n and Comparison: Shown with the claim it tests, its n and its detail rows, and a line saying what it is compared against: for a return metric the IWM cell's median excess and how many beat IWM (n only when that cell is under ten), else the relative text.
- **6. The User's Decisions and Overrides** (scoreboard/decisions.py::spans_and_passes · attach_operator_track · _priced)
  - `DLOG` operator_decision: Each row carries the action, `decision_date`, company (or none for the thesis), shares, price, reason, `voids`, and the stance frozen at logging: the recorded state and verdict of the call that stood for its date (the newest row for a decision dated today, else the newest one for a night before `decision_date`, as recorded by the end of that date), never the live card.
  - `SPANS` Spans and Passes: Voided rows are left out of all math and counted; rows dated after the as-of are ignored.
  - `VOID` Voided or After the As-Of: A voided row stays in the log and grays on the page; it is counted in `n_voided` and never priced or matched.
  - `D_MATCH` Take Inside an Episode on the Same Company?: The earliest take whose date falls in an episode's window on the same company fills that episode's operator slot.
  - `TOOK` The User Took the Arm: The episode's slot names the decision, its date and reason and the user's own return beside the record's.
  - `OFFREC` A Take That Answered No Arm: The span rides `operator_spans` with the stance frozen on its take row.
  - `D_PASS` Pass Inside an Episode, Slot Still Empty?: Passes are matched once every take is placed: a pass dated inside an episode's window (arm date to de-arm, or the as-of) fills the slot only when no take did.
  - `PASSED` The User Passed: No price for the user's side: the pass reads against what the tape did over the episode.
  - `UNANSWERED` No Decision Logged: An episode no take or pass answered keeps an empty slot: visible, never filled in.
- **7. Track Record by Cap Tier** (dashboards/track_record.py · app/routers/dashboards/track_record.py · domain/market_cap.py)
  - `TR_IN` Track Record by Cap Tier: Reads the Scoreboard's own episodes (`scoreboard_records`, archived cards included) for the same resolved edition and late policy, then each company's bars, share counts, splits and price flags and the IWM and SPY bars, on the public clock for a past as-of.
  - `D_LEFTOUT` Left Out of Every Cell?: In order: a flagged price history; a stopped feed on a company still trading (or off every live card); a censored start; an ingest flag.
  - `TR_OUT` Left-Out Row: The row keeps its identity and the reader's own words for why; the counts line names each reason once.
  - `TR_CAP` Cap Tier and Liquidity: The last close strictly before the arm date, put back to the price as traded, times the share count public before it (the Workbench's, else the filing cover's).
  - `TR_SPAN` Spans per Entry Rule: Entry is the next session's close (default) or the arm night's (the Scoreboard's).
  - `TR_CELL` n, Held, Hit Rate, Median, Quartiles: Rows run nano to large, then unpinned, then pooled last, never first.
  - `RECSTART` Where This Workspace's Record Starts: The first night the caller's workspace holds an honest (non-reconstructed) call, or null before its first nightly call.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Edition served | Omitted: the override setting, else the newest published in the current generation, else 0; explicit N must exist | Edition 0, Edition N, or 404 | `D_EDITION` |
| Reconstructed | calls.reconstructed | Never scored; reconstructed_nights lists all-reconstructed nights | `D_RECON` |
| Late | Recorded at or after the next weekday's 06:00 ET EDGAR open, not reconstructed | Set aside under the policy; late_nights lists every one | `D_LATE` |
| Censored start | Armed on the first scored card (Edition 0) or on an estimated join night (edition) | Scored, ledger only | `D_CENSOR` |
| Ingest flagged | Partial ingest on the arm row, arm in FREEZE_WINDOW, or a cited Form 4 disclosed > THAW_LAG_DAYS late | Badge; ledger only | `PROV` |
| Ink | Edition only: matured ink once exit_by <= asof; running_at_close from its night | Frozen outcome, else score on read | `D_INK` |
| Eligible | matured and not censored_start and not ingest_flagged, with a price result | Into the seven metrics | `D_ELIG` |
| The n >= 10 gate | n < MIN_N; calibration needs MIN_N in core and in flip | insufficient_n: number withheld | `D_GATE` |
| Operator slot | Earliest take inside an episode's window on the same company; else a pass inside it (thesis-level pass: the headline) | took / passed / null; else an off-record span | `D_MATCH` |
| Override | Off-record span whose take stance was neither armed nor managing | override true; counted in n_overrides | `OFFREC` |
| Left out | Flagged price; stopped feed on a trading company; censored; ingest flag | Counted, not in any cell | `D_LEFTOUT` |
| Cell readable | n >= 10 | Hit rate, median, quartiles; else n only | `TR_CELL` |

## Scenarios

1. A clean arm matures on the record: `IN_READ -> D_EDITION [Edition 0] -> REC_SRC -> CALLS -> D_RECON [honest] -> D_LATE [kept] -> WINNER [ascending snapshots] -> EPIS [Edition 0] -> PROV -> D_CENSOR [not censored (a censored episode is scored too)] -> D_INK [score on read] -> SCORE -> STATUS -> D_ELIG [eligible] -> METRICS -> D_GATE [n < 10] -> INSUFF_N`
2. A night recorded only after the host woke: `IN_READ -> D_EDITION [Edition 0] -> REC_SRC -> CALLS -> D_RECON [honest] -> D_LATE [yes] -> LATE_SKIP`
3. Reading a stored edition with an inked score: `IN_READ -> D_EDITION [Edition N] -> ED_SRC -> PAGES -> EPIS -> D_CENSOR [not censored (a censored episode is scored too)] -> D_INK [inked] -> INKED -> STATUS -> D_ELIG [eligible] -> METRICS`
4. Already armed on the record's first card: `EPIS -> D_CENSOR [yes] -> CENSORED [censored_start] -> D_ELIG [no] -> LEDGER`
5. The user took an armed company: `DLOG -> SPANS [takes] -> D_MATCH [yes] -> TOOK`
6. An early entry on a Warming card: `DLOG -> SPANS [takes] -> D_MATCH [no] -> OFFREC`
7. A micro-cap arm in the Track Record: `TR_IN -> D_LEFTOUT [counted] -> TR_CAP -> TR_SPAN -> TR_CELL`
8. A link to an edition the workspace does not hold: `IN_READ -> D_EDITION [no such N] -> NOTFOUND`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Routes, edition resolution, freshness | `backend/app/routers/scoreboard.py` | `get_scoreboard, read_scoreboard, _resolve_edition, _default_edition, get_scoreboard_editions, get_price_window` | `D_EDITION` |
| Where a workspace's record starts | `backend/app/routers/record.py` | `get_record_start` | `RECSTART` |
| The record read and the two sources | `backend/scoreboard/record.py` | `RecordSource, EditionSource, scoreboard_records, derive_thesis_record, inked_outcome, edition_join, SCOREBOARD_RECORD_DROP_CARD_KEYS` | `WINNER` |
| Winning rows, stamps, record edges | `backend/repositories/calls_repo.py` | `latest_records_for_theses, risk_signals_for_calls, call_stamps, reconstructed_asofs, record_start, record_first, record_edge` | `WINNER` |
| The late-row reading | `backend/scoreboard/late.py, backend/pipeline/night_coverage.py` | `resolve_exclude_late, late_call_ids_by_thesis, late_nights, judge_late_nights, is_late` | `D_LATE` |
| Episodes | `backend/replay/episodes.py` | `derive_episodes, _close_reason, _warm_date` | `EPIS` |
| Provenance flags and the run-identity caption | `backend/scoreboard/provenance.py` | `derive_episode_provenance, thaw_lags, run_identity_note, FREEZE_WINDOW, THAW_LAG_DAYS` | `PROV` |
| Scoring and realized prices | `backend/replay/scoring.py, backend/scoreboard/prices.py` | `score_episode, PgRealizedPrices, market_tape_edge` | `SCORE` |
| Eligibility, banner, countdown | `backend/scoreboard/assemble.py` | `assemble_scoreboard, _censor_leading_warming` | `D_ELIG` |
| The metric set and the gate | `backend/replay/metrics.py` | `compute_metrics, MetricResult, scored_outcomes, judged_outcomes, _withheld_arm, _calibration, _false_arm, _name_selection` | `METRICS` |
| Each metric's comparison | `backend/scoreboard/comparison.py` | `COMPARISON, comparisons, read_iwm, vs_iwm` | `SHOWN` |
| The operator track | `backend/scoreboard/decisions.py` | `spans_and_passes, attach_operator_track, _priced` | `D_MATCH` |
| Edition pages and ink reads | `backend/repositories/editions_repo.py` | `newest, get_by_number, pages_for_theses, outcomes_by_thesis, entries_by_thesis` | `PAGES` |
| Track Record compute | `backend/dashboards/track_record.py` | `SESSION_HORIZONS, BENCHMARKS, entry_index, session_span, exit_by_span, event_cap, event_adv, liquidity_band, left_out_of, table_rows` | `TR_CELL` |
| The comparison cell both pages share | `backend/scoreboard/cells.py` | `MIN_N, Benchmarks, cell_stats, excess, quantile` | `TR_CELL` |
| Track Record route | `backend/app/routers/dashboards/track_record.py` | `track_record, read_record` | `TR_IN` |
| The cap bands | `backend/domain/market_cap.py` | `CapTier, cap_tier` | `TR_CAP` |
| The backtest's null draws (not this read) | `backend/backtest/nulls.py` | `draw_nulls` | `NONULL` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| `GET /scoreboard`, `GET /scoreboard/price-window` | Anyone signed in, own workspace | `require_user`, `get_workspace`; a thesis in another workspace is a 404 |
| `GET /record/start` | Anyone signed in, own workspace | `get_workspace` |
| `GET /dashboards/track-record` | Anyone signed in, own workspace | `get_workspace`; the Scoreboard's edition resolver |
| `python -m scoreboard.run` | Operator or developer; reads every workspace, writes nothing | None: a host run with no `DATABASE_URL` reads production |

## Settings

| Setting | Owner | Read by |
|---|---|---|
| `ALPHADECK_SCOREBOARD_EXCLUDE_LATE` (`Settings.scoreboard_exclude_late`) | Operator, env; compose passes it to the backend and the cron | `resolve_exclude_late` |
| `ALPHADECK_SCOREBOARD_DEFAULT_EDITION` (`Settings.scoreboard_default_edition`) | Operator, env; compose passes it to the backend | `_default_edition` |
| `ALPHADECK_CRON_AT` (`Settings.cron_run_at`) | Operator, compose env | The freshness line's expected night |
| `Settings.tape_stale_days` | Operator, env | The Track Record's path-ended test |
| `MIN_N`, `THAW_LAG_DAYS`, `FREEZE_WINDOW`, `SESSION_HORIZONS`, the cap bands | Code, by PR | The gates, flags, horizons and tiers above |

## Known limits

- Neither read computes a null baseline: the Scoreboard compares its return metrics against IWM only, the Track Record against IWM and SPY, and the random-draw nulls exist only in a backtest.
- The withheld-arm metric's warming-run timelines are not provenance-filtered.
- A take with no company never fills an episode's slot: it always rides off-record, unpriced.
- `n_overrides` counts only off-record spans; a take inside an armed window is never an override, whatever stance its row carries.
- Edition 0's descriptor dates its first night with `calls_repo.record_first`, which counts reconstructed rows, while `GET /record/start` and the banner's `record_began` count honest rows only.
- A night recorded only late reads as a gap here and as covered on the Admin page, by design.

## Acceptance questions

1. A thesis-night holds an on-time row and a late re-run row with a different card. Which one is scored by default?
2. An episode armed three weeks ago is still armed and its `exit_by` is next week. Does its return enter `false_arm_rate`?
3. Four eligible episodes have matured. What does the page show for the arm-timing metric?
4. A user logs a take on a Warming card and no episode covers that date. How is it scored?
5. A request names no edition and the workspace has published Edition 2. Which source is read?
6. What does a Track Record cell compare a micro-cap arm's 20-session return against?

## Related

- Interactive flowchart: [scoreboard.html](./scoreboard.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Upstream: [record-and-push.md](./record-and-push.md) (the `calls` log and the decision log)
- A stored edition: [editions.md](./editions.md)
- Owning repo docs: `docs/SCOREBOARD.md`, `docs/dashboards/track-record.md`, `docs/REPLAY.md`, `docs/BACKTEST.md`, `docs/INVARIANTS.md`
