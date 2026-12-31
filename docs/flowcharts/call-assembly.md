# Call assembly flowchart

> **Code changed since last check** (verified 2026-12-30). Changed since then: `backend/calls/assembler.py`, `backend/signals/common.py`, `backend/signals/laggard.py`, `backend/signals/volume_breakout.py`. Re-check this chart against the code before trusting it (`docs/flowcharts/README.md`, "Re-verify a chart").

How one card's call is assembled from signals, traced from the code: the point-in-time view, the 13 registered detectors run on every voting member, the theme broadcast and the laggard, the two keys, the risk veto and the de-arm, and how the card's state, grades, verdict, `exit_by`, setup strength and counter-case are decided, ending at the returned `CallCard` and the advisory gate. Read this companion beside the interactive chart, [call-assembly.html](./call-assembly.html); the owning docs are `docs/CALL_LOGIC.md` and `docs/DETECTORS.md`.

In one line: every entry trigger whose window is still live turns a key by its kind (`revenue_acceleration` alone by its detector name); a member arms only when both keys sit on it, no grade-blind risk scoring 0.7 or more sits on it and no breakdown matching its entry grade has cancelled its confirmations; the card is Managing with an open position, Armed when some member is actionable, Warming with any live trigger, else Incubating; and only an Armed card gives the go-signal.

Upstream, [price-data.md](./price-data.md) covers the bars. The breakout detectors in detail are [breakout-to-call.md](./breakout-to-call.md). Recording the card and pushing a move are the `record-and-push` chart.

This is the overview. Each step's full detail, the fields extracted and every branch are in the interactive chart, [call-assembly.html](./call-assembly.html) (its inspector, Data Extracted and Decisions tabs). Generated from that page's data block by `python scripts/flowcharts.py --write`: edit the data, never this file.

## Overview

How one card's call is assembled from signals, end to end, on every read and every nightly. `load_call_inputs` builds the card (its roster as known that night, its open position) and a point-in-time view of the facts; `assemble_from_pit` strips the silent rows, adds the card's own counting catalyst entries, holds a member whose price stepped like an unlisted split, runs all 13 registered detectors on every voting member, broadcasts the card's theme conviction, runs the laggard rotation, and hands the one event stream to the pure assembler. `assemble_call` keeps the entry triggers whose window is still live, arms a member only where Key 1 (conviction) and Key 2 (confirmation) sit on the same name, withholds it on a severe grade-blind risk, de-arms it on a breakdown matching its entry grade, ranks the survivors, and then decides the card's state, grades, verdict, clocks, setup strength, expression, `missing[]` and counter-case. The card it returns is the go-signal or the absence of one: the advisory gate. Recording it and pushing a move are the `record-and-push` chart; the breakout detectors in detail are the `breakout-to-call` chart.

- `CallCard`: state, verdict, conviction / confirmation / entry grade, `armed_security_id`, expression, `exit_by`, `arm_until`, `catalyst_surface`, `confidence` (setup strength), the two key states, `triggers_fired`, `risk_signals`, `missing`, `counter_case`, `armed_members`, `watch_members`, `risk_withheld_members`.
- Nothing is written on this path: `call_for_thesis(record=True)` appends the card afterwards (the `record-and-push` chart).
- Registered detectors (13, in order): `insider_conviction`, `catalyst_conviction`, `volume_breakout`, `dilution_clock`, `revenue_acceleration`, `breakout_52w`, `breakdown_core`, `breakdown_flip`, `insider_sell`, `corporate_catalyst`, `corporate_risk`, `share_creep`, `activist_stake`
- Thesis-level readers: `theme_conviction.broadcast` (Key 1 fallback, flip) and `laggard.detect` (Key 2, flip), after the per-member loop
- What withholds: A risk with no `dearm_grade` scoring at or above `risk_block_severity` (0.7): `dilution_clock` from about 21.9% overhang, 8-K items 4.02 and 1.03. `insider_sell` (max 0.60) and `share_creep` (0.50) never can
- What de-arms: `breakdown_core` (a core entry) and `breakdown_flip` (a flip entry): each cancels the member's confirmations dated before it, and a member with none left is de-armed
- Invariants: #1 No lookahead, #3 Deterministic triggers, #4 Timing, not thesis, #5 Advisory only, #6 Explainability, #8 Dilution computed once, #12 Two tenant scopes, #13 Pure assembler, #14 Behavior keys on the property

