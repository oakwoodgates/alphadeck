from __future__ import annotations

import hashlib
import json
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from domain.base import DomainModel
from domain.enums import CatalystType, Grade, Kind, Role


class CorporateEventItemPolicy(DomainModel):
    """One 8-K item code's CALL-POLICY row (Band 03 S3) — the evidence/policy seam's policy half.

    The ``fact_corporate_event`` tape stores objective facts (form / items / filed / accession);
    THIS map is where an item code becomes a signal: role (trigger vs risk), grade + catalyst type
    (trigger side), score, and the per-item liveness window. Applied on READ by the two corporate
    detectors — never baked into stored rows, so retuning a value re-derives every call with zero
    data repair. ``kind`` is DERIVED from role (trigger ⇒ ``CATALYST``, risk ⇒ ``CORPORATE_RISK``)
    and "severe" is DERIVED from ``score >= risk_block_severity`` — neither is a stored field, so a
    flag can never contradict the score (one truth; the dilution/breakdown convention).
    """

    role: Role
    grade: Grade | None = None  # trigger side only (a risk is ungraded — SignalEvent's contract)
    catalyst_type: CatalystType | None = None  # trigger side only
    # BOUNDS mirror SignalEvent's own field contract, at CONFIG time (the whole point of this class's
    # fail-loud promise): score is the wire field's [0, 1] and liveness is a real window (>= 1 day).
    # Without them an out-of-range edit sailed past import and only blew up as a Pydantic
    # ValidationError inside the DETECTOR's SignalEvent construction — i.e. at read/cron time, inside
    # call_for_thesis, crashing that thesis's call instead of the edit.
    score: float = Field(ge=0.0, le=1.0)
    # the item's edge-persistence window, anchored on the filing date (a 0-day window is never a policy)
    liveness_days: int = Field(ge=1)

    @model_validator(mode="after")
    def _policy_contract(self) -> "CorporateEventItemPolicy":
        # Mirror the SignalEvent taxonomy contract at CONFIG time, so a bad policy edit fails loud
        # at import rather than at the first fire: a trigger item must carry the grade + type its
        # fired event needs; a risk item must not carry a grade. (The numeric halves of that same
        # contract are the Field bounds above.)
        if self.role is Role.ENTRY_TRIGGER and (self.grade is None or self.catalyst_type is None):
            raise ValueError("an entry_trigger item policy must carry grade and catalyst_type")
        if self.role is Role.RISK_SIGNAL and self.grade is not None:
            raise ValueError("a risk_signal item policy must not carry a grade")
        return self


#: The bar-driven families whose entry window may count in market sessions instead of calendar days.
#: Each carries ``<family>_alpha_liveness_unit`` and ``_sessions`` beside its
#: ``<family>_alpha_liveness_days``. Disclosure-driven windows (insider, 13D, 8-K, catalyst) stay
#: calendar days.
BAR_WINDOW_FAMILIES: tuple[str, ...] = ("breakout", "breakout_52w", "laggard")


