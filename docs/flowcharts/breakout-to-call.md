# Volume breakout to call flowchart

How a volume breakout on one basket member becomes a call, traced from the code: the settled end-of-day bars a detector reads, the three detectors that supply the confirmation key, the convictions it needs on the same name, the risks that withhold or de-arm it, the member call and the card it rolls into, and the record and the push. Read this companion beside the interactive chart, [breakout-to-call.html](./breakout-to-call.html); the owning docs are `docs/CALL_LOGIC.md` and `docs/DETECTORS.md`.

In one line: a breakout is Key 2. It arms a member only when a live Key 1 sits on the same security, no grade-blind risk scoring 0.7 or more sits on it, and no breakdown matching its entry grade has fired since it armed. The entry grade is the weaker of the two keys; the verdict follows it and the conviction's window; the card is Armed when any member is actionable; only a move into Armed, or an armed upgrade, pushes loudly.

Upstream, [price-data.md](./price-data.md) covers how the bars are fetched, adjusted and stored; this chart starts where a detector reads them. The filing legs that feed Key 1 and the risks have their own charts: [form-4-and-4a.md](./form-4-and-4a.md), [schedule-13d-13g.md](./schedule-13d-13g.md), [form-8k.md](./form-8k.md) and [companyfacts-xbrl.md](./companyfacts-xbrl.md).

Generated from the data block of [breakout-to-call.html](./breakout-to-call.html) by `python scripts/flowcharts.py --write`: edit the data, never this file. CI runs `--check`.

## Overview