## Path

- **1. The Card and Its Point-in-Time View** (pipeline/call_for_thesis.py::load_call_inputs · domain/thesis.py::voting_thesis · signals/thesis_catalyst.py · signals/split_hold.py)
  - `LOAD` Load the Card and Its View: Every engine reaches the assembler through `assemble_from_pit(pit, thesis, asof, cfg)`.
  - `VOTING` Only Voting Members Go On: The Context, ETFs and Bench rows are removed before anything reads the basket, so a silent name never reaches a detector, the hold, the theme broadcast, the laggard or the assembler.
  - `CATVIEW` Counting Entries Join the View: The card's catalyst entries the user switched to "counts toward the call" are read from `fact_thesis_catalyst`.
  - `IN_FACTS` Stored Facts the Detectors Read: Settled bars (`fact_price_eod`, the `price-data` chart), Form 4 rows (`fact_insider_txn`), platform catalysts (`fact_catalyst`), 8-K items (`fact_corporate_event`), 13D-family filings (`fact_activist_stake`), XBRL fundamentals (`fact_fundamentals`), convert terms (`fact_dilution`) and the card's own entries (`fact_thesis_catalyst`).
  - `D_HOLD` Unlisted Split-Shaped Step?: For each voting member, 30 days of bars and the split list: two consecutive bars stepping by `STEP_MIN` (x3 or 1/3) with volume moving the other way, the new-scale bar inside the last `HOLD_SESSIONS` (3) sessions, and no listed split covering it.
  - `HELD` Price Triggers Read Pre-Step Bars: On a held member each detector that declares `price_trigger` (the 8-day and 52-week breakouts, both breakdowns) runs twice: on the full view, to learn what it would have fired, and on the held view, whose event is the one kept.
- **2. Every Registered Detector, per Voting Member** (pipeline/core.py::assemble_from_pit · signals/registry.py · signals/__init__.py (registration order))
  - `LOOP` 13 Detectors on Every Voting Member: Each registered detector is called as `detector(pit, security_id, asof, cfg)` and returns at most one `SignalEvent` or nothing.
  - `K1` Insider, Catalyst, Revenue, 13D, 8-K: Five registered detectors turn Key 1, each from a filing or a person's entry, never from price; the sixth Key 1 source, `theme_conviction`, is not a detector but the card-level broadcast in stage 3.
  - `K2` The Two Breakouts: The registered confirmations are price-path triggers. `volume_breakout`: a close above the prior 8 closes, up 8%+ over 10 bars; core when volume-backed (1.5x) with a strong close, else flip; 10-day window. `breakout_52w`: a close above the prior 252 closes on 1.5x volume; always core; 45 days.
  - `RISKS` Grade-Blind Risks: Ungraded risks that carry no window: each detector stops emitting once stale.
  - `BREAKDOWN` Breakdowns: Core and Flip: Two price-path risks that carry the grade of entry they de-arm. `breakdown_core` (`dearm_grade` core): the close is below the 200-day average and the last cross was downward. `breakdown_flip` (flip): the latest 8-day breakout still in its window has been given back below its base.
  - `DILUTION` The Dilution Overhang: The as-converted shares of every unmatured convertible note, over the latest shares-outstanding basis, as a percent.
- **3. Thesis-Level Readers After the Loop** (signals/theme_conviction.py · signals/laggard.py · signals/split_hold.py::notes)
  - `THEME` The Card's Theme Conviction: The card's latest live counting entry that names no member is broadcast as a flip `theme_conviction` onto each voting member that has a live core confirmation and no own conviction (`own_conviction_kinds`).
  - `LAG` The Laggard Rotation: While any member carries a fired `technical_breakout` (either breakout), every other voting member whose 30-bar return trails the basket median by more than 15 points, closing at or above its 200-day average, gets a flip `laggard` confirmation dated at the freshest leader breakout, for 15 days.
  - `HOLDNOTE` Held Lines for missing[]: One line per held member naming the price triggers the hold withheld (or "Price triggers" when none was), then one line for co-members whose laggard was withheld because it reads a held member's price.
