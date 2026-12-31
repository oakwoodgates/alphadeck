# Volume breakout to call flowchart

> **Code changed since last check** (verified 2026-12-30). Changed since then: `backend/calls/assembler.py`, `backend/signals/common.py`, `backend/signals/laggard.py`, `backend/signals/volume_breakout.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

How a volume breakout on one basket member becomes a call, traced from the code: the settled end-of-day bars a detector reads, the three detectors that supply the confirmation key, the convictions it needs on the same name, the risks that withhold or de-arm it, the member call and the card it rolls into, and the record and the push. Read this companion beside the interactive chart, [breakout-to-call.html](./breakout-to-call.html); the owning docs are `docs/CALL_LOGIC.md` and `docs/DETECTORS.md`.

In one line: a breakout is Key 2. It arms a member only when a live Key 1 sits on the same security, no grade-blind risk scoring 0.7 or more sits on it, and no breakdown matching its entry grade has cancelled the breakout. The entry grade is the weaker of the two keys; the verdict follows it and the conviction's window; the card is Armed when any member is actionable; only a move into Armed, or an armed upgrade, pushes loudly.

Upstream, [price-data.md](./price-data.md) covers how the bars are fetched, adjusted and stored; this chart starts where a detector reads them. The filing legs that feed Key 1 and the risks have their own charts: [form-4-and-4a.md](./form-4-and-4a.md), [schedule-13d-13g.md](./schedule-13d-13g.md), [form-8k.md](./form-8k.md) and [companyfacts-xbrl.md](./companyfacts-xbrl.md).

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [breakout-to-call.html](./breakout-to-call.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

How a volume breakout on one basket member becomes (or does not become) an Armed call. The 8-day `volume_breakout` detector, the 52-week `breakout_52w` detector and the `laggard` rotation are the three producers of Key 2 (confirmation; kinds `technical_breakout` and `laggard`). A breakout alone never arms: the assembler arms a member only when a live Key 1 (conviction: an insider cluster, a catalyst, revenue re-acceleration, a 13D, or the card's theme conviction) sits on the same security, no severe grade-blind risk withholds it and no grade-matched breakdown has de-armed it. Member calls roll up into the card's state (Incubating, Warming, Armed, Managing), its grades, verdict, clocks and watch tier; the nightly pass records the card once per night (again on a re-run only when it changed) and pushes loudly only on a move into Armed or an armed upgrade. Every number on the path comes from deterministic code over stored bars and filings, and every fired event carries its inputs in its provenance.

- `CallCard` (state, verdict, conviction / confirmation / entry grade, `exit_by`, `arm_until`, `confidence`, `armed_members`, `watch_members`, `risk_withheld_members`, `missing`, `counter_case`), recomputed on every read by `pipeline.core.assemble_from_pit`.
- The `calls` log of record: the nightly pass appends one row per as-of; a re-run of the same as-of appends only when the card differs in substance (`calls_repo.record_if_changed`).
- Pushes: a `TransitionEvent` on a state or verdict move, a newly armed name on an Armed card or an Armed first call (loud only for `armed` and `upgrade`), and one quiet pass-end digest of names newly armed that no loud push listed and of names no longer armed that no push named.
- Key 2 producers: `volume_breakout` (core or flip, 10-day window), `breakout_52w` (core, 45-day window), `laggard` (flip, 15-day window from the leader's breakout)
- Key 1 producers: `insider_conviction`, `catalyst_conviction` (platform catalysts and the card's own counting entries), `revenue_acceleration`, `activist_stake`, `corporate_catalyst` (off by default), the `theme_conviction` broadcast
- What withholds or de-arms: A grade-blind risk scoring at or above `risk_block_severity` (0.7) withholds; a `breakdown_core` / `breakdown_flip` whose `dearm_grade` matches the member's entry grade cancels the confirmations dated before it, and a member with none left is de-armed
- Loudness: Into Armed or an armed -> armed upgrade: loud push. Anything else: logged or a quiet push; a card leaving Armed is never pushed, only a digest line
- Invariants: #1 No lookahead, #3 Deterministic triggers, #4 Timing, not thesis, #6 Explainability, #7 Inverse loudness, #8 Dilution computed once, #13 Pure assembler, #14 Behavior keys on the property

## Path

- **1. Settled Bars on the Public Clock** (signals/base.py::PointInTimeData · db/public_clock.py · signals/split_hold.py)
  - `IN_BARS` Settled EOD Bars per Voting Member: Every price-path detector reads one member's end-of-day bars (`d`, `close`, `high`, `low`, `volume`) through the point-in-time view, trimmed to its own lookback in calendar days.
  - `D_HOLD` Unlisted Split-Shaped Step?: A vendor can serve a post-split bar on the new scale while the history is on the old one, so a reverse split reads as a huge breakout.
  - `HELD` Price Triggers Read Pre-Step Bars: On a held member every detector that declares `price_trigger` (the 8-day and 52-week breakouts, both breakdowns) and the laggard read only the bars before the step.
- **2. Key 2: the Breakout and Its Siblings** (signals/volume_breakout.py · signals/breakout_52w.py · signals/laggard.py)
  - `VB_SCAN` A Live Bar Breaks Out?: Walks the bars newest first while each bar's 10-day window is still live, and stops at the first bar whose close beats the highest of the 8 closes before it and is up at least 8% over the last 10 bars.
  - `VB_NONE` No Breakout Tonight: No `technical_breakout` event for this member from the 8-day detector.
  - `B52` 52-Week Closing High on Volume: A structural confirmation: the newest live bar that closes above the highest of the 252 closes before it, with volume at least 1.5 times the mean of the 50 bars before it.
  - `VB_GRADE` Volume-Backed and a Strong Close?: Volume grades the confirmation. `vol_ratio` = the breakout bar's volume over the mean volume of the 8 base bars (volumeless bars dropped).
  - `LAG` Rotation: a Lagging Co-Member: Runs after the per-member loop.
  - `VB_CORE` Volume-Backed Breakout: A fired entry trigger dated at the breakout bar, `alpha_liveness_days` 10 (calendar).
  - `VB_FLIP` Momentum-Only or Weak-Close Breakout: The same event shape graded flip: still a confirmation that arms, but the member's entry grade becomes flip, so the call is a starter or flip-only with setup strength capped at 0.55 and a caveat in the counter-case that says why it is flip.
- **3. Key 1: the Conviction a Breakout Needs** (signals/insider_conviction.py · catalyst_conviction.py · revenue_acceleration.py · activist_stake.py · theme_conviction.py)
  - `K1` Own Convictions on the Member: The first key.
  - `THEME` The Card's Theme Conviction, Broadcast: After the per-member loop, the card's live whole-card catalyst entry is broadcast as a flip `theme_conviction` onto each voting member that has a live core confirmation and no live own conviction.
- **4. Risks That Withhold or De-arm** (signals/dilution_clock.py · corporate_risk.py · insider_sell.py · share_creep.py · breakdown.py)
  - `BREAKDOWN` Breakdowns: Core and Flip: Two price-path risks that carry the grade of entry they de-arm.
  - `RISK_GB` Risks That Can Withhold at Any Grade: Every other risk signal is grade-blind.
- **5. Two-Key Composition, per Member** (calls/assembler.py::assemble_call · _member_call · _standing_triggers)
  - `D_LIVE` Entry Trigger Still Live?: The assembler keeps a fired entry trigger only while the first market session after tonight is on or before its window end, because the call is recorded after the close and nobody can act before that session.
  - `LAPSED` Window Over: Trigger Drops: A breakout older than its window no longer turns Key 2 and leaves `triggers_fired`.
  - `D_COLOC` Conviction and Confirmation Co-Located?: A member can arm only when a live Key 1 and a live Key 2 sit on the same security (`arming_requires_confirmation`, on).
  - `WATCH` Warming Input; Watch Tier if Key 2 Only: A member with a breakout and no conviction joins the watch tier: its grades and clocks, no verdict and no setup strength.
  - `D_VETO` A Severe Risk on This Member?: A grade-blind risk at or above `risk_block_severity` on the member withholds it, at any grade.
  - `WITHHELD` Keys In, Entry Withheld: The member is left out of `armed_members` and out of the watch tier, and is listed in `risk_withheld_members` with its reason.
  - `D_DEARM` A Breakdown Matching the Entry Grade?: A breakdown counts against a member only when its `dearm_grade` equals the member's entry grade (the weaker of its two keys).
  - `DEARMED` Signal No Longer Valid: The member leaves the armed menu.
  - `MEMBER_ARM` Member Call: Grades, Verdict, Clocks: Conviction grade and confirmation grade are each the highest live trigger of that key that stands (a confirmation a breakdown cancelled is left out); the entry grade is the weaker of the two.
- **6. Card State, Record and Push** (calls/assembler.py::_state · repositories/calls_repo.py · pipeline/push_policy.py · notify/policy.py)
  - `D_STATE` Managing, Armed, Warming or Incubating?: Checked in order: an open position as of tonight -> Managing; some member actionable -> Armed; at least one live entry trigger anywhere -> Warming; else Incubating.
  - `CARD_WARM` Warming or Incubating Card: Warming: `not_yet`, or `flip_only` for a short-window flip conviction.
  - `CARD_ARMED` Armed: Headline plus Menu: The card carries the headline member's grades, verdict, clocks and setup strength, the ranked armed menu, the watch tier, the members a risk withholds, the counter-case (a caveat saying why first when Key 2 is flip) and every live trigger with its provenance.
  - `MANAGING` Managing: An open position overrides the triggers.
  - `RECORD` Nightly Record if Changed: The nightly pass assembles the card without writing, then appends it to `calls` when no row exists for that as-of yet, or when it differs in substance from that as-of's row (a re-run).
  - `NOTIFY` Loud Only for a Real Arm: A state or verdict move against the prior record, a name newly armed on a card Armed on both, or an Armed first call builds a `TransitionEvent`, sent only after the record commits.
  - `SCREEN` Board, Decision Queue, Member Rows: The Board and the Decision Queue read the recomputed card: the headline member with a `+N` count, the armed menu, the watch tier and the two display flags, which only an armed member can carry.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| 8-day breakout fires | Newest live bar with close > max(prior 8 closes) and 10-bar return >= 0.08; at least 11 bars | `technical_breakout` dated at that bar | `VB_SCAN` |
| Breakout grade | `vol_ratio >= 1.5` and not (`close_strength < 0.70` with grade-down on) | core, else flip | `VB_GRADE` |
| Follow-through score cut | Weak close; next close at or below the base high | Score multiplier minus 0.30 and minus 0.35, floored at 0; grade unchanged | `VB_GRADE` |
| 52-week breakout | Close > max(prior 252 closes), more than 245 bars, RVOL >= 1.5 over 50 bars | core `technical_breakout`, 45 days | `B52` |
| Laggard | A fired `technical_breakout` on another member; last price on the session most members share; 30-bar return < median - 0.15; close >= 200-day SMA | flip `laggard`, 15 days from the leader's breakout | `LAG` |
| Live filter | `next_scheduled_day(asof) <= fire date + alpha_liveness_days` | Kept in `live_entry`, else dropped | `D_LIVE` |
| Co-location | Live conviction and live confirmation on the same security | Member in the arming pool; else one key only | `D_COLOC` |
| Risk veto | Grade-blind risk on the member with score >= 0.7 | Member withheld and listed in `risk_withheld_members`; a `missing[]` line when no member can arm | `D_VETO` |
| De-arm | Breakdown score >= 0.7, `dearm_grade` == member entry grade, and no confirmation of the member dated on or after it; each cancelled confirmation is dropped and the entry grade read again from what stands | Member de-armed; de-arm expression | `D_DEARM` |
| Verdict | Entry grade and whether any conviction window >= 90 days | `flip_only`, `starter_entry` or `core_entry` | `MEMBER_ARM` |
| Setup strength caps | One trigger kind; entry grade flip | Capped at 0.80; capped at 0.55; minus 0.10 x each risk kind's top score | `MEMBER_ARM` |
| State order | Open position; any member actionable; >= 1 live entry trigger | Managing, Armed, Warming, else Incubating | `D_STATE` |
| Loudness | Into Armed or an Armed first call; armed -> armed with grade or name count up and nothing down | Loud `armed` / `upgrade`; other armed moves quiet; non-armed targets record-only | `NOTIFY` |

## Scenarios

1. Volume breaks out, no first key: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [vol >= 1.5x, strong close] -> VB_CORE -> D_LIVE [live] -> D_COLOC [one key] -> WATCH -> D_STATE [none actionable] -> CARD_WARM -> RECORD`
2. First key three weeks ago, breakout tonight: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [vol >= 1.5x, strong close] -> VB_CORE -> K1 -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [clear] -> D_DEARM [no matching break] -> MEMBER_ARM -> D_STATE [a member actionable] -> CARD_ARMED [read path] -> RECORD [an event] -> NOTIFY -> SCREEN`
3. Breakout fires but the risk veto holds: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [vol >= 1.5x, strong close] -> VB_CORE -> K1 -> D_LIVE [live] -> D_COLOC [both keys, same name] -> RISK_GB [score >= 0.7?] -> D_VETO [withhold] -> WITHHELD -> D_STATE [none actionable] -> CARD_WARM -> RECORD`
4. An armed name breaks down: `IN_BARS [same bars] -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [momentum-only or weak close] -> VB_FLIP -> K1 -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [clear] -> BREAKDOWN [dearm_grade] -> D_DEARM [de-arm] -> DEARMED -> D_STATE [none actionable] -> CARD_WARM -> RECORD`
5. Core conviction, momentum-only breakout: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [momentum-only or weak close] -> VB_FLIP -> K1 -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [clear] -> D_DEARM [no matching break] -> MEMBER_ARM -> D_STATE [a member actionable] -> CARD_ARMED -> RECORD [an event] -> NOTIFY`
6. A laggard with its own conviction: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [momentum-only or weak close] -> VB_FLIP [any breakout leads] -> LAG -> K1 -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [clear] -> D_DEARM [no matching break] -> MEMBER_ARM -> D_STATE [a member actionable] -> CARD_ARMED -> RECORD [an event] -> NOTIFY`
7. A split-shaped jump is held: `IN_BARS -> D_HOLD [held] -> HELD [pre-step bars] -> VB_SCAN [no] -> VB_NONE`
8. A breakout ages out: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [momentum-only or weak close] -> VB_FLIP -> D_LIVE [window over] -> LAPSED`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Point-in-time bar read and public clock | `backend/signals/base.py, db/public_clock.py` | `PointInTimeData, price_history, PUBLIC_TIME` | `IN_BARS` |
| Split-night hold | `backend/signals/split_hold.py, domain/split_hold.py` | `find_holds, HeldPriceView, notes, STEP_MIN, HOLD_SESSIONS` | `D_HOLD` |
| The 8-day volume breakout | `backend/signals/volume_breakout.py` | `score, detect, _score, _close_strength, _next_bar_held, _follow_factor` | `VB_SCAN` |
| Window arithmetic shared by every key | `backend/signals/common.py` | `window_end, entry_signal_is_live, BarWindow, breakout_window, breakout_52w_window, laggard_window` | `D_LIVE` |
| 52-week breakout and laggard | `backend/signals/breakout_52w.py, laggard.py` | `score, _rvol, detect` | `B52` |
| Key 1 producers and the theme broadcast | `backend/signals/insider_conviction.py, catalyst_conviction.py, revenue_acceleration.py, activist_stake.py, theme_conviction.py` | `score, detect, broadcast, detect_fact` | `K1` |
| Risks: dilution, 8-K, insider sell, share creep, breakdowns | `backend/signals/dilution_clock.py, corporate_risk.py, insider_sell.py, share_creep.py, breakdown.py` | `overhang_pct, core_score, flip_score, detect` | `RISK_GB` |
| Pipeline order: detectors, theme, laggard, assemble | `backend/pipeline/core.py, call_for_thesis.py` | `assemble_from_pit, call_for_thesis, load_call_inputs` | `IN_BARS` |
| Two-key composition, veto, de-arm, verdict, clocks | `backend/calls/assembler.py, grading.py, confidence.py` | `assemble_call, _member_call, _standing_triggers, rank_members, _state, _verdict, _expression, call_grade, weaker_grade, confidence` | `D_COLOC` |
| Dials | `backend/domain/config.py` | `CallConfig, DEFAULT_CONFIG` | `VB_GRADE` |
| Record and push | `backend/repositories/calls_repo.py, pipeline/push_policy.py, notify/policy.py` | `record_if_changed, transition_event, digest_entry, send_digest, classify, LOUD_KINDS` | `NOTIFY` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| Detectors and the assembler (every card read, the nightly, replay, editions, backtest) | Machine | `pipeline.core.assemble_from_pit`; no person or model sets a trigger, grade or state |
| The nightly record and push | Machine (cron sidecar on prod only) | `pipeline.daily`; `calls_repo.record_if_changed`; `notify.policy` |
| A counting catalyst entry (Key 1 on named members, or the theme conviction) | The card's user, own workspace | `docs/CALL_LOGIC.md`, section 3c |
| Logging a take, close or void (Managing) | The card's user, own workspace | The decisions log; read by `call_for_thesis._position` |
| Changing a dial | Operator, by PR with a rule-log entry | `domain/config.py`, `domain/rule_log.py`; the editions cut |

## Settings

| Dial (`CallConfig` unless noted) | Default | Read by |
|---|---|---|
| `breakout_lookback_days` | 120 calendar days | `volume_breakout`, `breakdown_flip` |
| `breakout_base_window` | 8 bars | `volume_breakout`, `breakdown_flip` |
| `breakout_min_base_bars` | 5 bars (floor; the fire needs 11) | `volume_breakout`, `breakdown_flip` |
| `breakout_return_days` | 10 bars | `volume_breakout`, `breakdown_flip` |
| `breakout_min_return` | 0.08 | `volume_breakout`, `breakdown_flip` |
| `breakout_volume_mult` | 1.5 | `volume_breakout` |
| `breakout_close_strength_min` | 0.70 | `volume_breakout` |
| `breakout_weak_close_penalty` | 0.30 | `volume_breakout` score |
| `breakout_failed_hold_penalty` | 0.35 | `volume_breakout` score |
| `breakout_weak_close_grade_down` | True | `volume_breakout` grade |
| `breakout_alpha_liveness_days` (`_unit`, `_sessions`) | 10 (calendar, unset) | `volume_breakout`, `breakdown_flip` |
| `breakout_52w_lookback_days` | 430 | `breakout_52w` |
| `breakout_52w_base_bars`, `breakout_52w_min_base_bars` | 252, 245 | `breakout_52w` |
| `breakout_52w_vol_base_bars`, `breakout_52w_volume_mult` | 50, 1.5 | `breakout_52w` |
| `breakout_52w_alpha_liveness_days` | 45 | `breakout_52w` |
| `laggard_return_days`, `laggard_lag_pts` | 30 bars, 0.15 | `laggard` |
| `laggard_trend_sma_window`, `laggard_lookback_days` | 200 bars, 420 days | `laggard` |
| `laggard_alpha_liveness_days` | 15 | `laggard` |
| `conviction_kinds` | insider, catalyst, theme_conviction, activist_stake | assembler |
| `confirmation_kinds` | technical_breakout, laggard | assembler |
| `arming_requires_confirmation` | True | assembler |
| `revenue_accel_key`, `computed_conviction_requires_core_confirmation` | conviction, False (dormant) | assembler |
| `insider_core_alpha_liveness_days`, `insider_flip_alpha_liveness_days` | 180, 18 | `insider_conviction` |
| `catalyst_default_horizon_days`, `theme_conviction_default_horizon_days` | 365, 365 | `catalyst_conviction`, `theme_conviction` |
| `revenue_accel_alpha_liveness_days`, `activist_13d_liveness_days` | 180, 180 | `revenue_acceleration`, `activist_stake` |
| `corporate_catalyst_enabled` | False | `corporate_catalyst` |
| `risk_block_severity` | 0.7 | assembler veto and de-arm |
| `dilution_overhang_severe_pct`, `dilution_severe_score` | 25.0, 0.80 | `dilution_clock` |
| `corporate_event_items` 4.02, 1.03 | 0.80 / 365 days, 0.90 / 365 days | `corporate_risk` |
| `insider_sell_max_score`, `share_creep_score` | 0.60, 0.50 | `insider_sell`, `share_creep` |
| `breakdown_severity` | 0.8 | `breakdown_core`, `breakdown_flip` |
| `breakdown_core_sma_window`, `breakdown_core_min_bars`, `breakdown_core_lookback_days` | 200, 200, 430 | `breakdown_core` |
| `breakdown_dearm_enabled`, `breakdown_dearm_scope` | True, all | `breakdown_core`, `breakdown_flip` |
| `conviction_hold_threshold_days` | 90 | assembler verdict |
| `warming_min_entry_triggers` | 1 | assembler state |
| `single_detector_cap`, `starter_confidence_cap`, `risk_penalty_per_signal` | 0.80, 0.55, 0.10 | `calls/confidence.py` |
| `headline_lapsing_soon_days`, `entry_window_closing_sessions` | 45 days, 2 sessions | ranking and display flags |
| `STEP_MIN`, `BETA_MAX`, `HOLD_SESSIONS`, `MIN_CLOSE` (`domain/split_hold.py`) | 3.0, 3.0, 3, 0.02 | split-night hold |
| `price_settle_time` (`domain/settings.py`, Settings) | 18:00 market time | public clock for `fact_price_eod` |

## Known limits

- Both breakout detectors pass over a bar, with no trace, when the close 10 bars before it is zero or less (or every close in its 8-bar base is): the test stops a divide by zero (`signals/volume_breakout.py`, `signals/breakdown.py`). The Yahoo reader refuses a close of zero or less, so one is no longer stored from Yahoo (the `price-data` chart); prod held none when that guard was added.
- A breakout stays Key 2 for its whole window even after price falls back under its base; only a flip entry is de-armed for that (`breakdown_flip`). A core entry rides through it until the 200-day break.
- On a volume-backed breakout the volume leg of the score is always full (`vol_ratio / 1.5` capped at 1, and volume-backed means `vol_ratio >= 1.5`), so volume above the gate adds nothing to the score.
- The laggard treats any `technical_breakout`, the 52-week one included, as the leader, and anchors on the freshest leader date across the basket; once that breakout is older than 15 days no laggard is named.
- A member with both keys that a risk withholds or a breakdown de-arms is in neither `armed_members` nor `watch_members`; it is listed in `risk_withheld_members` with its reasons, and its triggers and risks stay in `triggers_fired` and `risk_signals`.
- The dilution veto reads `fact_dilution`, which only the demo seed writes; no nightly leg parses converts, so on prod the veto that can fire is the 8-K item 4.02 or 1.03 one.
- A card leaving Armed (a lapse, a withhold, a de-arm of its last armed name) is never pushed; it reaches the user as a line in the quiet digest.
- Windows count calendar days, so the sessions an 8-day breakout's 10-day window gives depend on the fire weekday; the session-count dials that would change that are dormant.
- `missing[]` names the absent second key as "Volume-confirmed breakout" even though a laggard or a momentum-only breakout also turns it.

## Acceptance questions

1. My name breaks out tonight on twice its base volume, but it has no insider buy, catalyst or other first key. Is the card Armed, and where does the name show?
2. A core insider cluster fired on my name three weeks ago and it breaks out tonight on volume with a strong close. Does the card arm, with what entry grade and verdict, and do I get a loud push?
3. My name has a core first key and breaks out tonight on volume under 1.5 times its base. Can it arm, and what verdict does it get?
4. My name has both keys, but it filed an 8-K item 4.02 non-reliance last month. What does the card show for that name?
5. An 8-day breakout fired on a Monday and nothing else changes. Until when does it count as the second key?
6. My card was Armed on one name and that name's breakout window ends tonight. What is recorded, and am I notified?

## Related

- Interactive flowchart: [breakout-to-call.html](./breakout-to-call.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Upstream: [price-data.md](./price-data.md) (bars fetched, adjusted, stored). Key 1 and risk inputs: [form-4-and-4a.md](./form-4-and-4a.md) (insider buys and sells), [schedule-13d-13g.md](./schedule-13d-13g.md) (the 13D conviction), [form-8k.md](./form-8k.md) (8-K risk items and the split list), [companyfacts-xbrl.md](./companyfacts-xbrl.md) (revenue series)
- Owning repo docs: `docs/CALL_LOGIC.md`, `docs/DETECTORS.md`, `docs/BOARD.md`, `docs/FEED_LOOP.md`, `docs/INVARIANTS.md`