class CallConfig(DomainModel):
    """Every ``TODO(operator)`` threshold lives here — never hardcoded in the assembler.

    Start conservative. These are starting defaults to calibrate against real calls
    (CALL_LOGIC §2/§3/§7), not claims of precision. The block-vs-penalize behavior of the
    risk-veto is fixed; only its severity threshold is calibrated.

    **DORMANT backtest hypothesis dials.** The fields below exist so the backtest can ASK a question that
    would otherwise need a code edit, and every one of them DEFAULTS TO TODAY'S BEHAVIOR — byte-identical
    goldens, no live change whatsoever until an overlay moves one:

    - ``revenue_accel_grade``                              (H1 leg 1) — the computed screen's grade
    - ``revenue_accel_key``                                (H1 leg 2) — Key 1 or Key 2
    - ``computed_conviction_requires_core_confirmation``   (H1 leg 3) — a screen needs volume backing
    - ``breakdown_dearm_scope``                            (H3)       — both de-arms, or core only
    - ``<family>_alpha_liveness_unit`` / ``_sessions``     (F4)       — a bar-driven window in sessions
      (three pairs, ``BAR_WINDOW_FAMILIES``; ``"calendar"`` + unset = today)

    They follow the ``insider_10b5_1_buy_weight`` precedent: land the dial with today's value, measure on
    the lab, and flip only on a pre-registered pass plus operator sign-off. Promotion is never part of the
    work that adds the dial.

    **What adding them does on prod, stated precisely.** ``config_hash`` covers every declared field, so
    the fingerprint CHANGES at the deploy even though no call changes — for one release the column reads
    as a policy change when the policy did not move. It does NOT cause a re-record storm: F1 deliberately
    stamps the hash on the ``calls`` row BESIDE the card and never inside it, and ``record_if_changed``
    compares only the card (``repositories/calls_repo._canonical``), so an unchanged call still appends
    nothing. Rows written before the deploy keep the old hash; the next genuine append carries the new one.
    Any change to this model's SHAPE has that property — it is the cost of the fingerprint being complete,
    which is what makes it trustworthy the rest of the time.
    """

    # --- state transitions (§2) ---
    warming_min_entry_triggers: int = 1
    arming_requires_confirmation: bool = True  # two-key gate: conviction warms, confirmation arms
    # THEME_CONVICTION is a Key-1 conviction, so co-location arming applies to it; it is an
    # operator-ratified, thesis-level fallback (the weaker key). ``own_conviction_kinds`` separates
    # it from name-sourced convictions, never a hardcoded kind set. ACTIVIST_STAKE is a name-sourced
    # conviction; no event of its kind enters the stream while ``activist_stake_enabled`` is off.
    conviction_kinds: frozenset[Kind] = frozenset(
        {Kind.INSIDER, Kind.CATALYST, Kind.THEME_CONVICTION, Kind.ACTIVIST_STAKE}
    )
    confirmation_kinds: frozenset[Kind] = frozenset({Kind.TECHNICAL_BREAKOUT, Kind.LAGGARD})

    # --- risk-veto (§2) ---
    # The score a fired risk needs to keep the member it is on from arming. One with no ``dearm_grade``
    # withholds the member at any grade. A breakdown cancels the confirmations dated before it, and only
    # while its ``dearm_grade`` is the member's entry grade. Every fired risk, whatever its score,
    # cuts its member's setup strength and enters the counter-case.
    risk_block_severity: float = (
        0.7  # at or above this score a fired risk can withhold a member or cancel its confirmations
    )

    # --- confidence (§7) ---
    single_detector_cap: float = 0.80  # a one-detector call never reads "high"
    risk_penalty_per_signal: float = 0.10  # confidence cut per active risk signal (scaled by score)

    # --- dilution severity (used by the dilution detector in M4a) ---
    # gross overhang (% of shares outstanding) at or above which a convert overhang scores as severe
    # (a starting calibration).
    dilution_overhang_severe_pct: float = 25.0
    # The score a severe overhang (>= dilution_overhang_severe_pct) maps to. Kept separate from
    # risk_block_severity so retuning the veto does not rescale every dilution score, and set above
    # it so a severe overhang clears the veto with margin. The detector caps the emitted score at
    # 0.95.
    dilution_severe_score: float = 0.80

    # --- insider_conviction (Key 1) — grade rule (§3); STARTING calibration, not precision ---
    # cohesion window: open-market buys within this many days of the most recent buy count as one
    # cluster, so unrelated buys months apart are not fused. How long a fired cluster stays live is
    # the graded alpha-liveness window below, not this window.
    insider_cluster_window_days: int = 30
    insider_min_usd: float = 10_000.0  # below this open-market total, no signal
    insider_core_min_distinct: int = 2
    insider_core_min_usd: float = 100_000.0
    # A single open-market buy at or above this by a senior insider also warms as CORE.
    insider_strong_single_usd: float = 500_000.0
    insider_senior_role_keywords: frozenset[str] = frozenset(
        {"chief executive", "ceo", "chief financial", "cfo", "president", "director", "officer"}
    )
    # --- what counts as an OPEN-MARKET purchase (§3) — STARTING calibration ---
    # SEC code 'P' means open market OR private purchase. A primary-market subscription (an IPO
    # allocation, a PIPE, a private placement) files as P at the offer price, below the day's
    # trading range. A buy priced this fraction or more below the security's own EOD low for the day
    # did not trade on the open market: it stays in fact_insider_txn and the display tape, but does
    # not feed conviction. No bar for the day keeps the buy (invariant 9). ``price_scale`` puts the
    # as-traded price on the tape's scale first (``domain.splits.tape_scale``).
    insider_offmarket_below_low_frac: float = 0.10
    # The ABOVE-high mirror (rule ``2026-12-insider-non-common-and-above-high``): a code-P buy whose as-traded
    # price, put on the tape's scale (``price_scale``), exceeds the day's own EOD high by more than this fraction
    # did not transact on the open market for this line (a placement of another instrument at $1,000 a share
    # against a ~$5 common; a mis-keyed price) → it does not feed conviction (it stays stored and on the tape).
    # Set aside only when the scaled price is MORE than (1 + frac) x the high: 1.0 = more than double the high.
    # Recall-safe (#9): no price, no bar or no high for the day → KEEP; a filing-night row is not judged.
    # SPLIT-LIST DEPENDENCE: a split the bars were adjusted for is undone only when the split list
    # carries it (``domain.splits.tape_scale``). A forward split missing from the list leaves the
    # pre-split bars restated down against an unscaled as-traded price, so a genuine buy before it
    # reads as k x the high: a 2:1 split sits exactly at the 1.0 boundary (kept, the test is
    # strictly greater), a 3:1 or larger would be set aside. That residual is why the fraction is
    # wide; the stale-split monitors own the list's completeness.
    # Display mirror: ``signals.display.insider_flow.OFFMARKET_ABOVE_HIGH_FRAC`` (pinned equal by a test).
    insider_offmarket_above_high_frac: float = 1.0
    # A single insider purchase above this $ is not a personal open-market buy: it is bad source
    # data or a strategic block, and an implausible number must never reach the call (invariant 3).
    # Set far above any real single insider buy, so it catches only the absurd. Excluded rows stay
    # in history; only conviction skips them.
    insider_max_plausible_txn_usd: float = 2_000_000_000.0  # $2B
    # A HELD insider row (``insider_txn_hold``: its transaction date cannot be true — an impossible year, or a
    # date after its own filing) is counted from the night its filing became public when the filing was ON
    # TIME: its acceptance's market date is 0..N days after its own period of report (rule log
    # ``2026-11-insider-rows-dated-after-filing``; ``domain.insider_holds.placement_night``). A later filing
    # waits for a steward's decision (``insider_txn_hold_decision``). Section 16(a) gives two business days, so
    # 5 calendar days covers a timely filing across a weekend or a holiday and nothing much later. The read
    # seam takes no config: it reads this default (``db.insider_resolution`` / ``replay.pit``).
    insider_hold_on_time_days: int = 5
    # Conviction (insider) alpha-liveness window is GRADED by grade — the window over which the edge stays
    # live (a hard liveness window here, NOT an exponential 50%-decay point, so it is the FULL
    # edge-persistence horizon). The insider open-market-purchase literature (Lakonishok-Lee 2001;
    # Cohen-Malloy-Pomorski 2012, "Decoding Inside Information") measures abnormal returns over a
    # ~6-month horizon, with multi-insider "cluster" buys the most persistent (evidence to ~12mo). So a
    # CORE cluster ~= 180d (the conservative low end of 6-12mo; it doubles as the cap so a conviction
    # can't arm on a breakout >6mo later). A FLIP buy is fast / sentiment-driven / mean-reverting and
    # stays short. STARTING calibration — set on the alpha horizon, not to fit any one name.
    insider_core_alpha_liveness_days: int = 180
    insider_flip_alpha_liveness_days: int = 18
    # --- 10b5-1 planned-buy weight: a dormant dial; 1.0 is the current behavior ---
    # Scales a kept planned buy's (``aff_10b5_1 IS TRUE``) $ contribution to the cluster total. At a
    # weight > 0 the buy still counts for the distinct-insider, senior and anchor logic; at 0.0 it
    # leaves the survivor set, so the anchor can move. Only an explicit True is weighed; ``None``
    # and ``False`` weigh 1.0, since unknown is never asserted planned (invariant 9). Bounded [0,
    # 1].
    insider_10b5_1_buy_weight: float = Field(default=1.0, ge=0.0, le=1.0)

    # --- catalyst_conviction (Key 1 for theme and catalyst theses): starting calibration ---
    # Catalyst liveness is the catalyst's relevance horizon, not grade-coupled: grade sets the
    # categorical call strength, and liveness is the agreement's own term (period of performance)
    # from the structured record where present, else this default. Arming still needs a co-located
    # fresh breakout.
    catalyst_default_horizon_days: int = 365  # fallback when no agreement term is published
    # A cap on a PUBLISHED term; ``None`` = no cap, the current behavior. A dormant dial.
    #
    # Why a cap and not the default above: the default is a fallback, read only when a fact
    # publishes no ``horizon_end``, so it cannot move a catalyst with a published term. The cap
    # binds only the published branch on purpose: "the edge does not outlive N days" and "this
    # agreement's term is unknown" are different statements with a dial each.
    catalyst_max_horizon_days: int | None = None  # None = no cap (today)

    # --- theme_conviction (Key 1 FALLBACK for theme theses, M5b) — STARTING calibration ---
    # An operator-ratified, thesis-level theme conviction expires on its operator-set horizon (the
    # belief must be re-ratified to stay live — no zombie narratives). When the ratification carries no
    # explicit horizon_end, liveness runs to this default. ~12 months: a structural sector narrative is
    # slower than a single catalyst but should be re-ratified yearly. A tunable dial (docs/DETECTORS.md,
    # theme_conviction; it is the upper bound /
    # default / re-ratification cadence). Liveness is decoupled from grade, exactly like a catalyst.
    theme_conviction_default_horizon_days: int = 365

    # --- revenue_acceleration (§2.2, Key 1): the structural conviction behind the breakout ---
    # The detector fires when YoY revenue growth's quarter-over-quarter acceleration (a_q = g_q −
    # g_{q-1}) turns strictly positive after being <= 0, with a floor on g_q so a flip off a
    # collapse into a still-tiny base does not fire. 10% is a clearly material growth rate. The
    # grade comes from ``revenue_accel_grade`` below.
    revenue_accel_min_yoy: float = 0.10
    # A magnitude floor on the acceleration itself (a_q, in YoY-growth points): below it a positive
    # flip is noise, not a re-acceleration. Distinct from revenue_accel_min_yoy, which floors the
    # level (g_q). A fixed points floor on purpose: a relative floor mishandles the g_prev <= 0
    # turns, which are the strongest signals. 0.0 = any positive flip fires. Calibration dial.
    revenue_accel_min_accel: float = 0.02
    # Liveness: how long the inflection edge stays relevant, anchored at the inflection quarter's
    # filed date and decoupled from grade. 180d is about two quarters, so a co-located breakout
    # within ~6 months still arms on it. Starting calibration.
    revenue_accel_alpha_liveness_days: int = 180
    # The cited quarter's maximum age at knowability: revenue acceleration does not fire on a
    # quarter whose period ended more than this many days before its number first became knowable
    # (``knowable_from``). A filing that restates an old comparative makes that quarter's number new
    # knowledge; the quarter stays stored, shown and a comparison base, but it cannot be the quarter
    # the trigger fires on. Over 135 days disqualifies; exactly 135 still fires. ``None`` = no cap.
    # Detector dial (signals/revenue_acceleration.py).
    revenue_accel_max_quarter_age_days: int | None = Field(default=135, ge=0)
    # Dormant backtest dial; the default is the current behavior. The grade the revenue
    # re-acceleration detector emits, so a backtest can ask whether a computed fundamentals screen
    # should supply a CORE Key 1 (``docs/BACKTEST.md``). The score follows the grade through the
    # pair ``catalyst_conviction`` uses (0.9 / 0.5). Liveness is unaffected
    # (``revenue_accel_alpha_liveness_days``). Detector dial (signals/revenue_acceleration.py).
    revenue_accel_grade: Grade = Grade.CORE
    # **DORMANT — backtest hypothesis dial (H1 leg 2); the default IS today.** Which KEY a revenue
    # re-acceleration event turns: `conviction` (Key 1, today) or `confirmation` (Key 2).
    #
    # Why a targeted dial rather than moving `Kind.CATALYST` between `conviction_kinds` and
    # `confirmation_kinds`: THREE detectors emit that kind — `catalyst_conviction` (operator-ratified),
    # `corporate_catalyst` (8-K item codes) and `revenue_acceleration` (this computed screen) — so moving
    # the kind would move all three and the hypothesis could not be isolated. The event is identified by
    # `SignalEvent.detector`, a marker it already carries and which never reaches the wire (`TriggerRef`
    # has no detector field), so this needs no schema, enum or card change.
    #
    # SCOPE, stated because it is a real boundary: the reclassification applies to the CALL COMPOSITION
    # (`calls/assembler.py`). It deliberately does NOT rewrite M5b's theme-broadcast own-conviction check
    # (`signals/theme_conviction.py` rule 4), which asks a different question — "does this member have a
    # conviction of its own?" — and is a separate hypothesis. The broadcast is in any case inert on the
    # operator's baskets (one ratified theme fact exists, on a 4-name seed).
    # ASSEMBLER dial (read in calls/assembler.py).
    revenue_accel_key: Literal["conviction", "confirmation"] = "conviction"
    # **DORMANT — backtest hypothesis dial (H1 leg 3); the default IS today.** When True, a member whose
    # ONLY live conviction is a COMPUTED screen arms solely against a CORE confirmation; a flip one is
    # not enough for it. A member that also carries a named-actor or operator-ratified conviction (an
    # insider cluster, a 13D, a ratified catalyst) is UNTOUCHED.
    #
    # "Computed" is defined by PROVENANCE SOURCE, in one registry with a test that refuses to leave a new
    # conviction-emitting detector unclassified — `signals/conviction_source.py`. Source, not label prefix:
    # the ratified catalyst's label is free operator text with no prefix to match on, and a label is copy
    # that gets edited (a CallCard expression reword shipped this quarter).
    # Motivating measurement: of the 395 arms carrying revenue re-acceleration without an insider buy,
    # 213 (54%) were momentum-only flip entries.
    # ASSEMBLER dial (read in calls/assembler.py).
    computed_conviction_requires_core_confirmation: bool = False

    # --- DOE/USASpending automated feed grade rule ---
    # A binding DOE contract obligating at least this much is a ``core`` catalyst (contracted
    # revenue is real); a smaller contract, or any assistance, OTA or grant, is ``flip``.
    # Calibration dial; see ``_derive_grade`` in ingest/doe/feed.py for the large-assistance edge
    # case.
    doe_core_min_obligation_usd: float = 10_000_000.0

    # --- verdict hold-dimension (§4) — keyed on HORIZON, not kind ---
    # A conviction whose alpha-liveness horizon is >= this is "hold-and-build" (a small entry is a
    # STARTER); below it, the conviction is sentiment-grade -> "do not hold" (a small entry is FLIP-only).
    # This decouples the third job grade used to do (hold-or-not) onto the horizon, so a provisional but
    # long-horizon catalyst holds, a fast insider flip does not, and the next kind inherits correct
    # behavior from its own horizon. The data gap is clean (insider flip ~18d vs core/catalyst >=180d),
    # so a threshold in the gap is safe; calibration dial — tune at recalibration.
    conviction_hold_threshold_days: int = 90

    # --- M5 per-member ranking (the theme menu) — STARTING calibration ---
    # A theme ranks its armed members on a freshness BAND (runway) primary, grade within the band — kept on
    # separate axes, never fused into one score (the through-line). "Runway" here = the call's LIVENESS
    # horizon (exit_by - asof = the conviction hold clock, _clock over alpha_liveness_days), not company
    # cash runway or dilution pressure. An armed member with fewer than this many days of liveness runway
    # left is "lapsing-soon" and ranks below any "fresh" member regardless of grade (so a core arm about to
    # lapse doesn't headline over a long-runway starter). Calibration dial — Phase-1 recalibration tunes
    # how aggressively runway demotes grade; the default isn't load-bearing.
    # The SAME band is surfaced per member as ``MemberCall.lapsing`` — the HOLD clock (exit_by) closing,
    # labeled "hold clock closing" in the UI. It is NOT the entry window (see the next dial).
    headline_lapsing_soon_days: int = 45

    # --- the entry-window flag: display context only, never a call input ---
    # An armed member's ``entry_window_closing`` turns on once this many trading sessions or fewer
    # remain in its entry window: the sessions strictly after the card's asof, through ``arm_until``
    # (inclusive). 2 = on the night two sessions are left (asof Mon, arm_until Wed) and off at
    # three. Sessions are counted on the one session calendar
    # (``domain.trading_days.is_scheduled_day``), so a market holiday inside the window is not
    # counted. Read only by ``_member_call`` to set the flag; it never touches state, verdict,
    # grade, ranking or the confidence bar (invariant 4), and only an armed member can carry it
    # (invariant 7).
    entry_window_closing_sessions: int = 2

    # --- volume_breakout / Key 2 (deliberately minimal placeholder) — STARTING calibration ---
    # A price breakout (new short-term closing high + a multi-day return thrust) is the confirmation.
    # It grades core when it is volume-backed (vol >= breakout_volume_mult x base avg) and does not
    # close weak (``breakout_weak_close_grade_down``), else flip. A flip confirmation still arms, with
    # setup strength capped and a caveat in the counter-case (see the assembler).
    breakout_lookback_days: int = 120
    breakout_base_window: int = 8  # prior closes for the new-closing-high check
    breakout_min_base_bars: int = 5
    breakout_return_days: int = 10  # the momentum-thrust window
    breakout_min_return: float = 0.08  # close-to-close return over breakout_return_days
    breakout_volume_mult: float = 1.5  # vol >= mult x base avg => volume-backed
    breakout_alpha_liveness_days: int = 10
    # Dormant backtest dials; the defaults are the current behavior. The unit this family's window
    # counts in. ``"calendar"``: the window ends ``breakout_alpha_liveness_days`` calendar days
    # after the fire date, so the sessions it gives depend on the fire weekday. ``"sessions"``: it
    # ends on the ``breakout_alpha_liveness_sessions``-th session after the fire date on the one
    # session calendar (``domain.trading_days``). Only bar-driven families carry the pair
    # (``BAR_WINDOW_FAMILIES``). The window end is computed in one place
    # (``signals.common.window_end``), so every reader of the window agrees. The flip breakdown
    # reads this family's window too, since it looks for the same 8-day breakouts. Detector
    # dials (read in ``signals/common.breakout_window``).
    breakout_alpha_liveness_unit: Literal["calendar", "sessions"] = "calendar"
    # Set exactly when the unit is ``"sessions"`` (``_bar_window_units`` refuses either half alone). Bounds:
    # >= 1 mirrors ``SignalEvent.alpha_liveness_days >= 1`` (a window gives at least one session); <= 60 keeps
    # the whole window inside the detector's own 120-day pull with its 10 base bars to spare on the
    # worst-case night of the covered calendar (``tests/domain/test_bar_window_dials.py`` checks it) — a
    # window longer than the pull would be silently truncated, the failure a sweep must never measure.
    breakout_alpha_liveness_sessions: int | None = Field(default=None, ge=1, le=60)
    # --- §3.1 follow-through and hold quality of a volume_breakout ---
    # A weak close or a failed next-day hold scores lower, and neither stops the breakout firing. The
    # two penalties are score multiplier cuts that stack. A weak close also grades the breakout down
    # to flip (``breakout_weak_close_grade_down`` below); a failed hold never changes the grade. A
    # fresh breakout with no next bar yet is not a failed hold, and missing high/low data never
    # penalizes (invariant 9).
    breakout_close_strength_min: float = (
        0.70  # (close-low)/(high-low) >= this = a strong (top-of-range) close
    )
    breakout_weak_close_penalty: float = (
        0.30  # score multiplier cut when the breakout bar closes weak
    )
    breakout_failed_hold_penalty: float = (
        0.35  # score multiplier cut when the NEXT bar loses the breakout level
    )
    # §3.1 grade-down, default on: a volume-backed breakout that closes weak (close_strength <
    # breakout_close_strength_min) grades down from core to flip, since a weak-close breakout is a
    # quick trade, not a structural hold. False disables.
    breakout_weak_close_grade_down: bool = True
    # Confidence ceiling for a STARTER — a call whose entry grade is flip because EITHER key is weak
    # (a flip confirmation, OR a flip conviction). An "enter small" call must never read loud: it would
    # invert inverse-loudness and out-rank steadier calls in the Decision
    # Queue. Capped here regardless of how strong the OTHER key is (the noisy-OR of the strong key alone
    # would otherwise float it high). Calibration dial.
    starter_confidence_cap: float = 0.55

    # --- breakout_52w / §2.3: the structural 52-week breakout confirmation, a separate detector ---
    # A fresh 52-week closing high on real volume, distinct from the 8-day momentum detector above.
    # Grade is fixed CORE in the detector. It reads EOD bars only. The RVOL denominator is the
    # ~50-day average volume, not the 8-bar base. The min-base-bars gate declines to assert a
    # 52-week high on less than about a year of bars (invariant 9), and a bar with no volume
    # declines the volume gate. Liveness is 45d: a structural breakout stays an entry window longer.
    # Starting calibration.
    breakout_52w_lookback_days: int = (
        430  # calendar pull: the 52-week base (~252 bars) + the 45d scan window
    )
    breakout_52w_base_bars: int = (
        252  # trailing trading-bar window whose max close is the prior 52-week high
    )
    breakout_52w_min_base_bars: int = (
        245  # below this many PRIOR bars we can't honestly assert a 52w high -> decline
    )
    breakout_52w_vol_base_bars: int = (
        50  # RVOL denominator: the ~50-day average (breakout-vol reference)
    )
    breakout_52w_volume_mult: float = 1.5  # RVOL >= this x the base average = the volume gate (R9)
    breakout_52w_alpha_liveness_days: int = (
        45  # the CORE structural-breakout entry window (R9; vs the 8-day tool's 10d)
    )
    # Dormant: the same pair as ``breakout_alpha_liveness_unit`` / ``_sessions`` (read that
    # comment); ``"calendar"`` is the current behavior. <= 45 sessions keeps the window plus the 245
    # prior bars the 52-week check needs inside the 430-day pull (the same test checks it).
    breakout_52w_alpha_liveness_unit: Literal["calendar", "sessions"] = "calendar"
    breakout_52w_alpha_liveness_sessions: int | None = Field(default=None, ge=1, le=45)

    # --- laggard / §1.2 rotation (Key-2 sympathy confirmation): starting calibration ---
    # A basket leader's live volume_breakout is the cue; a co-basket name lagging the basket's move
    # but still in a structural uptrend is the sympathy catch-up candidate. Kind.LAGGARD is a
    # confirmation kind, so the assembler's co-location arms a laggard that carries its own
    # conviction; the detector only supplies the confirmation key, never the arm. Dials: the
    # trailing return window whose basket median sets the bar, the lag gap below that median, the
    # uptrend SMA gate, the flip sympathy arm window, and the price-pull lookback.
    laggard_return_days: int = 30  # trailing return (TRADING bars) compared across the basket
    laggard_lag_pts: float = (
        0.15  # B lags the basket median return by >= this (15 pts, as a fraction)
    )
    laggard_trend_sma_window: int = 200  # B's close must sit >= its 200d SMA (uptrend intact)
    laggard_alpha_liveness_days: int = (
        15  # the flip sympathy arm window, anchored to the leader breakout
    )
    # Dormant: the same pair as ``breakout_alpha_liveness_unit`` / ``_sessions`` (read that
    # comment); ``"calendar"`` is the current behavior. The laggard scans no window of its own (it
    # is anchored on the leader's breakout date and emitted only while a leader breakout is live),
    # so <= 60 is a sanity bound.
    laggard_alpha_liveness_unit: Literal["calendar", "sessions"] = "calendar"
    laggard_alpha_liveness_sessions: int | None = Field(default=None, ge=1, le=60)
    laggard_lookback_days: int = (
        420  # calendar-day price pull: >= 200 trading bars for the SMA + return
    )

    # --- breakdown / §2.5 (core) + §3.3 (flip): the grade-aware structural de-arm ---
    # A genuine breakdown de-arms an armed entry: price logic in the detector, the grade-aware veto
    # in the assembler. Two detectors, one per grade of arm, each a risk signal carrying the grade
    # it de-arms (SignalEvent.dearm_grade), so a fast flip breakdown never shakes a core hold and a
    # core break de-arms a core hold even inside its arm_until window. Starting calibration.
    #
    # CORE: a close below the 200-day SMA is the structural break, never the first pullback (a dip
    # that holds the 200d does not de-arm). It fires only when the most recent price-vs-200d cross
    # was downward, so a chronic downtrend does not fire (invariant 7).
    breakdown_core_sma_window: int = (
        200  # the long base (200d SMA) whose close-below is the core break
    )
    breakdown_core_min_bars: int = (
        200  # below this we cannot honestly compute a 200d SMA -> decline (#9)
    )
    breakdown_core_lookback_days: int = (
        430  # calendar pull: >= 200 trading bars for the SMA + the regime scan
    )
    # FLIP: a close back below the base of the latest live 8-day breakout, the fast de-arm. It finds
    # that breakout with the volume_breakout dials (breakout_base_window / breakout_return_days /
    # breakout_alpha_liveness_days / breakout_min_return / breakout_lookback_days). A flip entry that
    # armed on another confirmation is tested against that same base, and not at all when no 8-day
    # breakout is live.
    #
    # A fired breakdown's score, set above the default risk_block_severity so a break can de-arm;
    # raising risk_block_severity above this tunes the de-arm off. The score is a fixed severity, not
    # a gauge of how deep the break is.
    breakdown_severity: float = 0.8
    # Default on: the structural de-arm. A core entry is tested against the 200-day average, a flip
    # entry against the 8-day breakout base. In the assembler a break cancels the confirmations dated
    # before it, so a breakout is never cancelled by a break dated its own bar. False disables;
    # replay.run's --breakdown-dearm / ALPHADECK_BREAKDOWN_DEARM still force it on for the backtest.
    breakdown_dearm_enabled: bool = True
    # Dormant backtest dial; the default is the current behavior. Which de-arm runs while the master
    # switch above is on: ``all`` or ``core_only`` (the 200d core de-arm runs, the 8-day flip de-arm
    # no-ops). Off entirely is ``breakdown_dearm_enabled = False``; this dial never means off.
    #
    # The gate lives in ``detect_flip``, beside the master switch: a suppressed flip breakdown never
    # enters the event stream, so it leaves no counter-case and no confidence haircut. Detector dial
    # (signals/breakdown.py).
    breakdown_dearm_scope: Literal["all", "core_only"] = "all"

    # --- insider_sell (risk): clustered discretionary open-market selling ---
    # The risk-side mirror of insider_conviction: Form 4 code-S sales, screened like the buy side
    # (10b5-1 planned out, unknown kept; issuer-self out; below-day-low set aside; implausible out,
    # reusing the buy side's dials) and clustered on the buy side's anchor-and-cohesion mechanics.
    # Counter-case and setup strength only: never a veto, never a de-arm. See docs/DETECTORS.md
    # (insider_sell) for the dials.
    #
    # Master switch, default on. The score is capped at insider_sell_max_score, strictly below
    # risk_block_severity, so a sell cluster can never withhold an arm (the ceiling test pins the
    # relation). False disables; replay.run's --insider-sell / ALPHADECK_INSIDER_SELL still force it
    # on for the backtest.
    insider_sell_enabled: bool = True
    # Cohesion window: kept (discretionary open-market) sales within this many days of the most
    # recent one count as ONE episode of selling — the buy side's cluster logic. A SEPARATE dial
    # (not reusing insider_cluster_window_days) so risk calibration never couples to conviction
    # calibration; the two sides' dynamics may diverge. [PROPOSED] prior, lab-finalized.
    insider_sell_cluster_window_days: int = 30
    # Below this cluster $ total, no signal. Selling is ROUTINE (comp-driven): the buy side's $10k
    # floor would fire on nearly every name and violate honest loudness (a chip on every row carries
    # no information). Set high enough that firing marks the exception; THE LAB DISTRIBUTION PICKS
    # THE REAL VALUE — this is a prior on the shape, not a measured threshold.
    insider_sell_min_usd: float = 250_000.0
    # "Clustered" is the load-bearing word: the (weak) sell-side literature's signal is MULTIPLE
    # insiders selling together, not one. A single-seller path (the mirror of
    # insider_strong_single_usd) is deliberately OMITTED from v1 — one big sale is exactly the
    # many-reasons case (diversification/taxes/a house). [PROPOSED] prior.
    insider_sell_min_distinct: int = 2
    # Require >= 1 senior officer/director in the cluster: officer/director sales are what the
    # literature (weakly) measures. Reuses insider_senior_role_keywords — the DEFINITION of senior
    # is one truth, not a side-specific calibration. [PROPOSED] prior.
    insider_sell_require_senior: bool = True
    # Freshness window on the cluster ANCHOR (the most recent kept sale): risk freshness is
    # DETECTOR-enforced — the assembler never ages risk signals — and a sell cluster is the first
    # event-shaped risk that needs an explicit window (dilution self-limits via maturity_date;
    # breakdown is a recomputed price state). Sales' predictive horizon is weaker/shorter than
    # buys' 180d core window; ~one quarter is the conservative middle. [PROPOSED] prior.
    insider_sell_liveness_days: int = 90
    # The ceiling, strictly below risk_block_severity: a sell cluster can never withhold an Armed
    # call, so its most is a setup-strength haircut (risk_penalty_per_signal x score), the
    # counter-case and a card chip. The ceiling test pins this relation, so lifting it is a visible
    # diff.
    insider_sell_max_score: float = 0.60
    # (reused, not new dials: insider_offmarket_below_low_frac + insider_max_plausible_txn_usd are
    # data-sanity/price truths and insider_senior_role_keywords is an identity truth — one place.)

    # --- corporate events: the 8-K item-code tape's policy map + two master switches ---
    # The SEC's item-code taxonomy is the classification (invariant 3: no NLP, no LLM on the fire
    # path). The fact_corporate_event tape stores every 8-K and its items; the two detectors
    # (signals/corporate_catalyst.py, signals/corporate_risk.py) filter to this map on read, so
    # retuning an item is a config edit that re-derives every call with no re-ingest. See
    # docs/DETECTORS.md (corporate_catalyst and corporate_risk) for the dials.
    #
    # One master switch per side, because the blast radii differ: the trigger side can warm and arm,
    # the risk side can withhold an arm on timing. Each detector no-ops until its switch is on; the
    # pure score() functions stay testable ungated. replay.run's --corporate-catalyst /
    # --corporate-risk (ALPHADECK_CORPORATE_CATALYST / _RISK) set each for the backtest. Catalyst:
    # off. Risk: on.
    corporate_catalyst_enabled: bool = False
    corporate_risk_enabled: bool = True
    # The item cut (docs/DETECTORS.md, corporate_catalyst and corporate_risk).
    # TRIGGERS (kind=CATALYST, a Key-1 conviction through conviction_kinds), behind the catalyst
    # switch:
    #   5.02 officer/director change -> type=personnel, FLIP, score 0.5, liveness 90d (a departure
    #        and a marquee hire file identically; the evidence link does the work).
    #   1.01 material definitive agreement is not in the map: it is mostly financing, not deals, and
    #        grade does not gate arming, so it is no conviction at all. It stays stored on the tape.
    # RISKS (kind=CORPORATE_RISK, ungraded, no dearm_grade; freshness enforced by the detector):
    #   3.01 listing-deficiency notice -> 0.50, liveness 180d (about an exchange cure period).
    #   3.02 unregistered equity sales -> 0.50, liveness 180d: equity sold is dilution on its own,
    #        whatever the other items.
    #   4.01 auditor change -> 0.50, liveness 180d (a governance flag with a long tail).
    #   4.02 non-reliance / restatement -> 0.80, liveness 365d: at or above risk_block_severity, so
    #        it withholds the name on timing (breakdown_severity parity).
    #   1.03 bankruptcy -> 0.90, liveness 365d (below dilution's 0.95 emission ceiling).
    #   A 0.50 item sits below risk_block_severity: a counter-case and a small haircut, no veto.
    # Items outside the map are stored on the tape and fire nothing; a later detector for one is a
    # config addition here, with no re-ingest.
    corporate_event_items: dict[str, CorporateEventItemPolicy] = {
        "5.02": CorporateEventItemPolicy(
            role=Role.ENTRY_TRIGGER,
            grade=Grade.FLIP,
            catalyst_type=CatalystType.PERSONNEL,
            score=0.5,
            liveness_days=90,
        ),
        "3.01": CorporateEventItemPolicy(role=Role.RISK_SIGNAL, score=0.50, liveness_days=180),
        "3.02": CorporateEventItemPolicy(role=Role.RISK_SIGNAL, score=0.50, liveness_days=180),
        "4.01": CorporateEventItemPolicy(role=Role.RISK_SIGNAL, score=0.50, liveness_days=180),
        "4.02": CorporateEventItemPolicy(role=Role.RISK_SIGNAL, score=0.80, liveness_days=365),
        "1.03": CorporateEventItemPolicy(role=Role.RISK_SIGNAL, score=0.90, liveness_days=365),
    }

    # --- share_creep (risk): quarterly share-count creep, the at-the-market tell ---
    # Shares outstanding rising quarter over quarter with no loud raise event: the realized-dilution
    # counterpart to dilution_clock's potential convert overhang (both emit kind=DILUTION_RISK).
    # Reads the fact_fundamentals shares series (the detector walks a fixed availability ladder and
    # never mixes concepts inside one computation). Ungraded like dilution and not a de-arm;
    # freshness is enforced by the detector. See docs/DETECTORS.md (share_creep) for the dials.
    #
    # Master switch, default on. share_creep_score sits strictly below risk_block_severity, so creep
    # can never withhold an arm (the ceiling test pins the relation). False disables; replay.run's
    # --share-creep / ALPHADECK_SHARE_CREEP still force it on for the backtest.
    share_creep_enabled: bool = True
    # The trailing window, in consecutive QoQ pairs (window+1 quarterly points, each adjacent gap a real
    # quarter): the SUSTAINED-drip prior — a persistent drip is the ATM tell; a one-off jump is usually
    # an explained discrete raise (spec fork 1, operator-confirmed). 4 pairs ≈ a trailing year of
    # quarterly prints. [PROPOSED] prior, lab-finalized.
    share_creep_window_quarters: int = 4
    # The cumulative % rise over the window that fires. Routine SBC dilution runs ~2-5% a year; an
    # active ATM drains ~10-30% a year, so 10% over the trailing window is clearly above routine
    # comp creep.
    share_creep_cum_min_pct: float = 10.0
    # The single-pair absurdity ceiling: a quarter-over-quarter rise at/above this is NOT creep — it is
    # a forward split, a recap/merger, or an XBRL scale artifact (measured rampant on the real basket:
    # a literal 1-share row, thousands-vs-units errors reading +100,000%). The detector DECLINES the
    # window rather than mislabeling a structural event as ATM drainage. [PROPOSED] prior.
    share_creep_pair_ceiling_pct: float = 100.0
    # Freshness window on the series ANCHOR (the newest point's ``filed`` date) — detector-enforced,
    # the insider_sell precedent. ~One filing cycle + the 10-K lag tolerance: a quarterly series whose
    # newest print is older than this has gone dark (delinquent/stopped filer) and asserts nothing
    # about TODAY's issuance. [PROPOSED] prior.
    share_creep_liveness_days: int = 150
    # Flat moderate score (the 0.50 of the moderate 8-K risk items), strictly below
    # risk_block_severity: slow dilution is a counter-case and a setup-strength haircut, never a
    # timing veto. The ceiling test pins this relation, so lifting it is a visible diff.
    share_creep_score: float = 0.50

    # --- activist_stake (Key 1): the SC 13D activist-stake conviction ---
    # A new SC 13D about a basket member: an outside party crossed 5% with intent to influence. The
    # form type is the fire decision (invariant 3: no NLP, no cover parse to fire). 13D-family
    # originals fire a CORE Key-1 conviction (grade fixed in the detector); a 13G (passive) is
    # stored on the fact_activist_stake tape but fires nothing; an amendment (/A) never re-anchors a
    # fire, since an increase, a sell-down and an exit all file as /A. Like every conviction it
    # warms; arming still needs a co-located confirmation. See docs/DETECTORS.md (activist_stake)
    # for the dials.
    #
    # Master switch, default on. The _is_misattributed screen (self-filed and under 5%) keeps
    # mis-attributed filings from firing, per subject rather than per accession. False disables;
    # replay.run's --activist-stake / ALPHADECK_ACTIVIST_STAKE still force it on for the backtest.
    activist_stake_enabled: bool = True
    # Score parity with catalyst_conviction's _CORE_SCORE (0.9): a filed >5%-with-intent stake is a
    # binding, verifiable commitment — the theme analog the catalyst family already prices at 0.9.
    # [PROPOSED] prior, lab-finalized.
    activist_13d_score: float = 0.9
    # Liveness anchored on the ORIGINAL 13D's filed date. The activist literature measures the
    # abnormal-return window in months from the filing; 180d = the conservative low end, and parity
    # with the insider CORE window (insider_core_alpha_liveness_days) — the same "informed party
    # committed capital" economics. >= conviction_hold_threshold_days (90), so an armed 13D entry
    # correctly reads hold-and-build, not flip-only. [PROPOSED] prior, lab-finalized.
    activist_13d_liveness_days: int = 180
    # The 13G->13D switch enrichment's minimum gap (days between the earliest prior 13G by the same
    # filer and the firing 13D). A 13G and a 13D filed a day or two apart is a re-classification,
    # not a passive-to-active escalation. The switch only enriches an already-firing CORE 13D's
    # label and provenance; it never changes the fire, grade or score, so this dial cannot flood.
    activist_switch_min_gap_days: int = 30
    # --- activist exit termination ---
    # Default on. A fired 13D terminates when a later 13D-family /A, filed after the fire anchor,
    # with ``valid_from <= asof`` and BY THE SAME FILER as the anchor, reports a present
    # ``pct_owned < 5.0``: the holder dropped below 5%. The fire then returns None instead of
    # staying live the full ``activist_13d_liveness_days``. Only that path terminates: another
    # activist's /A, a self-filed /A, a NULL pct and an increase or above-5% /A never do
    # (invariant 9). ``pct_owned`` is a fire input on this exit side only. ``score`` guards on this
    # flag; False disables.
    activist_exit_terminates: bool = True
    # --- the holder screen ---
    # Anyone above 5% who is not passive files a 13D: parent companies, founders, CEOs and the
    # sponsors who keep control after a SPAC listing too, and none of them is an outside party
    # committing new capital. On: a 13D-family original does not anchor a fire when (a) any filer
    # row of the same filing reports ``pct_owned >= activist_control_pct`` (a control holder), or
    # (b) any of its filers is an officer or director of the subject: its ``filer_cik`` matches a
    # ``rpt_owner_cik`` on the subject's own Form 4 rows whose ``insider_role`` names one of
    # ``activist_insider_role_keywords``, dated no earlier than ``activist_insider_lookback_days``
    # before the 13D (and public by the evaluation). A "10% owner"-only role names none of them and
    # keeps firing. A missing pct or an unresolved CIK never screens (invariant 9). A screened
    # filing stays on the tape and in the evidence, labeled "control holder" / "insider"; it only
    # stops firing. False disables the screen.
    activist_affiliate_screen: bool = True
    # A filer row at or above this percent of class is a control holder (a majority owner). Operator-approved.
    activist_control_pct: float = 50.0
    # The words that make a Form 4 ``insider_role`` an OFFICER or DIRECTOR role (case-insensitive substring,
    # the ``insider_senior_role_keywords`` matching). Broader than that set on purpose: it asks "is this
    # person an officer or director of the company?", not "how senior?" — so a chair, an EVP or a general
    # counsel counts. The Form 4 parser stores the officer title when one is given, else the checked boxes
    # ("Director", "Officer", "10% owner"); "10% owner" contains none of these words, so a 10%-owner-only
    # filer keeps firing. A title the list misses keeps firing too — the safe side (today's behavior).
    activist_insider_role_keywords: frozenset[str] = frozenset(
        {
            "director",
            "officer",
            "chief",
            "ceo",
            "cfo",
            "coo",
            "president",
            "chair",
            "vp",
            "secretary",
            "treasurer",
            "general counsel",
            "controller",
        }
    )
    # How far BEFORE a 13D's filing date a Form 4 may be dated and still make its filer an insider (a Form 4
    # dated after the 13D always counts once it is public). Anchored on the 13D, never on asof, so a screened
    # filing can never come back to life late in its window. 30 days covers the measured pattern — the 13D
    # accompanies the award / conversion / purchase its filer reports on Form 4 (9 of the 11 measured insider
    # filers came with only code A or C awards and conversions) — and keeps the call view's Form 4 read
    # floor where it is today (``activist_13d_liveness_days`` + this = 210 days, the insider detectors' own
    # horizon), so no other detector reads a different Form 4 window. [PROPOSED] — widening it widens the
    # call view's insider read (``tests/signals/test_horizons.py`` names the new bound).
    activist_insider_lookback_days: int = 30

    # --- Workbench scoring: pip-bucketing cutoffs, pre-registered, not fit to the seed ---
    # The 0-4 pip meters score each basket name from the point-in-time facts (re-derived on read).
    # Every cutoff rests on what the metric means in absolute terms (docs/WORKBENCH_SCORING.md).
    # Each tuple is the inclusive lower bound for the 1/2/3/4-pip bars.
    #
    # PURITY = % of revenue or business that is the theme (exposure concentration). 80 = the
    # conventional pure-play bar; 50 = majority; 25 = a clearly material segment (well above the
    # ~10% SEC reportable-segment floor); 10 = the floor of relevance. Not discounted for
    # pre-revenue (runway and dilution carry funding risk).
    purity_pip_pct: tuple[float, float, float, float] = (10.0, 25.0, 50.0, 80.0)
    #
    # RUNWAY = months of funding at the current burn (cash / (quarterly_burn / 3)), a funding-risk
    # gauge. Raises typically land ~12-18 months out; under 6 signals distress; 24 or more is about
    # two raise cycles of cushion. A cash-generative name (burn <= 0) reads max. The revenue-vs-burn
    # refinement is in docs/WORKBENCH_SCORING.md.
    runway_pip_months: tuple[float, float, float, float] = (6.0, 12.0, 18.0, 24.0)
    #
    # CATALYSTS = density of LIVE catalysts (live = valid_from within the catalyst's liveness horizon — the
    # SAME window the back half uses). Grounded in count + the existing core-vs-flip grade: a single binding
    # (core) catalyst = 2 pips, denser than a single provisional (flip) one = 1 pip; >= multi -> 3 pips;
    # >= dense -> 4 pips (a rich surface). Deliberately strict — a lone DOE award is not a dense surface.
    catalyst_pip_multi_count: int = 2  # >= this many live catalysts -> 3 pips
    catalyst_pip_dense_count: int = 3  # >= this many live catalysts -> 4 pips (a rich surface)
    #
    # DILUTION = convert-overhang PRESSURE (more pips = more RISK — opposite polarity to the others; the
    # visual distinction is a Slice-4 display concern). Bars are the RAW overhang % (the shared
    # dilution_clock.overhang_pct, NOT backed out of the clamped risk severity); the 4-pip "severe" bar
    # REUSES dilution_overhang_severe_pct (25.0) above — one place. A name with converts below the 1-pip bar
    # reads 0 pips (a clean low reading); NO convert fact reads "-" (not 0 — no fake zeros).
    dilution_pip_pct: tuple[float, float, float] = (
        2.0,
        8.0,
        15.0,
    )  # 1/2/3-pip; 4-pip = the severe dial
    #
    # NOTE the archetype-recommendation cutoffs are GONE (Business-Type M1): the size-derived
    # leader/high_beta/lotto tier was never adopted (486/494 members unset, measured 2026-08) — the
    # market-cap FIGURE stays first-class on every scored row, and "what a name IS" now derives from
    # the SIC maps in securities/business_type/ (operator-editable, master-level).
    #
    # The uniform CASH-RUNWAY basis is a RATIFY-TIME convention (applied when cash_usd is ratified), NOT
    # enforced in the scorer (which trusts cash_usd as ratified). Documented here as the single canonical
    # statement the ratify CLIs + docs reference.
    cash_runway_basis: str = (
        "cash + equivalents + all marketable securities (current and noncurrent)"
    )

    # The LLM-seam operational dials (llm_model / llm_max_tokens / llm_timeout_s + the decompose_* siblings)
    # moved to `domain/settings.py` (the env-overridable Settings), with their rationale comments verbatim:
    # they are OPERATIONAL knobs an operator should change with an env edit, not trust-validated call-engine
    # tuning. Everything above stays here, deliberately NOT env-overridable — the file boundary is the line.

    @model_validator(mode="after")
    def _bar_window_units(self) -> "CallConfig":
        """The bar-window unit and session-count pairs move together, checked at config time so a
        bad edit or overlay fails at import or ``apply_overlay``, never inside a detector.
        ``"sessions"`` without a count has no window end; a count under ``"calendar"`` would change
        nothing.
        """
        for family in BAR_WINDOW_FAMILIES:
            unit = getattr(self, f"{family}_alpha_liveness_unit")
            sessions = getattr(self, f"{family}_alpha_liveness_sessions")
            if unit == "sessions" and sessions is None:
                raise ValueError(
                    f"{family}_alpha_liveness_unit='sessions' needs {family}_alpha_liveness_sessions "
                    "(the number of sessions the window gives)"
                )
            if unit == "calendar" and sessions is not None:
                raise ValueError(
                    f"{family}_alpha_liveness_sessions={sessions} is read only when "
                    f"{family}_alpha_liveness_unit='sessions'; under 'calendar' it would change nothing"
                )
        return self

    @property
    def own_conviction_kinds(self) -> frozenset[Kind]:
        """Name-sourced ("own") convictions — the theme conviction is a basket-level FALLBACK, not "own".
        Used at the three M5b decision sites (broadcast eligibility / the `is_own` ranking axis / the
        `theme_armed` flag) so a future conviction kind added to `conviction_kinds` inherits "own"
        automatically — the through-line (factor on the property, never a hardcoded kind literal).
        """
        return self.conviction_kinds - {Kind.THEME_CONVICTION}