- **4. Two Keys, Risk Veto and De-arm, per Member** (calls/assembler.py::assemble_call · _live · _standing_triggers · rank_members)
  - `PART` Split the Stream by Role: The assembler takes `(thesis, events, asof, cfg, held)` and nothing else: no database, network or clock.
  - `D_LIVE` Entry Trigger Still Live?: An entry trigger counts only while the first market session after tonight is on or before its window end, because the call is recorded after the close.
  - `LAPSED` Window Over: the Trigger Drops: A lapsed trigger turns no key, counts toward no state and is not listed in `triggers_fired`.
  - `D_COLOC` Conviction and Confirmation Co-Located?: A member enters the arming pool only when a live Key 1 and a live Key 2 sit on the same security (`arming_requires_confirmation`, on).
  - `WATCH` Warming Input; Watch Tier if Key 2 Only: A member with a confirmation and no conviction joins the watch tier, sorted core first: its grades and clocks, no verdict, no setup strength.
  - `D_VETO` A Severe Risk on This Member?: A grade-blind risk scoring 0.7 or more on a pool member withholds that member, at any grade.
  - `WITHHELD` Keys In, Entry Withheld: The member is in neither tier.
  - `D_DEARM` A Breakdown Matching the Entry Grade?: A breakdown counts against a pool member only when it clears `risk_block_severity` and its `dearm_grade` equals the member's entry grade (the weaker of its two keys).
  - `DEARMED` Signal No Longer Valid: The member leaves the arming pool.
  - `RANK` Rank the Menu, Pick the Headline: The actionable members sorted best first by the tuple (fresh, entry grade, own conviction, runway, conviction score, id), never fused into one score.
- **5. State, Grades, Verdict, Clocks, Setup Strength, Counter-Case** (calls/assembler.py::_state · _verdict · _clock · _expression · calls/grading.py · calls/confidence.py · calls/counter_case.py)
  - `D_STATE` Managing, Armed, Warming or Incubating?: Checked in order: an open position as of tonight (`opened_on` unset or on or before it) -> Managing; some member actionable -> Armed; at least `warming_min_entry_triggers` (1) live entry trigger anywhere -> Warming; else Incubating.
  - `MANAGING` Managing Overrides the Triggers: An open position makes the card Managing whatever the triggers.
  - `MEMBERS` The Armed Menu and the Watch Tier: Each ranked actionable member gets its own `MemberCall`: its grades, verdict, setup strength (over its own triggers and risks), `exit_by`, `arm_until`, the two display flags and `theme_armed`.
  - `GRADES` Conviction, Confirmation, Entry: Conviction grade and confirmation grade are each the highest grade among that key's live triggers in scope, leaving out a confirmation that a breakdown cancelled on a member that still arms; the entry grade is the weaker of the two.
  - `CLOCKS` exit_by and arm_until: `exit_by` (the hold clock, a signal-validity horizon, never a sell date) is the latest window end over the live convictions in scope; `arm_until` (the entry window) the same over the confirmations that stand.
  - `VERDICT` Readiness from Grade and Horizon: Holdable: some live conviction in scope has a window of at least `conviction_hold_threshold_days` (90).
  - `CONF` confidence: Computed only when the card is Armed, over the headline member's live entry triggers and risks; `None` otherwise.
  - `MISSING_CC` missing[] and the Counter-Case: `missing[]`: the absent key ("Conviction trigger", "Volume-confirmed breakout"), a "Risk must clear before arming &lt;TICKER>" line per withholding or de-arming risk when no member can arm (none on a card with an actionable member), then the held lines.
  - `EXPR` The Expression and Key Details: One recorded sentence picked by state, conviction grade, holdability, why the confirmation is flip, withheld and de-armed: why the setup is fast or structural and what would firm it, never a size or an order.
- **6. The Returned CallCard and the Advisory Gate** (domain/call.py::CallCard · app/routers/theses.py::post_decision · scoreboard/decisions.py)
  - `CALLCARD` The CallCard: The card: state, verdict, the three grades, `armed_security_id` (only when Armed), expression, `exit_by`, `arm_until`, `catalyst_surface`, `confidence`, the two key states, every live entry trigger and every active risk with its provenance, `missing`, `counter_case`, `armed_members`, `watch_members` and `risk_withheld_members`.
  - `NEXT` Record and Push (Not Drawn Here): Appending the card to the `calls` log and pushing a state or verdict move are the `record-and-push` chart.
  - `GATE` The Go-Signal, Given or Withheld: The gate is not a separate check; it is the card.

## Decisions and guards