How a volume breakout on one basket member becomes (or does not become) an Armed call. The 8-day `volume_breakout` detector, the 52-week `breakout_52w` detector and the `laggard` rotation are the three producers of Key 2 (confirmation; kinds `technical_breakout` and `laggard`). A breakout alone never arms: the assembler arms a member only when a live Key 1 (conviction: an insider cluster, a catalyst, revenue re-acceleration, a 13D, or the card's theme conviction) sits on the same security, no severe grade-blind risk withholds it and no grade-matched breakdown has de-armed it. Member calls roll up into the card's state (Incubating, Warming, Armed, Managing), its grades, verdict, clocks and watch tier; the nightly pass records the card when it changed and pushes loudly only on a move into Armed or an armed upgrade. Every number on the path comes from deterministic code over stored bars and filings, and every fired event carries its inputs in its provenance.

- `CallCard` (state, verdict, conviction / confirmation / entry grade, `exit_by`, `arm_until`, `confidence`, `armed_members`, `watch_members`, `missing`, `counter_case`), recomputed on every read by `pipeline.core.assemble_from_pit`.
- The `calls` log of record: the nightly pass appends the card only when it differs in substance (`calls_repo.record_if_changed`).
- Pushes: a `TransitionEvent` on a state or verdict move (loud only for `armed` and `upgrade`), and one quiet pass-end digest of names newly armed inside already-armed cards.
- Key 2 producers: `volume_breakout` (core or flip, 10-day window), `breakout_52w` (core, 45-day window), `laggard` (flip, 15-day window from the leader's breakout)
- Key 1 producers: `insider_conviction`, `catalyst_conviction` (platform catalysts and the card's own counting entries), `revenue_acceleration`, `activist_stake`, `corporate_catalyst` (off by default), the `theme_conviction` broadcast
- What withholds or de-arms: A grade-blind risk scoring at or above `risk_block_severity` (0.7) withholds; a `breakdown_core` / `breakdown_flip` whose `dearm_grade` matches the member's entry grade and fires after its arm de-arms
- Loudness: Into Armed or an armed -> armed upgrade: loud push. Anything else: logged or a quiet push; a card leaving Armed is record-only
- Invariants: #1 No lookahead, #3 Deterministic triggers, #4 Timing, not thesis, #6 Explainability, #7 Inverse loudness, #8 Dilution computed once, #13 Pure assembler, #14 Behavior keys on the property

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
| Two-key composition, veto, de-arm, verdict, clocks | `backend/calls/assembler.py, grading.py, confidence.py` | `assemble_call, _member_call, _is_dearming, rank_members, _state, _verdict, _expression, call_grade, weaker_grade, confidence` | `D_COLOC` |
| Dials | `backend/domain/config.py` | `CallConfig, DEFAULT_CONFIG` | `VB_GRADE` |
| Record and push | `backend/repositories/calls_repo.py, pipeline/push_policy.py, notify/policy.py` | `record_if_changed, transition_event, digest_entry, send_digest, classify, LOUD_KINDS` | `NOTIFY` |

## Flowchart

```mermaid
flowchart TD
    subgraph S1["1. Settled Bars on the Public Clock"]
        IN_BARS[["Settled EOD Bars per Voting Member: fact_price_eod via PointInTimeData.price_history"]]
        D_HOLD{"Unlisted Split-Shaped Step?: split_hold.find_holds(pit, thesis, asof)"}
        HELD["Price Triggers Read Pre-Step Bars: HeldPriceView · Detector.price_trigger"]
    end
    subgraph S2["2. Key 2: the Breakout and Its Siblings"]
        VB_SCAN{"A Live Bar Breaks Out?: close #gt; max(prior 8 closes) AND close / close[-10] - 1 #gt;= 8%"}
        VB_NONE("No Breakout Tonight: too few bars, no new high, or thrust #lt; 8%")
        B52["52-Week Closing High on Volume: close #gt; max(prior 252 closes) AND RVOL #gt;= 1.5x 50-bar avg"]
        VB_GRADE{"Volume-Backed and a Strong Close?: vol_ratio #gt;= 1.5 · close_strength #gt;= 0.70"}
        LAG["Rotation: a Lagging Co-Member: ret30 #lt;= median - 15 pts AND close #gt;= 200d SMA"]
        VB_CORE(["Volume-Backed Breakout: technical_breakout · core · 10-day window"])
        VB_FLIP(["Momentum-Only or Weak-Close Breakout: technical_breakout · flip · 10-day window"])
    end
    subgraph S3["3. Key 1: the Conviction a Breakout Needs"]
        K1["Own Convictions on the Member: insider · catalyst · activist_stake (kinds); revenue_acceleration by detector"]
        THEME["The Card's Theme Conviction, Broadcast: a counting catalyst entry naming no member"]
    end
    subgraph S4["4. Risks That Withhold or De-arm"]
        BREAKDOWN["Breakdowns: Core and Flip: breakdown_core (200d SMA) · breakdown_flip (8-day base)"]
        RISK_GB["Risks That Can Withhold at Any Grade: only a score #gt;= risk_block_severity (0.7) withholds"]
    end
    subgraph S5["5. Two-Key Composition, per Member"]
        D_LIVE{"Entry Trigger Still Live?: next_scheduled_day(asof) #lt;= fire date + window"}
        LAPSED("Window Over: Trigger Drops: not in live_entry, not on the card")
        D_COLOC{"Conviction and Confirmation Co-Located?: armed_secs = conv_secs & conf_secs"}
        WATCH(["Warming Input; Watch Tier if Key 2 Only: watch_members = conf_secs - conv_secs"])
        D_VETO{"A Severe Risk on This Member?: dearm_grade is None AND score #gt;= 0.7"}
        WITHHELD("Keys In, Entry Withheld: missing: #quot;Risk must clear before arming: ...#quot;")
        D_DEARM{"A Breakdown Matching the Entry Grade?: score #gt;= 0.7 · dearm_grade == entry grade · fired after arm date"}
        DEARMED("Signal No Longer Valid: _DEARM_FLIP · _DEARM_CORE · _DEARM_MIXED")
        MEMBER_ARM(["Member Call: Grades, Verdict, Clocks: MemberCall · weaker_grade · _verdict · confidence"])
    end
    subgraph S6["6. Card State, Record and Push"]
        D_STATE{"Managing, Armed, Warming or Incubating?: _state(thesis, live_entry, asof, can_arm, risk_blocked)"}
        CARD_WARM(["Warming or Incubating Card: verdict not_yet / flip_only / watching · confidence None"])
        CARD_ARMED(["Armed: Headline plus Menu: armed_security_id · armed_members · watch_members"])
        MANAGING(["Managing: from the decisions log, read as of tonight"])
        RECORD[("Nightly Record if Changed: calls_repo.record_if_changed")]
        NOTIFY(["Loud Only for a Real Arm: notify.policy.classify · LOUD_KINDS"])
        SCREEN[/"Board, Decision Queue, Member Rows: every read recomputes the card"/]
    end

    IN_BARS --> D_HOLD
    D_HOLD -->|"held"| HELD
    D_HOLD -->|"no hold"| VB_SCAN
    HELD -->|"pre-step bars"| VB_SCAN
    IN_BARS -.->|"same bars"| BREAKDOWN
    VB_SCAN -->|"no"| VB_NONE
    VB_SCAN -->|"breakout bar"| VB_GRADE
    VB_GRADE -->|"vol #gt;= 1.5x, strong close"| VB_CORE
    VB_GRADE -->|"momentum-only or weak close"| VB_FLIP
    VB_FLIP -.->|"any breakout leads"| LAG
    B52 -.->|"52-week leads too"| LAG
    VB_CORE -.->|"core confirmation qualifies"| THEME
    VB_CORE --> D_LIVE
    VB_FLIP --> D_LIVE
    B52 --> D_LIVE
    LAG --> D_LIVE
    K1 --> D_LIVE
    THEME --> D_LIVE
    RISK_GB -->|"score #gt;= 0.7?"| D_VETO
    BREAKDOWN -->|"dearm_grade"| D_DEARM
    D_LIVE -->|"window over"| LAPSED
    D_LIVE -->|"live"| D_COLOC
    D_COLOC -->|"one key"| WATCH
    D_COLOC -->|"both keys, same name"| D_VETO
    D_VETO -->|"withhold"| WITHHELD
    D_VETO -->|"clear"| D_DEARM
    D_DEARM -->|"de-arm"| DEARMED
    D_DEARM -->|"no matching break"| MEMBER_ARM
    MEMBER_ARM --> D_STATE
    WATCH --> D_STATE
    DEARMED --> D_STATE
    WITHHELD --> D_STATE
    D_STATE -->|"none actionable"| CARD_WARM
    D_STATE -->|"a member actionable"| CARD_ARMED
    D_STATE -->|"position open"| MANAGING
    CARD_WARM --> RECORD
    CARD_ARMED --> RECORD
    MANAGING --> RECORD
    RECORD -->|"state or verdict moved"| NOTIFY
    CARD_ARMED -->|"read path"| SCREEN
```

## Steps

### 1. Settled Bars on the Public Clock

Stage `S1`: signals/base.py::PointInTimeData · db/public_clock.py · signals/split_hold.py

- `IN_BARS` Settled EOD Bars per Voting Member (fact_price_eod via PointInTimeData.price_history), external.
  Every price-path detector reads one member's end-of-day bars (`d`, `close`, `high`, `low`, `volume`) through the point-in-time view, trimmed to its own lookback in calendar days. How the bars are fetched and stored is the `price-data` chart's subject; this chart starts where a detector can read them.
  - Only voting members reach a detector: `voting_thesis` removes the Context, ETFs and Bench rows at the seam (`pipeline.core.assemble_from_pit`).
  - On a history view (`clock="public"`) a bar counts from its session's settle, `d` plus `Settings.price_settle_time` (18:00) in market time (`PUBLIC_TIME['fact_price_eod']`, kind `settle`). The live nightly and the serve path read the record clock (`recorded_at <= known_at`), where the two coincide.
  - Lookbacks are calendar days before `asof` (`_slice_prices`): 120 for the 8-day breakout and the flip breakdown, 430 for the 52-week breakout and the core breakdown, 420 for the laggard.
  - Bars arrive split-adjusted to the view's scale (`domain.splits` view-scale cleaning inside the memo).
  - Code: `backend/signals/base.py::PointInTimeData.price_history`, `backend/db/public_clock.py::PUBLIC_TIME`, `backend/domain/thesis.py::voting_thesis`, `backend/pipeline/core.py::assemble_from_pit`
  - Invariants: #1 No lookahead, #12 Two tenant scopes
- `D_HOLD` Unlisted Split-Shaped Step? (split_hold.find_holds(pit, thesis, asof)), decision.
  A vendor can serve a post-split bar on the new scale while the history is on the old one, so a reverse split reads as a huge breakout. The hold looks for that step before any price-path detector runs.
  - A step is two consecutive bars moving by `STEP_MIN` (x3 up or to 1/3 down) with volume moving the other way (`BETA_MAX` 3.0), both closes above `MIN_CLOSE` (0.02), the new-scale bar in the last `HOLD_SESSIONS` (3) sessions, and no listed split covering it.
  - The hold reads `HOLD_LOOKBACK_DAYS` (30) of bars per member.
  - Code: `backend/signals/split_hold.py::find_holds`, `backend/domain/split_hold.py::STEP_MIN`, `backend/domain/split_hold.py::HOLD_SESSIONS`
  - Invariants: #1 No lookahead, #6 Explainability
- `HELD` Price Triggers Read Pre-Step Bars (HeldPriceView · Detector.price_trigger), process.
  On a held member every detector that declares `price_trigger` (the 8-day and 52-week breakouts, both breakdowns) and the laggard read only the bars before the step. A trigger the hold withheld is named in `missing[]`, so a hold is never silent.
  - The insider, catalyst, 13D, dilution and 8-K detectors are not held: they fire on a filing, not the price path.
  - The hold releases after its sessions or when a listed split puts the history on one scale; an unexplained step goes to the steward's Admin Splits panel, never a page.
  - Code: `backend/signals/split_hold.py::HeldPriceView`, `backend/signals/split_hold.py::notes`, `backend/signals/base.py::Detector`
  - Invariants: #6 Explainability, #7 Inverse loudness

### 2. Key 2: the Breakout and Its Siblings

Stage `S2`: signals/volume_breakout.py · signals/breakout_52w.py · signals/laggard.py

- `VB_SCAN` A Live Bar Breaks Out? (close > max(prior 8 closes) AND close / close[-10] - 1 >= 8%), decision.
  Walks the bars newest first while each bar's 10-day window is still live, and stops at the first bar whose close beats the highest of the 8 closes before it and is up at least 8% over the last 10 bars. That bar is the breakout and its date is the fire date.
  - Needs at least `max(breakout_base_window, breakout_return_days, breakout_min_base_bars) + 1` = 11 bars with a close, else no event.
  - Both windows count bars (sessions), not calendar days: base = closes `[i-8, i)`, return reference = close `i-10`.
  - Newest qualifying bar wins, so a breakout stays on through a consolidation and re-anchors on a fresher one; the walk stops at the first bar whose window has lapsed (`BarWindow.is_live`).
  - A failed follow-through does not unfire it: a breakout that has since fallen back below its base still fires until its window ends. Giving it back is the flip breakdown's job (stage 4).
  - Code: `backend/signals/volume_breakout.py::score`, `backend/signals/common.py::breakout_window`, `backend/signals/common.py::BarWindow`
  - Invariants: #1 No lookahead, #3 Deterministic triggers
- `VB_NONE` No Breakout Tonight (too few bars, no new high, or thrust < 8%), skip.
  No `technical_breakout` event for this member from the 8-day detector. A close at a new high without the 8% thrust, or a thrust without a new 8-day closing high, fires nothing.
  - A zero or negative base high or reference close is skipped, never guessed.
  - The 52-week detector and the laggard are separate and may still supply Key 2.
  - Code: `backend/signals/volume_breakout.py::score`
  - Invariants: #3 Deterministic triggers
- `B52` 52-Week Closing High on Volume (close > max(prior 252 closes) AND RVOL >= 1.5x 50-bar avg), process.
  A structural confirmation: the newest live bar that closes above the highest of the 252 closes before it, with volume at least 1.5 times the mean of the 50 bars before it. Always grade core; kind `technical_breakout`, so it shares a kind with the 8-day breakout.
  - Declines with 245 or fewer bars (`breakout_52w_min_base_bars`), and on a bar with no volume (`_rvol` returns `None`).
  - Score `min(0.6 + 0.25 x price_leg + 0.15 x vol_leg, 0.95)`, price_leg full at 10% above the high, vol_leg full at 3.0x (twice the gate).
  - Because the card grades a key at its highest trigger, a core 52-week breakout keeps Key 2 core even when an 8-day breakout on the same name is flip.
  - Code: `backend/signals/breakout_52w.py::score`, `backend/signals/breakout_52w.py::_rvol`, `backend/signals/common.py::breakout_52w_window`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `VB_GRADE` Volume-Backed and a Strong Close? (vol_ratio >= 1.5 · close_strength >= 0.70), decision.
  Volume grades the confirmation. `vol_ratio` = the breakout bar's volume over the mean volume of the 8 base bars (volumeless bars dropped). At 1.5x or more it is volume-backed; a volume-backed bar that closes in the bottom 70% of its day's range grades down to flip (`breakout_weak_close_grade_down`, on).
  - `close_strength` = (close - low) / (high - low). Missing high or low, or a zero range, reads as unknown, never as weak.
  - Score: price_leg = `min((close/base_high - 1) x 10, 1)`, momentum_leg = `min(ret / 0.16, 1)`, base = their mean. Volume-backed: `min(0.6 x base + 0.4 x vol_leg, 0.95)`; momentum-only: `min(0.55 x base, 0.5)`.
  - Follow-through cuts the score, not the grade: a weak close subtracts 0.30 and a next bar closing at or below the base high subtracts 0.35 from a multiplier of 1.0 (floored at 0). A breakout on the newest bar has no next bar yet and is not penalized.
  - `vol_leg` = `min(vol_ratio / 1.5, 1)`, so on any volume-backed bar it is already full: volume beyond the gate does not raise the score.
  - Code: `backend/signals/volume_breakout.py::_score`, `backend/signals/volume_breakout.py::_close_strength`, `backend/signals/volume_breakout.py::_next_bar_held`, `backend/signals/volume_breakout.py::_follow_factor`
  - Invariants: #3 Deterministic triggers, #6 Explainability, #9 Recall is sacred
- `LAG` Rotation: a Lagging Co-Member (ret30 <= median - 15 pts AND close >= 200d SMA), process.
  Runs after the per-member loop. While any member carries a fired `technical_breakout` (the leader), every other voting member whose 30-bar return trails the basket median by 15 points or more, and whose close sits at or above its 200-day average, gets a flip `laggard` confirmation dated at the freshest leader breakout.
  - The leader set is any `technical_breakout` event, so a 52-week breakout leads too; the code comment and `docs/DETECTORS.md` say `volume_breakout`.
  - The median is over every member with a readable 30-bar return, leaders included. A member with too few bars for the return or the SMA is not fired on.
  - Score `min(0.45 + gap, 0.7)`. The window is 15 calendar days from the leader's breakout date, so a laggard anchored on a 52-week breakout older than that is emitted and then dropped by the live filter.
  - A leader is never its own laggard. A laggard with no conviction of its own lands in the watch tier.
  - Code: `backend/signals/laggard.py::detect`, `backend/signals/laggard.py::_score`, `backend/signals/common.py::laggard_window`
  - Invariants: #3 Deterministic triggers, #9 Recall is sacred
- `VB_CORE` Volume-Backed Breakout (technical_breakout · core · 10-day window), event.
  A fired entry trigger dated at the breakout bar, `alpha_liveness_days` 10 (calendar). The label states the close, the base high, the return and the volume multiple; the provenance detail carries `close`, `base_high`, `ret`, `vol_ratio`, `volume_backed`, `close_strength` and `next_bar_held`.
  - A core confirmation is what makes a member eligible for the card's theme conviction (stage 3).
  - Under `computed_conviction_requires_core_confirmation` (dormant, off) a core confirmation would be required to arm on a computed-only conviction.
  - Code: `backend/signals/volume_breakout.py::score`, `backend/signals/common.py::fired_signal`
  - Invariants: #3 Deterministic triggers, #6 Explainability
- `VB_FLIP` Momentum-Only or Weak-Close Breakout (technical_breakout · flip · 10-day window), event.
  The same event shape graded flip: still a confirmation that arms, but the member's entry grade becomes flip, so the call is a starter or flip-only with setup strength capped at 0.55 and a momentum-only caveat in the counter-case.
  - The card's confirmation detail reads "Momentum-only, not yet volume-confirmed." whenever the confirmation grade is not core.
  - Code: `backend/signals/volume_breakout.py::score`, `backend/calls/assembler.py::assemble_call`
  - Invariants: #4 Timing, not thesis, #7 Inverse loudness

### 3. Key 1: the Conviction a Breakout Needs

Stage `S3`: signals/insider_conviction.py · catalyst_conviction.py · revenue_acceleration.py · activist_stake.py · theme_conviction.py

- `K1` Own Convictions on the Member (insider · catalyst · activist_stake (kinds); revenue_acceleration by detector), process.
  The first key. Each detector fires from a filing or a person's entry, never from price, and carries its own window; the window, not the grade, decides how long it can wait for a breakout.
  - `insider_conviction` (`insider`): open-market buys clustered within 30 days of the latest; core when a senior insider is in it and either 2+ distinct buyers total $100k+ or the total reaches $500k; else flip from $10k. Window 180 days core, 18 days flip, counted from the night the filing was public.
  - `catalyst_conviction` (`catalyst`): a platform catalyst or the card's own counting entry naming the member; grade from the fact; window to the agreement term, else 365 days.
  - `revenue_acceleration` (`catalyst`, keyed by detector name under `revenue_accel_key`): YoY revenue growth re-accelerates; core (dormant dial `revenue_accel_grade`); 180 days.
  - `activist_stake` (`activist_stake`): an original SC 13D-family filing; core; 180 days. `corporate_catalyst` (an 8-K item 5.02, flip, 90 days) is off by default (`corporate_catalyst_enabled`).
  - Code: `backend/signals/insider_conviction.py::score`, `backend/signals/catalyst_conviction.py::score`, `backend/signals/revenue_acceleration.py::score`, `backend/signals/activist_stake.py::detect`, `backend/signals/corporate_catalyst.py::detect`
  - Invariants: #3 Deterministic triggers, #4 Timing, not thesis, #14 Behavior keys on the property
- `THEME` The Card's Theme Conviction, Broadcast (a counting catalyst entry naming no member), process.
  After the per-member loop, the card's live whole-card catalyst entry is broadcast as a flip `theme_conviction` onto each voting member that has a live core confirmation and no live own conviction. A momentum-only breakout never qualifies.
  - Window: the entry's relevant-until date, else 365 days (`theme_conviction_default_horizon_days`); score 0.45.
  - Always flip, so a theme-armed member's entry grade is flip; its 365-day window is above the 90-day hold threshold, so the verdict is `starter_entry`, never `flip_only`.
  - Theme-armed members rank below own-conviction members and carry `theme_armed` on the member call.
  - Code: `backend/signals/theme_conviction.py::broadcast`, `backend/signals/theme_conviction.py::detect_fact`, `backend/signals/thesis_catalyst.py::counting_entries`
  - Invariants: #3 Deterministic triggers, #4 Timing, not thesis

### 4. Risks That Withhold or De-arm

Stage `S4`: signals/dilution_clock.py · corporate_risk.py · insider_sell.py · share_creep.py · breakdown.py

- `BREAKDOWN` Breakdowns: Core and Flip (breakdown_core (200d SMA) · breakdown_flip (8-day base)), process.
  Two price-path risks that carry the grade of entry they de-arm. Neither is aged by the assembler; each detector stops emitting on its own terms.
  - `breakdown_core`: the latest close is below the 200-day average and the last cross of that average was downward; dated at the cross bar; needs 200 bars. A dip that holds the 200-day, or a chronic downtrend, never fires.
  - `breakdown_flip`: the most recent 8-day breakout still inside its window (same rule and clock as `volume_breakout`) has been given back: the latest close is below the base high it cleared; dated at the latest bar.
  - Both score `breakdown_severity` (0.8). `breakdown_dearm_enabled` (on) gates both; `breakdown_dearm_scope` (dormant, `all`) can turn the flip one off.
  - Code: `backend/signals/breakdown.py::core_score`, `backend/signals/breakdown.py::flip_score`, `backend/signals/breakdown.py::detect_flip`, `backend/signals/breakdown.py::_last_downcross_date`
  - Invariants: #3 Deterministic triggers, #5 Advisory only, #14 Behavior keys on the property
- `RISK_GB` Risks That Can Withhold at Any Grade (only a score >= risk_block_severity (0.7) withholds), process.
  Every other risk signal is grade-blind. Only those that can score 0.7 or more withhold a member; the rest feed the counter-case and cut setup strength by 0.10 times their score.
  - `dilution_clock` (invariant 8): convertible-note overhang as a share of shares outstanding; score `min(pct / 25, 1) x 0.80` capped at 0.95, so it withholds from about 21.9% overhang. Only the demo seed writes `fact_dilution` (`pipeline/seed.py`); no nightly leg parses converts, so on prod this veto has no real data to fire on.
  - `corporate_risk`: 8-K item 4.02 (0.80, 365 days) and 1.03 (0.90, 365 days) withhold; 3.01, 3.02, 4.01 score 0.50 and do not.
  - `insider_sell` is capped at 0.60 and `share_creep` scores 0.50: both sit below the veto by design and can never withhold.
  - Code: `backend/signals/dilution_clock.py::score`, `backend/signals/dilution_clock.py::overhang_pct`, `backend/signals/corporate_risk.py::detect`, `backend/signals/insider_sell.py::detect`, `backend/signals/share_creep.py::detect`
  - Invariants: #4 Timing, not thesis, #8 Dilution computed once

### 5. Two-Key Composition, per Member

Stage `S5`: calls/assembler.py::assemble_call · _member_call · _is_dearming

- `D_LIVE` Entry Trigger Still Live? (next_scheduled_day(asof) <= fire date + window), decision.
  The assembler keeps a fired entry trigger only while the first market session after tonight is on or before its window end, because the call is recorded after the close and nobody can act before that session.
  - One function serves every key and every detector's own freshness (`entry_signal_is_live`). Window ends are calendar days; the bar-driven families carry dormant session-count dials.
  - Risk signals are not filtered here: each risk detector enforces its own freshness.
  - Code: `backend/calls/assembler.py::_live`, `backend/signals/common.py::entry_signal_is_live`, `backend/signals/common.py::window_end`
  - Invariants: #1 No lookahead, #13 Pure assembler
- `LAPSED` Window Over: Trigger Drops (not in live_entry, not on the card), skip.
  A breakout older than its window no longer turns Key 2 and leaves `triggers_fired`. An Armed card whose only confirmation lapses falls back to Warming that night.
  - Code: `backend/calls/assembler.py::_live`
  - Invariants: #7 Inverse loudness
- `D_COLOC` Conviction and Confirmation Co-Located? (armed_secs = conv_secs & conf_secs), decision.
  A member can arm only when a live Key 1 and a live Key 2 sit on the same security (`arming_requires_confirmation`, on). Keys on two different names warm the card but arm neither.
  - Key membership is by kind (`conviction_kinds`, `confirmation_kinds`), except `revenue_acceleration`, which `revenue_accel_key` assigns by detector name.
  - Under the dormant `computed_conviction_requires_core_confirmation`, a member whose only conviction is a computed screen would also need a core confirmation (`_key1_requirement_met`).
  - Code: `backend/calls/assembler.py::assemble_call`, `backend/calls/assembler.py::_is_conviction`, `backend/calls/assembler.py::_is_confirmation`, `backend/calls/assembler.py::_key1_requirement_met`
  - Invariants: #4 Timing, not thesis, #13 Pure assembler
- `WATCH` Warming Input; Watch Tier if Key 2 Only (watch_members = conf_secs - conv_secs), event.
  A member with a breakout and no conviction joins the watch tier: its grades and clocks, no verdict and no setup strength. A member with only a conviction shows in the trigger list. Either one counts toward Warming.
  - The watch tier is sorted by confirmation grade, core first.
  - The card's expression for this case: the market is moving but there is no conviction trigger; a breakout alone is not a reason to enter.
  - Code: `backend/calls/assembler.py::assemble_call`, `backend/calls/assembler.py::_member_call`, `backend/calls/assembler.py::_expression`
  - Invariants: #4 Timing, not thesis, #7 Inverse loudness
- `D_VETO` A Severe Risk on This Member? (dearm_grade is None AND score >= 0.7), decision.
  A grade-blind risk at or above `risk_block_severity` on the member withholds it, at any grade. Per member: a risk on one name never withholds another.
  - The veto holds timing, never the thesis: the card does not drop the name or judge the idea.
  - Code: `backend/calls/assembler.py::assemble_call`
  - Invariants: #4 Timing, not thesis, #5 Advisory only
- `WITHHELD` Keys In, Entry Withheld (missing: "Risk must clear before arming: ..."), skip.
  The member is left out of `armed_members` and out of the watch tier. If no other member is actionable the card is Warming with the expression "Entry withheld on risk/timing" and one `missing[]` line per blocking risk.
  - The withheld member's triggers and the risk still show in `triggers_fired` and `risk_signals`.
  - Code: `backend/calls/assembler.py::_missing`, `backend/calls/assembler.py::_expression`
  - Invariants: #6 Explainability
- `D_DEARM` A Breakdown Matching the Entry Grade? (score >= 0.7 · dearm_grade == entry grade · fired after arm date), decision.
  A breakdown de-arms a member only when its `dearm_grade` equals the member's entry grade (the weaker of its two keys) and it fired strictly after the member's arm date, the latest fire date among its live entry triggers.
  - So a flip breakdown never shakes a core entry: a volume-backed breakout on a core conviction that falls back under its 8-day base stays armed until the 200-day break.
  - A break already true when the member armed never counts.
  - Code: `backend/calls/assembler.py::_is_dearming`, `backend/calls/assembler.py::_entry_grade`, `backend/calls/assembler.py::_arm_date`
  - Invariants: #5 Advisory only, #14 Behavior keys on the property
- `DEARMED` Signal No Longer Valid (_DEARM_FLIP · _DEARM_CORE · _DEARM_MIXED), skip.
  The member leaves the armed menu. If no member stays actionable the card falls to Warming with one of three recorded de-arm expressions, picked by the grades that de-armed; each says it is a signal-validity event, not a sell.
  - Re-arm routes: price reclaims the base while the trigger is live, a fresh breakout, or (flip) the broken breakout ages out while another confirmation stays live; (core) a fresh conviction post-dating the break.
  - Code: `backend/calls/assembler.py::_dearm_expression`
  - Invariants: #5 Advisory only, #6 Explainability
- `MEMBER_ARM` Member Call: Grades, Verdict, Clocks (MemberCall · weaker_grade · _verdict · confidence), event.
  Conviction grade and confirmation grade are each the highest live trigger of that key; the entry grade is the weaker of the two. The verdict follows the entry grade and the conviction's horizon; `exit_by` is the latest conviction window end and `arm_until` the latest confirmation window end, both anchored on fire dates.
  - Verdict: flip conviction with no window of 90+ days -> `flip_only`; flip conviction with one -> `starter_entry`; core conviction with flip entry -> `starter_entry`; both core -> `core_entry` (`conviction_hold_threshold_days`).
  - Setup strength: a noisy-OR of the strongest score per trigger kind, capped at 0.80 when one kind fired and at 0.55 when the entry grade is flip, minus 0.10 x the strongest score of each active risk kind.
  - `lapsing` (fewer than 45 days left on `exit_by`) and `entry_window_closing` (2 or fewer sessions left to `arm_until`) are display flags only.
  - Ranking: (fresh, entry grade, own conviction, runway, conviction score, id); the top member is the card's headline.
  - Code: `backend/calls/assembler.py::_member_call`, `backend/calls/assembler.py::_verdict`, `backend/calls/assembler.py::rank_members`, `backend/calls/grading.py::weaker_grade`, `backend/calls/confidence.py::confidence`, `backend/calls/assembler.py::_clock`
  - Invariants: #4 Timing, not thesis, #6 Explainability, #13 Pure assembler, #14 Behavior keys on the property

### 6. Card State, Record and Push

Stage `S6`: calls/assembler.py::_state · repositories/calls_repo.py · pipeline/push_policy.py · notify/policy.py

- `D_STATE` Managing, Armed, Warming or Incubating? (_state(thesis, live_entry, asof, can_arm, risk_blocked)), decision.
  Checked in order: an open position as of tonight -> Managing; some member actionable -> Armed; at least one live entry trigger anywhere -> Warming; else Incubating.
  - Grades, `exit_by` and `arm_until` on the card are scoped to the headline member when Armed, else to every live trigger on the card, so a Warming card still shows a core conviction.
  - The key states (`key_conviction.turned`, `key_confirmation.turned`) are basket-wide.
  - Code: `backend/calls/assembler.py::_state`, `backend/calls/assembler.py::_verdict`
  - Invariants: #4 Timing, not thesis, #13 Pure assembler
- `CARD_WARM` Warming or Incubating Card (verdict not_yet / flip_only / watching · confidence None), event.
  Warming: `not_yet`, or `flip_only` for a short-window flip conviction. Incubating: `watching`. No setup strength is computed for a card that is not Armed.
  - `missing[]` names what is absent (the conviction key, the volume-confirmed breakout) and every blocking risk.
  - Code: `backend/calls/assembler.py::_expression`, `backend/calls/counter_case.py::deterministic_counter_case`
  - Invariants: #7 Inverse loudness
- `CARD_ARMED` Armed: Headline plus Menu (armed_security_id · armed_members · watch_members), event.
  The card carries the headline member's grades, verdict, clocks and setup strength, the ranked armed menu, the watch tier, the counter-case (a momentum-only caveat first when Key 2 is flip) and every live trigger with its provenance.
  - Code: `backend/domain/call.py::CallCard`, `backend/domain/call.py::MemberCall`, `backend/calls/counter_case.py::deterministic_counter_case`
  - Invariants: #6 Explainability, #7 Inverse loudness
- `MANAGING` Managing (from the decisions log, read as of tonight), event.
  An open position overrides the triggers. A take logged on a name leads the armed menu with verdict `managing`, no setup strength and no entry-window flag; the risk veto cannot un-hold it.
  - Code: `backend/pipeline/call_for_thesis.py::_position`, `backend/calls/assembler.py::_state`
  - Invariants: #1 No lookahead, #5 Advisory only
- `RECORD` Nightly Record if Changed (calls_repo.record_if_changed), store.
  The nightly pass assembles the card without writing, then appends it to `calls` only when it differs in substance from the latest row for that as-of. A no-live or totally failed ingest records nothing.
  - `config_hash`, `code_sha` and ingest health ride beside the card, not in it, so a dial edit alone never re-records an unchanged card.
  - Code: `backend/repositories/calls_repo.py::record_if_changed`, `backend/pipeline/daily.py::_run_daily_loop`, `backend/pipeline/call_for_thesis.py::call_for_thesis`
  - Invariants: #1 No lookahead, #6 Explainability
- `NOTIFY` Loud Only for a Real Arm (notify.policy.classify · LOUD_KINDS), event.
  A state or verdict move against the prior record builds a `TransitionEvent`, sent only after the record commits. Into Armed: `armed` (loud). Armed to armed with a higher grade or more armed names: `upgrade` (loud). Down, mixed or unchanged: a quiet push naming each dropped name and its breakdown. A move to any other state: `record_only`, logged and never pushed.
  - Names newly armed inside a card that was already Armed go into one quiet pass-end digest, first-time arms listed before re-arms.
  - So a card's last armed name breaking down sends no push; it shows on the card and in the record.
  - Code: `backend/notify/policy.py::classify`, `backend/notify/policy.py::LOUD_KINDS`, `backend/pipeline/push_policy.py::transition_event`, `backend/pipeline/push_policy.py::send_digest`
  - Invariants: #7 Inverse loudness
- `SCREEN` Board, Decision Queue, Member Rows (every read recomputes the card), ui.
  The Board and the Decision Queue read the recomputed card: the headline member with a `+N` count, the armed menu, the watch tier and the two display flags, which only an armed member can carry.
  - A not-yet card carries no setup strength and no entry-window flag, so nothing on it reads loud.
  - Code: `backend/calls/assembler.py::_entry_window_closing`, `backend/domain/call.py::MemberCall`
  - Invariants: #7 Inverse loudness, WB#3 Honest loudness

## Data extracted

| Source | Raw field | Signal or card field | Rules and notes | Node |
|---|---|---|---|---|
| fact_price_eod (8 base bars) | close | detail.base_high | Max close of the 8 bars before the breakout bar; the level the flip breakdown later watches. | `VB_SCAN` |
| fact_price_eod (bar i and i-10) | close | detail.ret | `close_i / close_(i-10) - 1`, rounded to 4 places; fires at 0.08 or more. | `VB_SCAN` |
| fact_price_eod (breakout bar and 8 base bars) | volume | detail.vol_ratio, detail.volume_backed | Bar volume over the mean of the base bars that have a volume; `volume_backed` at 1.5 or more. | `VB_GRADE` |
| fact_price_eod (breakout bar) | high, low, close | detail.close_strength | `(close - low) / (high - low)`; `None` when high or low is missing or the range is zero. | `VB_GRADE` |
| fact_price_eod (next bar) | close | detail.next_bar_held | Next close above the base high; `None` when the breakout is the newest bar. | `VB_GRADE` |
| volume_breakout.score | the legs above | SignalEvent.grade, score, label, alpha_liveness_days, asof | Grade core or flip; score in [0, 0.95]; label states close, base high, return and volume multiple; window 10 calendar days; `asof` = the breakout bar's date. | `VB_CORE` |
| fact_price_eod (252 prior bars, 50 volume bars) | close, volume | detail.high_52w, detail.rvol, detail.base_bars | 52-week breakout inputs; fixed grade core; window 45 days. | `B52` |
| fact_price_eod (every voting member, 420 days) | close | detail.ret, median, threshold, sma, leader_breakout_date | Laggard inputs; the event is dated at the freshest leader breakout. | `LAG` |
| fact_price_eod (200-day average) | close | breakdown_core detail.close, sma, sma_window | Dated at the downward cross; `dearm_grade` core. | `BREAKDOWN` |
| fact_dilution | terms (principal, conversion rate, maturity), shares_outstanding | dilution_clock score and provenance | Written only by the demo seed today; the veto reads it and the Workbench meter shares `overhang_pct`. | `RISK_GB` |
| operator_decision (decisions log) | take / close / void | Thesis.position | Read as of both time axes in `call_for_thesis`, outside the pure assembler. | `MANAGING` |
| Not read | intraday prices, options, borrow | (none) | Ignored. No detector on this path reads anything but stored end-of-day bars and filings. | `IN_BARS` |

## Decisions and guards

| Stage | Decision or guard | Condition | Outcome | Config knob | Node |
|---|---|---|---|---|---|
| Detector | 8-day breakout fires | Newest live bar with close > max(prior 8 closes) and 10-bar return >= 0.08; at least 11 bars | `technical_breakout` dated at that bar | breakout_base_window, breakout_return_days, breakout_min_return, breakout_min_base_bars, breakout_lookback_days | `VB_SCAN` |
| Detector | Breakout grade | `vol_ratio >= 1.5` and not (`close_strength < 0.70` with grade-down on) | core, else flip | breakout_volume_mult, breakout_close_strength_min, breakout_weak_close_grade_down | `VB_GRADE` |
| Detector | Follow-through score cut | Weak close; next close at or below the base high | Score multiplier minus 0.30 and minus 0.35, floored at 0; grade unchanged | breakout_weak_close_penalty, breakout_failed_hold_penalty | `VB_GRADE` |
| Detector | 52-week breakout | Close > max(prior 252 closes), more than 245 bars, RVOL >= 1.5 over 50 bars | core `technical_breakout`, 45 days | breakout_52w_* dials | `B52` |
| Detector | Laggard | A fired `technical_breakout` on another member; 30-bar return <= median - 0.15; close >= 200-day SMA | flip `laggard`, 15 days from the leader's breakout | laggard_return_days, laggard_lag_pts, laggard_trend_sma_window, laggard_alpha_liveness_days | `LAG` |
| Assembler | Live filter | `next_scheduled_day(asof) <= fire date + alpha_liveness_days` | Kept in `live_entry`, else dropped | each family's alpha-liveness dial | `D_LIVE` |
| Assembler | Co-location | Live conviction and live confirmation on the same security | Member in the arming pool; else one key only | arming_requires_confirmation, conviction_kinds, confirmation_kinds, revenue_accel_key | `D_COLOC` |
| Assembler | Risk veto | Grade-blind risk on the member with score >= 0.7 | Member withheld; `missing[]` line | risk_block_severity | `D_VETO` |
| Assembler | De-arm | Breakdown score >= 0.7, `dearm_grade` == member entry grade, fired after the arm date | Member de-armed; de-arm expression | breakdown_severity, breakdown_dearm_enabled, breakdown_dearm_scope | `D_DEARM` |
| Assembler | Verdict | Entry grade and whether any conviction window >= 90 days | `flip_only`, `starter_entry` or `core_entry` | conviction_hold_threshold_days | `MEMBER_ARM` |
| Assembler | Setup strength caps | One trigger kind; entry grade flip | Capped at 0.80; capped at 0.55; minus 0.10 x each risk kind's top score | single_detector_cap, starter_confidence_cap, risk_penalty_per_signal | `MEMBER_ARM` |
| Card | State order | Open position; any member actionable; >= 1 live entry trigger | Managing, Armed, Warming, else Incubating | warming_min_entry_triggers | `D_STATE` |
| Push | Loudness | Into Armed; armed -> armed with grade or name count up and nothing down | Loud `armed` / `upgrade`; other armed moves quiet; non-armed targets record-only | Fixed (`notify/policy.py`) | `NOTIFY` |

## Trace scenarios

1. Volume breaks out, no first key (warn): A member closes above its 8-day high, up 8%+ over 10 bars, on 1.5x+ volume with a strong close: a core `technical_breakout`. It has no live conviction, so it cannot arm: it joins the watch tier and the card is Warming, verdict `not_yet`, with the expression "a breakout alone isn't a reason to enter". No push: a move into Warming is record-only. If the card has a live whole-card catalyst entry, the theme broadcast gives this member a flip Key 1 and it arms as a `starter_entry`.
   Path: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [vol >= 1.5x, strong close] -> VB_CORE -> D_LIVE [live] -> D_COLOC [one key] -> WATCH -> D_STATE [none actionable] -> CARD_WARM -> RECORD`
2. First key three weeks ago, breakout tonight (good): A core insider cluster became public 21 days ago (180-day window, still live). Tonight the same member prints a volume-backed breakout. Both keys are live on one name, nothing withholds it, no breakdown post-dates the arm: Armed, entry grade core, verdict `core_entry`, `exit_by` = cluster night + 180 days, `arm_until` = breakout + 10 days. The record changes and the move into Armed pushes loudly. Had the buy been flip (18-day window) it would have lapsed three days before the breakout and the card would only warm.
   Path: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [vol >= 1.5x, strong close] -> VB_CORE -> K1 -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [clear] -> D_DEARM [no matching break] -> MEMBER_ARM -> D_STATE [a member actionable] -> CARD_ARMED [read path] -> RECORD [state or verdict moved] -> NOTIFY -> SCREEN`
3. Breakout fires but the risk veto holds (drop): Both keys are live on one member, but an 8-K item 4.02 (non-reliance, 0.80) filed within 365 days sits on it. 0.80 >= 0.7, so the member is withheld: no verdict, absent from the armed menu and the watch tier, a "Risk must clear before arming" line in `missing[]`. With no other actionable member the card is Warming with the withheld expression; no push. A convert overhang from `dilution_clock` would do the same, but on prod that table holds no real data.
   Path: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [vol >= 1.5x, strong close] -> VB_CORE -> K1 -> RISK_GB [score >= 0.7?] -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [withhold] -> WITHHELD -> D_STATE [none actionable] -> CARD_WARM -> RECORD`
4. An armed name breaks down (drop): A member armed on a flip insider buy and a momentum-only breakout (entry grade flip). Two nights later the close falls back under the 8-day base the breakout cleared: `breakdown_flip` fires, its `dearm_grade` flip matches the entry grade and it post-dates the arm, so the member de-arms. Alone on the card, the card drops to Warming with the fast-breakdown copy; the move out of Armed is record-only, so no push. Had another member stayed armed, a quiet push would name this one and its breakdown. Had the entry been core, only a 200-day break would de-arm it.
   Path: `IN_BARS [same bars] -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [momentum-only or weak close] -> VB_FLIP -> K1 -> BREAKDOWN [dearm_grade] -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [clear] -> D_DEARM [de-arm] -> DEARMED -> D_STATE [none actionable] -> CARD_WARM -> RECORD`
5. Core conviction, momentum-only breakout (warn): A live 13D (core, 180 days) meets a breakout on 1.2x volume: flip confirmation. Armed, conviction grade core, entry grade flip, verdict `starter_entry`; setup strength capped at 0.55; the counter-case opens with the momentum-only caveat. It pushes loudly as a new arm; if a volume-backed breakout lands while still armed, the grade rise is a loud `upgrade`.
   Path: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [momentum-only or weak close] -> VB_FLIP -> K1 -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [clear] -> D_DEARM [no matching break] -> MEMBER_ARM -> D_STATE [a member actionable] -> CARD_ARMED -> RECORD [state or verdict moved] -> NOTIFY`
6. A laggard with its own conviction (warn): One member breaks out. A second member trails the basket's 30-bar median return by 15+ points but holds above its 200-day average, and carries a live catalyst of its own. The laggard gives it a flip Key 2 dated at the leader's breakout, so it arms with entry grade flip (a starter or flip-only, by its conviction's window) for 15 days from that date.
   Path: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [momentum-only or weak close] -> VB_FLIP [any breakout leads] -> LAG -> K1 -> D_LIVE [live] -> D_COLOC [both keys, same name] -> D_VETO [clear] -> D_DEARM [no matching break] -> MEMBER_ARM -> D_STATE [a member actionable] -> CARD_ARMED -> RECORD [state or verdict moved] -> NOTIFY`
7. A split-shaped jump is held (drop): A member's newest bar is x16 its prior close on falling volume, and no split is listed. The hold makes the breakout detectors read only the bars before the step: no breakout fires on it, and `missing[]` says the member's price triggers are held and names the withheld breakout.
   Path: `IN_BARS -> D_HOLD [held] -> HELD [pre-step bars] -> VB_SCAN [no] -> VB_NONE`
8. A breakout ages out (warn): An 8-day breakout fired on a Monday; its window ends 10 calendar days later. On the night whose next session falls after that end, it leaves the live stream; with no other confirmation the Armed card falls to Warming (record-only, no push) unless a fresher breakout re-anchors it.
   Path: `IN_BARS -> D_HOLD [no hold] -> VB_SCAN [breakout bar] -> VB_GRADE [momentum-only or weak close] -> VB_FLIP -> D_LIVE [window over] -> LAPSED`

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

- A breakout stays Key 2 for its whole window even after price falls back under its base; only a flip entry is de-armed for that (`breakdown_flip`). A core entry rides through it until the 200-day break.
- On a volume-backed breakout the volume leg of the score is always full (`vol_ratio / 1.5` capped at 1, and volume-backed means `vol_ratio >= 1.5`), so volume above the gate adds nothing to the score.
- The laggard treats any `technical_breakout`, the 52-week one included, as the leader, and anchors on the freshest leader date across the basket; a laggard anchored on a breakout older than 15 days is emitted and then dropped by the live filter.
- A member with both keys that a risk withholds or a breakdown de-arms is in neither `armed_members` nor `watch_members`; it is visible only through `triggers_fired`, `risk_signals` and `missing[]`.
- The dilution veto reads `fact_dilution`, which only the demo seed writes; no nightly leg parses converts, so on prod the veto that can fire is the 8-K item 4.02 or 1.03 one.
- A card leaving Armed (a lapse, a withhold, a de-arm of its last armed name) is record-only: logged, never pushed.
- Windows count calendar days, so the sessions an 8-day breakout's 10-day window gives depend on the fire weekday; the session-count dials that would change that are dormant.
- `missing[]` names the absent second key as "Volume-confirmed breakout" even though a laggard or a momentum-only breakout also turns it.

## Related

- Interactive flowchart: [breakout-to-call.html](./breakout-to-call.html)
- Flowchart hub: [README.md](./README.md) · [index.html](./index.html)
- Upstream: [price-data.md](./price-data.md) (bars fetched, adjusted, stored). Key 1 and risk inputs: [form-4-and-4a.md](./form-4-and-4a.md) (insider buys and sells), [schedule-13d-13g.md](./schedule-13d-13g.md) (the 13D conviction), [form-8k.md](./form-8k.md) (8-K risk items and the split list), [companyfacts-xbrl.md](./companyfacts-xbrl.md) (revenue series)
- Owning repo docs: `docs/CALL_LOGIC.md`, `docs/DETECTORS.md`, `docs/BOARD.md`, `docs/FEED_LOOP.md`, `docs/INVARIANTS.md`