DEFAULT_CONFIG = CallConfig()


# --- the policy fingerprint -----------------------------------------------------------------------
# ``config_hash`` fingerprints the dials the assembler ran with; it is stamped on each ``calls``
# row. It lives beside the dials it hashes so the two cannot drift apart. Its scope is
# ``CallConfig`` alone: ``ExtractorConfig`` never reaches the assembler. The canonical form is part
# of the contract: the backtest's run manifest reproduces it and a test pins it.
#
# Why a hand-written walk: ``model_dump`` renders a frozenset in set-iteration order, which depends
# on PYTHONHASHSEED, so the one-liner hashes differently in every process. A set is sorted; a list
# or tuple keeps its order (the pip ladders are ordered thresholds); dict keys are sorted; nested
# models recurse by field name; enums render as their wire value. An unhandled type raises rather
# than falling back to ``str()``, whose object repr embeds a memory address, so a new dial of an
# exotic type fails the suite here.

_HASH_PREFIX_LEN = 8  # the display prefix: long enough to disambiguate by eye, short enough to read

_CANONICAL_SCALARS = (str, bool, int, float)


def _canonical_config(value: object) -> object:
    """``value`` in a form whose JSON serialization is stable across processes. See the block comment."""
    if value is None or isinstance(value, _CANONICAL_SCALARS):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, BaseModel):
        return {n: _canonical_config(getattr(value, n)) for n in sorted(type(value).model_fields)}
    if isinstance(value, (set, frozenset)):
        # sorted by the canonical element's own JSON text, so a set of enums, strings or numbers all order
        # deterministically and a mixed set can never raise a TypeError on a cron night
        return sorted(
            (_canonical_config(v) for v in value),
            key=lambda e: json.dumps(e, sort_keys=True),
        )
    if isinstance(value, (list, tuple)):
        return [_canonical_config(v) for v in value]  # ORDER PRESERVED — a ladder is ordered
    if isinstance(value, dict):
        return {str(k): _canonical_config(value[k]) for k in sorted(value, key=str)}
    raise TypeError(
        f"config_hash: no canonical form for {type(value).__name__} — add one deliberately rather than "
        "letting it fall back to a repr (an object repr embeds a memory address and would make the "
        "fingerprint differ every process)"
    )