| Decision or guard | Condition | Outcome | Node |
|---|---|---|---|
| Voting roster | Row in Context, ETFs or Bench; meta index card | Removed; empty basket | `VOTING` |
| Split-night hold | Step x3 or 1/3 against volume, in the last 3 sessions, no listed split | Price triggers read pre-step bars; withheld ones named | `D_HOLD` |
| Theme broadcast | Live whole-card entry; member has a live core confirmation and no own conviction | flip `theme_conviction`, 0.45 | `THEME` |
| Laggard | A fired `technical_breakout` elsewhere; last price on the session most members share; 30-bar return < median - 0.15; close >= 200-day average | flip `laggard`, 15 days from the leader's bar | `LAG` |
| Live filter | `next_scheduled_day(asof) <= fire date + alpha_liveness_days` | Kept, else dropped | `D_LIVE` |
| Co-location | Live Key 1 and live Key 2 on the same security | Arming pool; else one key only | `D_COLOC` |
| Risk veto | No `dearm_grade`, score >= 0.7, on a pool member | Member withheld and listed in `risk_withheld_members`; a `missing[]` line when no member can arm | `D_VETO` |
| De-arm | Score >= 0.7, `dearm_grade` == entry grade, and no confirmation of the member dated on or after it; each cancelled confirmation is dropped and the entry grade read again from what stands | Member de-armed; de-arm expression | `D_DEARM` |
| Ranking | (fresh, entry grade, own, runway, conviction score, id) | Ordered menu; headline first | `RANK` |
| State | Open position; a member actionable; >= 1 live entry trigger | Managing, Armed, Warming, else Incubating | `D_STATE` |
| Verdict | State, conviction grade, entry grade, any conviction window >= 90 days | `watching`, `not_yet`, `flip_only`, `starter_entry`, `core_entry`, `managing` | `VERDICT` |
| Setup strength | Armed; one trigger kind; entry grade flip; each risk kind | Noisy-OR capped at 0.80 and 0.55, minus 0.10 x score | `CONF` |
| Go-signal | State Armed | Given; else withheld, and a take is logged with its stance and counted as an override | `GATE` |

## Scenarios

1. Both keys core on one name: `LOAD -> VOTING -> CATVIEW -> D_HOLD [no hold] -> LOOP [the member stream] -> K1 -> K2 -> THEME [then] -> LAG [events + held lines] -> PART [fired entry triggers] -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [clear] -> D_DEARM [no matching break] -> RANK [can_arm] -> D_STATE -> MEMBERS -> GRADES [same scope] -> CLOCKS -> VERDICT [Armed] -> CONF -> EXPR -> CALLCARD [read by the user] -> GATE`
2. The card's theme conviction arms a breakout: `LOAD -> VOTING -> CATVIEW -> D_HOLD [no hold] -> LOOP [the member stream] -> K2 [core confirmation qualifies] -> THEME [then] -> LAG [events + held lines] -> PART [fired entry triggers] -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [clear] -> D_DEARM [no matching break] -> RANK [can_arm] -> D_STATE -> MEMBERS -> GRADES -> VERDICT [Armed] -> CONF -> EXPR -> CALLCARD`
3. An 8-K non-reliance withholds the arm: `LOAD -> VOTING -> CATVIEW -> D_HOLD [no hold] -> LOOP [the member stream] -> K1 -> K2 -> RISKS -> THEME [then] -> LAG [events + held lines] -> PART [fired entry triggers] -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [withhold] -> WITHHELD [risk_blocked] -> D_STATE [absent keys, blocking risks] -> GRADES -> VERDICT -> EXPR -> MISSING_CC -> CALLCARD [read by the user] -> GATE`
4. A severe convert overhang: `LOAD -> VOTING -> CATVIEW -> D_HOLD [no hold] -> LOOP [the member stream] -> K1 -> K2 -> RISKS [one of them] -> DILUTION -> THEME [then] -> LAG [events + held lines] -> PART [fired entry triggers] -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [withhold] -> WITHHELD [risk_blocked] -> D_STATE [absent keys, blocking risks] -> MISSING_CC -> CALLCARD`
5. A flip entry breaks down: `LOOP [the member stream] -> K1 -> K2 -> BREAKDOWN -> THEME [then] -> LAG [events + held lines] -> PART [fired entry triggers] -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [clear] -> D_DEARM [de-arm] -> DEARMED [dearmed] -> D_STATE -> GRADES -> VERDICT -> EXPR -> CALLCARD`
6. Keys on two different names: `LOOP [the member stream] -> K1 -> K2 -> THEME [then] -> LAG [events + held lines] -> PART [fired entry triggers] -> D_LIVE [live] -> D_COLOC [one key] -> WATCH -> D_STATE -> GRADES -> VERDICT -> EXPR -> CALLCARD`
7. A position is open: `D_STATE [position open] -> MANAGING -> MEMBERS -> GRADES -> VERDICT -> EXPR -> CALLCARD`
8. A split-shaped step is held: `LOAD -> VOTING -> CATVIEW -> D_HOLD [held] -> HELD [pre-step bars] -> LOOP -> K2 -> HOLDNOTE [held lines] -> MISSING_CC -> CALLCARD`
9. Nothing live: `LOOP [the member stream] -> K1 -> THEME [then] -> LAG [events + held lines] -> PART [fired entry triggers] -> D_LIVE [window over] -> LAPSED [nothing live] -> D_STATE -> GRADES -> VERDICT -> EXPR -> CALLCARD`