def config_hash(cfg: CallConfig) -> str:
    """The sha256 fingerprint of ``cfg``: 64 lowercase hex chars. Pure: no clock, no DB, no I/O.

    Stamped on each ``calls`` row beside the card, never inside it. The recipe, which the backtest's
    manifest reproduces: ``_canonical_config(cfg)``, then ``json.dumps`` with ``sort_keys=True`` and
    compact separators, UTF-8, sha256, lowercase hex.
    """
    blob = json.dumps(_canonical_config(cfg), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def short_hash(full: str | None) -> str | None:
    """The 8-char display prefix of an already-computed config hash, or ``None`` for ``None``.

    Every surface that shows a short policy hash composes it here, so the slice lives in one place;
    the full hash still rides the wire (invariant 6).
    """
    return None if full is None else full[:_HASH_PREFIX_LEN]


class ExtractorConfig(DomainModel):
    """The scoring-fact extractor's detector dials (Slice hybrid-1) — kept here, never hardcoded in the
    extractor, under the same no-magic-number discipline as ``CallConfig`` (a behavioral guard proves a
    changed dial changes a flag). Starting calibrations against the seed oracle, not claims of precision.
    """

    # YTD detector: a cash-flow period whose span exceeds this is a year-to-date column, not a
    # quarter, so the quarter must be derived (YTD - prior period). A clean fiscal quarter is ~89-92
    # days.
    quarterly_span_max_days: int = 100
    # the quarter's lower bound: a burn is AUTO only when it spans
    # quarterly_span_min_days..quarterly_span_max_days (inclusive), native or derived; outside it
    # the value is offered flagged ``burn-span``.
    quarterly_span_min_days: int = 80
    # one-time detector: a non-routine operating line (accrued or settlement; not routine working
    # capital like inventory, AR or trade AP, and not a non-cash add-back) whose magnitude is at
    # least this fraction of |operating cash use| is anomalous and flagged for ratification (the
    # operator decides whether to back it out). Routine working-capital swings are excluded by
    # category, not by size.
    one_time_line_fraction: float = 0.70
    # corroborating keyword class for the located passage (never a specific item): a one-time line
    # whose label matches strengthens the flag and anchors the passage.
    one_time_keywords: tuple[str, ...] = (
        "settlement",
        "milestone",
        "litigation",
        "impairment",
        "nonrecurring",
        "one-time",
        "contribution",
    )
    # A quarter that generated cash while its year-to-date pace burns
    # (``burn <= 0 < ytd_quarterly_burn``) is ``possible-one-time`` too, its sentence naming both
    # figures and its passage on the year to date's printed operating-cash-flow line. An inflow
    # booked in net income moves no reconciliation line, so the line rule above cannot see it.
    # Ships off: on, an applied
    # AUTO value of this shape becomes a queued flag, where ``domain/burn_pace.py`` keeps the pace a
    # visible caveat, never a queued flag; turning it on is the user's decision. The pace caveat is
    # the same either way.
    one_time_cash_positive_quarter: bool = False
    # cash composition: when a filer also reports the combined
    # ``CashCashEquivalentsAndShortTermInvestments`` on the cash date, cash plus the short-term
    # investments read must equal it within this fraction, else the value is flagged
    # ``investments-unreconciled``. Two tags of one balance sheet differ only by rounding.
    investments_reconcile_tolerance: float = 0.005
    # the burn pace check (``domain.burn_pace.pace_divergence``): a visible caveat on the applied
    # value, never a flag, never a tier change. The latest quarter's burn is "divergent" from the
    # year-to-date quarterly pace when it is under pace_ratio_low or over pace_ratio_high times the
    # pace. Opposite signs are their own reading.
    pace_ratio_low: float = 0.5
    pace_ratio_high: float = 2.0
    # the longest span a year to date can have and still be a FISCAL year to date (52-53-week years run to 371
    # days): a longer row (a development-stage company's inception-to-date column) is never read as a pace.
    pace_ytd_max_days: int = 371
    # a quarter derived across filings: an earlier year to date of the same tag whose start lies at
    # most this many days from the year to date's own (a 52/53-week year). Shapes a flag's offer
    # (``ytd-derived-across-filings``), never a tier.
    ytd_start_slack_days: int = 7

    # --- the AUTO cases (docs/PLATFORM_EXTRACTION.md, "What the machine applies from a filing's own
    # inline XBRL"). One dial per case; each off gives the FLAG-only offer it replaced. ---
    # A share count read from the cited 10-Q/10-K's own inline-XBRL cover is AUTO when the cover
    # tags its counts at one as-of date (on or after the period end, not after the filing date),
    # every count is a plain class of common stock, and their sum is within this fraction of the
    # same filing's EPS share base (basic weighted average of the cited period). The same bound
    # narrows ``class-outside-eps`` to a cover sum MORE than it above the base. None: off (the
    # inline cover is offered, never applied). The figure compared is the classes weighted by the
    # filing's own words (``ingest.edgar.class_economics``); a gap past it is
    # ``eps-base-disagrees``.
    cover_eps_tolerance: float | None = 0.02
    # A token class: a cover class of at most this many shares AND under
    # ``token_class_max_fraction`` of the weighted total, whose economics the filing does not state,
    # is left out of the count and named in the note, never weighted.
    token_class_max_shares: int = 1_000
    token_class_max_fraction: float = 0.00001
    # A cash-and-burn candidate read from the cited document because companyfacts is behind is AUTO
    # when it is the registrant's own undimensioned figures and every AUTO check passes on them, the
    # one-time check on reconciliation lines of the offered quarter itself (derived like the
    # quarter); two quarters behind, the previous 10-Q's own year to date is read (one more
    # document). False: always FLAG ``companyfacts-behind``.
    cash_auto_companyfacts_behind: bool = True
    # ``DebtSecuritiesCurrent`` / ``DebtSecuritiesNoncurrent`` are counted like the other short- and
    # long-term investment tags. False: only named in a FLAG's note.
    debt_securities_counted: bool = True
    # The aggregate working-capital line (``IncreaseDecreaseInOperatingCapital``) is routine working
    # capital, never a ``possible-one-time`` line. False: it can trip the flag.
    operating_capital_routine: bool = True
    # The cash-composition guards. Equity: an investment tag (``_STI`` / ``_LT_MARKETABLE``) whose
    # value equals a same-dated equity-securities balance of the registrant is not counted, and the
    # note names both. False: counted.
    investments_equity_guard: bool = True
    # Statement: given the raw document, a counted investment tagged outside the statement tables
    # (those holding the cash fact or a balance-sheet total on the cash date) and only in a
    # deferred-tax table is not counted, flagged ``investments-unconfirmed`` when that lowers the
    # figure. False: counted.
    investments_statement_guard: bool = True

    # --- annual-cover shares (the dark names; ingest/edgar/annual_shares.py) ---
    # The window AFTER the located cover instruction searched for the count: the instruction
    # sentence ends and the count follows within a sentence or a short per-class table.
    annual_cover_segment_chars: int = 900
    # A chosen count older than this (days, aged against the request's `today`) wears `stale-cover` —
    # mirroring the FE's ">~6mo old" `.wb-stale-shares` badge (`staleSharesMonths`), so the backend
    # flag and the UI badge tell ONE staleness story rather than two.
    annual_stale_cover_days: int = 183
    # The implausibility floor: a WINNING value below this is emitted WITH `implausible-count`,
    # never suppressed (invariant 9: a suppressed value is worse than a flagged one).
    annual_implausible_floor_shares: float = 1_000.0
    # The ADS-ratio absurdity bound: a parsed ratio above this is read only when its words AND its
    # digits state it and agree ("thirty two thousand and five hundred (32,500)"); otherwise it is
    # UNREAD (suppress), never applied.
    annual_ads_ratio_max: int = 1000
    # ...and nothing above this hard ceiling, or below this floor (an ADS of a thousandth of a
    # share), is read at all.
    annual_ads_ratio_ceiling: int = 100_000
    annual_ads_ratio_floor: float = 0.001
    # The annual share-count rule (``domain.platform_values.annual_shares_auto_eligible``): the
    # machine writer applies an annual-cover count whose only flags are the annual ones
    # (`annual-cover`, `stale-cover`) when its own as-of date is at most this many days before today
    # (market clock); an older one still waits for the steward. 400 is about one annual cycle plus
    # the 20-F filing lag.
    annual_shares_auto_max_age_days: int = 400
    # The age limit: a share count whose own as-of date is more than this many days before today is
    # never offered (``ingest.edgar.share_age``: the candidate keeps the old count in its note and
    # passage, no value, flag ``no-current-sec-count``), and a value already shown that passes it is
    # listed for the steward (``past-age-limit``), never dropped.
    shares_max_age_days: int = 548
    # The 6-K reader: how many documents of one inline-XBRL 6-K may be fetched while looking for its
    # tagged share counts (``ingest.edgar.interim_6k``), after its index headers. The cap bounds a
    # filing whose header lists several exhibits.
    interim_scan_max: int = 2

    # --- annual-statements runway (Retrieval Slice A — ingest/edgar/annual_runway.py) ---
    # Stale-runway threshold: an annual filer's burn reading is inherently up to ~a year old between
    # filings, so the shares-style ~6-month bar would cry wolf on EVERY name (honest loudness — a flag
    # true of every row carries no information). 550 days ≈ one annual cycle + a filing-lag allowance:
    # only a name whose newest operating-cash reading is older than even the annual rhythm allows wears
    # `stale-runway` (a delinquent or stopped filer). PROPOSED dial (spec §Open dials), not measured.
    annual_stale_runway_days: int = 550
    # --- exhibit statement source (Retrieval Slice A-2 — ingest/edgar/statement_sources.py) ---
    # The cost-thread cap on how many EX-99 exhibit documents one filing may FETCH while hunting the
    # financial statements (a 40-F carries 90-110 documents; the EX-99 family alone ran 7-8 on every
    # measured name, most of them tiny certifications). Candidates are ordered unknown-size-first then
    # LARGEST-first before capping (a statements exhibit is a big document; certifications are tiny),
    # so the cap sheds the boilerplate tail, never the statements — and every skipped candidate is
    # LOGGED (a bounded scan is never a silent one). Each fetch is cache-first under the immutable
    # forms/ prefix, so the cost is paid once per accession, ever.
    exhibit_scan_max: int = 6


DEFAULT_EXTRACTOR_CONFIG = ExtractorConfig()