## Code

| Piece | Modules | Symbols | Node |
|---|---|---|---|
| Inputs: roster, position, the view and its bounds | `backend/pipeline/call_for_thesis.py, signals/base.py, signals/horizons.py` | `load_call_inputs, _position, PointInTimeData, call_bounds` | `LOAD` |
| The one seam: voting roster, entries, hold, detector loop, theme, laggard | `backend/pipeline/core.py` | `assemble_from_pit` | `LOOP` |
| Roster and counting entries | `backend/domain/thesis.py, signals/thesis_catalyst.py` | `voting_thesis, counting_entries, ThesisCatalystView, whole_card_facts` | `CATVIEW` |
| Split-night hold | `backend/signals/split_hold.py, domain/split_hold.py` | `find_holds, HeldPriceView, identity, notes, hold_for` | `D_HOLD` |
| Registration | `backend/signals/registry.py, signals/__init__.py` | `register_detector, registered_detectors` | `LOOP` |
| Key 1 detectors | `backend/signals/insider_conviction.py, catalyst_conviction.py, revenue_acceleration.py, activist_stake.py, corporate_catalyst.py` | `score, detect` | `K1` |
| Key 2 detectors | `backend/signals/volume_breakout.py, breakout_52w.py` | `score, detect` | `K2` |
| Risks and the dilution overhang | `backend/signals/dilution_clock.py, corporate_risk.py, insider_sell.py, share_creep.py, breakdown.py` | `overhang_pct, score, core_score, flip_score` | `RISKS` |
| Thesis-level readers after the loop (not registered detectors) | `backend/signals/theme_conviction.py, laggard.py` | `detect_fact, broadcast, strongest_live_fact, detect` | `THEME` |
| Two keys, veto, de-arm, ranking, state, verdict, clocks, expression | `backend/calls/assembler.py` | `assemble_call, _is_conviction, _is_confirmation, _standing_triggers, rank_members, _member_call, _state, _verdict, _clock, _missing, _expression` | `PART` |
| Grades, setup strength, counter-case | `backend/calls/grading.py, confidence.py, counter_case.py` | `call_grade, weaker_grade, confidence, deterministic_counter_case` | `GRADES` |
| Liveness and window ends | `backend/signals/common.py` | `entry_signal_is_live, window_end` | `D_LIVE` |
| Card shape | `backend/domain/call.py` | `CallCard, MemberCall, TriggerRef, KeyState` | `CALLCARD` |
| Dials | `backend/domain/config.py` | `CallConfig, DEFAULT_CONFIG` | `D_COLOC` |
| The advisory gate's record | `backend/app/routers/theses.py, scoreboard/decisions.py` | `post_decision, attach_operator_track` | `GATE` |

## Who can do what

| Route, control, or CLI | Who | Enforced by |
|---|---|---|
| Assembling a card (every card read, the nightly, replay, editions, backtest) | Machine | `pipeline.core.assemble_from_pit`; no person or model sets a trigger, grade or state |
| A counting catalyst entry (Key 1 on named members, or the theme conviction) | The card's user, own workspace | `docs/CALL_LOGIC.md`, section 3c |
| Logging a take, pass, close or void: an open take makes the card Managing, and each row stores the state and verdict of the call that stood for its date | The card's user, own workspace | `post_decision` in `app/routers/theses.py` |
| Changing a dial | Operator, by PR with a rule-log entry | `domain/config.py`, `domain/rule_log.py`; the editions cut |

## Settings

| Dial (`CallConfig` unless noted) | Owner | Read by |
|---|---|---|
| `conviction_kinds`, `confirmation_kinds`, `revenue_accel_key` | Operator | assembler key partition |
| `arming_requires_confirmation`, `computed_conviction_requires_core_confirmation` | Operator | assembler arming pool |
| `risk_block_severity` | Operator | assembler veto and de-arm; risk labels |
| `breakdown_severity`, `breakdown_dearm_enabled`, `breakdown_dearm_scope` | Operator | `breakdown_core`, `breakdown_flip` |
| `dilution_overhang_severe_pct`, `dilution_severe_score` | Operator | `dilution_clock` |
| `corporate_event_items`, `corporate_catalyst_enabled`, `corporate_risk_enabled` | Operator | `corporate_catalyst`, `corporate_risk` |
| `insider_sell_enabled`, `insider_sell_max_score`, `share_creep_enabled`, `share_creep_score` | Operator | `insider_sell`, `share_creep` |
| `activist_stake_enabled`, `activist_13d_score`, `activist_13d_liveness_days` | Operator | `activist_stake` |
| `theme_conviction_default_horizon_days`, `catalyst_default_horizon_days`, `catalyst_max_horizon_days` | Operator | `theme_conviction`, `catalyst_conviction` |
| `warming_min_entry_triggers` | Operator | assembler state |
| `conviction_hold_threshold_days` | Operator | assembler verdict |
| `headline_lapsing_soon_days`, `entry_window_closing_sessions` | Operator | ranking and display flags |
| `single_detector_cap`, `starter_confidence_cap`, `risk_penalty_per_signal` | Operator | `calls/confidence.py` |
| `STEP_MIN`, `BETA_MAX`, `HOLD_SESSIONS`, `MIN_CLOSE` (`domain/split_hold.py`) | Operator | split-night hold |
| Each detector's own dials | Operator | `docs/DETECTORS.md`; the `breakout-to-call` chart for the breakouts |

## Known limits

- The card-level grades, `exit_by` and `arm_until` are scoped to the top-ranked actionable member even when the card is Managing, while `armed_security_id` is set only when Armed; with no member actionable they span the whole basket.
- The counter-case and `risk_signals` list every active risk on the card, while setup strength counts only the headline member's.
- A member withheld or de-armed is in neither `armed_members` nor `watch_members`; it is listed in `risk_withheld_members` with its reasons. A held member leads `armed_members` and is not repeated there, and a card recorded before the field existed reads an empty list.
- `dilution_clock` and `share_creep` share kind `dilution_risk`, so a card carrying both takes one setup-strength haircut for them.
- The dilution veto reads `fact_dilution`, which only the demo seed writes; on real data the risks that can withhold are the 8-K items 4.02 and 1.03.
- `missing[]` names the absent second key "Volume-confirmed breakout" even though a laggard or a momentum-only breakout also turns it.
- The gate records the stance from the `calls` log (the call that stood for the decision's date), not a fresh assembly of the card.

## Acceptance questions

1. Which detectors turn Key 1 and which turn Key 2, and which single detector is assigned to a key by its name rather than its kind?
2. A member has a live core insider cluster and a live momentum-only breakout, and an 8-K item 3.01 on it. What are its state, entry grade and verdict, is it withheld, and what caps its setup strength?
3. A member armed on a core conviction and a core breakout; its close then falls back under the 8-day base the breakout cleared. Does it de-arm, and what would de-arm it?
4. Which risks can withhold a member, which never can, and why can the dilution veto not fire on real data today?
5. When is the card's `confidence` `None`, and over which triggers and risks is it computed when it is not?
6. What does the advisory gate do when the user logs a take on a Warming card?

## Related

- Interactive flowchart: [call-assembly.html](./call-assembly.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Upstream: [price-data.md](./price-data.md) (bars). The breakouts in detail: [breakout-to-call.md](./breakout-to-call.md). Key 1 and risk inputs: [form-4-and-4a.md](./form-4-and-4a.md), [schedule-13d-13g.md](./schedule-13d-13g.md), [form-8k.md](./form-8k.md), [companyfacts-xbrl.md](./companyfacts-xbrl.md)
- Owning repo docs: `docs/CALL_LOGIC.md`, `docs/DETECTORS.md`, `docs/INVARIANTS.md`, `docs/SCOREBOARD.md`
