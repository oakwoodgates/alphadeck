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


#: F4 — the BAR-DRIVEN families whose entry window may count in market sessions instead of calendar days
#: (operator decision 2026-10-30). Each carries ``<family>_alpha_liveness_unit`` + ``_sessions`` beside its
#: ``<family>_alpha_liveness_days``. Disclosure-driven windows (insider, 13D, 8-K, catalyst) are deliberately
#: absent: they stay calendar days.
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
    # THEME_CONVICTION (M5b) is a Key-1 conviction so the existing co-location arming "just works"; it is
    # an operator-ratified, thesis-level FALLBACK (the weaker key, capped at flip). Distinguish it from
    # name-sourced convictions via `own_conviction_kinds` (below) — never a hardcoded {INSIDER, CATALYST}.
    # ACTIVIST_STAKE (Band 03 S5) joins as a name-sourced conviction: membership here is what wires
    # co-location arming + the own_conviction ranking with zero assembler edits — INERT until its
    # master switch (activist_stake_enabled below) flips, since no event of the kind enters the
    # stream while the detector no-ops.
    conviction_kinds: frozenset[Kind] = frozenset(
        {Kind.INSIDER, Kind.CATALYST, Kind.THEME_CONVICTION, Kind.ACTIVIST_STAKE}
    )
    confirmation_kinds: frozenset[Kind] = frozenset({Kind.TECHNICAL_BREAKOUT, Kind.LAGGARD})

    # --- risk-veto (§2) ---
    risk_block_severity: float = (
        0.7  # a fired risk signal with score >= this withholds the Armed call
    )

    # --- confidence (§7) ---
    single_detector_cap: float = 0.80  # a one-detector call never reads "high"
    risk_penalty_per_signal: float = 0.10  # confidence cut per active risk signal (scaled by score)

    # --- dilution severity (used by the dilution detector in M4a) ---
    # gross overhang (% of shares outstanding) at/above which a convert overhang scores as SEVERE — the
    # "what overhang counts as severe" knob (STARTING calibration). HIMS's ~6% lands well below it.
    dilution_overhang_severe_pct: float = 25.0
    # The SEVERITY SCALE a severe (>= dilution_overhang_severe_pct) overhang scores to — the "how loud is
    # a severe dilution" knob. DECOUPLED from two neighbors it must not be confused with: risk_block_severity
    # (the UNIVERSAL veto threshold — a score >= it withholds the Armed call) and dilution_overhang_severe_pct
    # (the "what overhang counts as severe" knob). Before this dial the severity math multiplied by
    # risk_block_severity, so retuning the veto dial silently rescaled EVERY dilution score AND a >= severe
    # overhang landed EXACTLY on the >= gate with zero margin. Set ABOVE risk_block_severity (0.70) so a
    # severe overhang clears the veto gate WITH MARGIN. [PROPOSED] 0.80 — the operator confirms the exact
    # value. (The detector additionally caps the emitted score at 0.95, dilution's ceiling.)
    dilution_severe_score: float = 0.80

    # --- insider_conviction (Key 1) — grade rule (§3); STARTING calibration, not precision ---
    # cohesion window: open-market buys within this many days of the most-recent buy count as ONE
    # cluster (so unrelated buys months apart aren't fused). ~7-30d is the standard insider-cluster
    # window in the literature; 30 is the conservative upper end (UNH's CEO+CFO+director buys span
    # 3 days, well within it). How long a fired cluster stays LIVE is the graded alpha-liveness window
    # below, not this window.
    insider_cluster_window_days: int = 30
    insider_min_usd: float = 10_000.0  # below this open-market total, no signal
    insider_core_min_distinct: int = 2
    insider_core_min_usd: float = 100_000.0
    # A single strong open-market buy by a senior insider also warms as CORE (e.g. HIMS: one
    # director, ~$1.2M). This high floor is the discriminator for the single-buy path.
    insider_strong_single_usd: float = 500_000.0
    insider_senior_role_keywords: frozenset[str] = frozenset(
        {"chief executive", "ceo", "chief financial", "cfo", "president", "director", "officer"}
    )
    # --- what counts as an OPEN-MARKET purchase (§3) — STARTING calibration ---
    # SEC transaction code 'P' is "open market OR PRIVATE purchase" — it is NOT a synonym for open-market.
    # A primary-market subscription (an IPO allocation, a PIPE, a private placement) by a pre-IPO holder /
    # crossover fund files as code P at the OFFER price, which sits BELOW the stock's public trading range
    # that day. Counting it as open-market insider conviction inflated the call (PBLS: RA Capital's $394M
    # IPO subscription at $20 vs a $29.65-$34.47 tape → a fake half-billion CORE). We recover the intent of
    # the Lakonishok-Lee open-market literature by cross-checking each buy's price against the security's
    # OWN EOD low for that day — the only structured field that separates a subscription from an open-market
    # buy (code P alone cannot). A buy priced this fraction or more BELOW the day's actual low did not
    # transact on the open market → it does NOT feed conviction (it STAYS in fact_insider_txn + the display
    # tape; only the CALL skips it). Recall-safe by construction (#9): no price bar for the day → KEEP
    # (never silently drop); a genuine open-market print is within the day's [low, high], so this cannot
    # exclude one: a split since the buy restates the bar (a reverse split UP), and ``price_scale`` puts the
    # as-traded price on the tape's scale first (``domain.splits.tape_scale``).
    insider_offmarket_below_low_frac: float = 0.10
    # The ABOVE-high mirror (rule ``2026-12-insider-non-common-and-above-high``): a code-P buy whose as-traded
    # price, put on the tape's scale (``price_scale``), exceeds the day's own EOD high by more than this fraction
    # did not transact on the open market for this line (a placement of another instrument at $1,000 a share
    # against a ~$5 common; a mis-keyed price) → it does not feed conviction (it stays stored and on the tape).
    # Set aside only when the scaled price is MORE than (1 + frac) x the high: 1.0 = more than double the high.
    # Recall-safe (#9): no price, no bar or no high for the day → KEEP; a filing-night row is not judged.
    # SPLIT-LIST DEPENDENCE: a split the bars were adjusted for is undone only when the split list carries it
    # (S2, ``domain.splits.tape_scale``). A FORWARD split missing from the list leaves the pre-split bars
    # restated DOWN against an unscaled as-traded price, so a genuine buy before it reads as k x the high: a 2:1
    # split sits exactly at the 1.0 boundary (kept, the test is strictly greater), a 3:1 or larger would be set
    # aside. That residual is why the fraction is wide; the stale-split monitors own the list's completeness.
    # Display mirror: ``signals.display.insider_flow.OFFMARKET_ABOVE_HIGH_FRAC`` (pinned equal by a test).
    insider_offmarket_above_high_frac: float = 1.0
    # A single insider "purchase" above this $ is not a personal open-market conviction buy: it is bad
    # source data (CNBX: a $100,000/share price → a $2 TRILLION row) or a strategic/primary block — either
    # way a physically-implausible number must never reach the call (#3). Set FAR above any real single
    # insider buy (the largest plausible in-universe is ~$300M) and above any split-inflated as-filed price,
    # so it catches only the absurd. Belt-and-suspenders to the below-low check (which misses garbage-HIGH
    # prices and any name with no price bar). Excluded rows are KEPT in history; only conviction skips them.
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
    # --- 10b5-1 planned-BUY weight (Band 03 S2c) — a DORMANT dial; 1.0 IS today ---
    # Scales a KEPT planned buy's (``aff_10b5_1 IS TRUE``) $ contribution to the cluster total; the buy
    # stays PRESENT for the distinct-insider / senior / anchor logic iff the weight is > 0 (0.0 = a
    # full screen — the buy drops from the survivor set entirely, so the anchor moves). There is NO
    # buy-side 10b5-1 screen today, so the 1.0 default reproduces today byte-for-byte (the golden
    # suite pins it — `x * 1.0` is IEEE-exact and the fold order is unchanged). Tri-state honored:
    # only an explicit True weighs; ``None`` (the pre-Dec-2022 norm) / ``False`` weigh 1.0 — unknown
    # is never asserted "planned" (#9). Flipping this is a later MEASURED, operator-signed config
    # decision (the insider_sell precedent), never a code change. Bounded [0, 1].
    insider_10b5_1_buy_weight: float = Field(default=1.0, ge=0.0, le=1.0)

    # --- catalyst_conviction (Key 1 for theme/catalyst theses, #10) — STARTING calibration ---
    # Catalyst liveness is the catalyst's relevance HORIZON, NOT grade-coupled (unlike insider, where a
    # weak buy is genuinely both low-conviction and fast-decaying). For a catalyst, grade sets categorical
    # call strength while liveness = how long the edge persists = the agreement's own term (period of
    # performance), taken from the structured record where present (e.g. an OKLO DOE OTA -> 2029-07-01),
    # else this default. A flat number misfit both ends (the OKLO OTA decayed too fast at flip-30; LEU's
    # multi-year HALEU missed co-location by 48d at core-365). A long standing horizon slightly overstates
    # conviction freshness — fine for now: arming still needs a co-located FRESH breakout, and the
    # decay-with-age refinement (CALL_LOGIC §7 roadmap) tempers it later.
    catalyst_default_horizon_days: int = 365  # fallback when no agreement term is published
    # A CAP on a PUBLISHED term — `None` means no cap, which is today's behavior exactly (prod
    # byte-identical, every golden holds). DORMANT, on the `insider_10b5_1_buy_weight` precedent: land
    # the dial at today's value, measure it on the lab, flip only on a pre-registered pass plus the
    # operator's sign-off.
    #
    # WHY THIS DIAL AND NOT THE DEFAULT ABOVE. Phase 1 (2026-09-18) swept `catalyst_default_horizon_days`
    # across 90/180/365/540/730 over a year of tape and every point was BYTE-IDENTICAL — pooled and, in
    # the post-hoc re-read, on its own `key1_source=ratified_catalyst` slice too (46 episodes, the same
    # -38.465% median at all five settings). The reason is structural rather than statistical: that dial
    # is a FALLBACK, read only when a fact publishes no `horizon_end`, and every catalyst fact on the
    # tape publishes one. The dial that can actually move a catalyst's liveness is therefore a cap on the
    # published term — which is also the real policy question: a DOE OTA whose period of performance runs
    # to 2029 buys a 1,140-day signal-validity window off one event (counted from the date the award was
    # recorded), and whether an edge survives that long is exactly what a timing platform should be able
    # to ask.
    #
    # THE ASYMMETRY IS DELIBERATE: the cap binds only the PUBLISHED branch, so with a cap of 90 a
    # five-year agreement is live for 90 days while a term-less catalyst is still live for the 365-day
    # default. Those are two different statements — "we do not believe the edge outlives 90 days" and
    # "we do not know this agreement's term" — and they have a dial each. Capping both with one number
    # would conflate them and make a sweep of either uninterpretable.
    catalyst_max_horizon_days: int | None = None  # None = no cap (today)

    # --- theme_conviction (Key 1 FALLBACK for theme theses, M5b) — STARTING calibration ---
    # An operator-ratified, thesis-level theme conviction expires on its operator-set horizon (the
    # belief must be re-ratified to stay live — no zombie narratives). When the ratification carries no
    # explicit horizon_end, liveness runs to this default. ~12 months: a structural sector narrative is
    # slower than a single catalyst but should be re-ratified yearly. A tunable dial (docs/DETECTORS.md,
    # theme_conviction; it is the upper bound /
    # default / re-ratification cadence). Liveness is decoupled from grade, exactly like a catalyst.
    theme_conviction_default_horizon_days: int = 365

    # --- revenue_acceleration (§2.2, Key 1) — the structural conviction behind the 5–10x breakout (R6/R8) ---
    # The detector fires when YoY revenue growth's quarter-over-quarter ACCELERATION flips strictly positive
    # after being <= 0 (a_q = g_q − g_{q-1} crosses up), with a FLOOR on g_q so a flip off a collapse into a
    # still-tiny base doesn't fire. 10% = a clearly-material growth rate (well above noise), the R6-ratified
    # floor. Grade is CORE, fixed in the detector (a fundamental inflection earns core — R6, not a config dial).
    revenue_accel_min_yoy: float = 0.10
    # A MAGNITUDE floor on the ACCELERATION itself (a_q = g_q − g_{q-1}, in YoY-growth points): below this a
    # positive flip is noise, not a re-acceleration. Distinct from revenue_accel_min_yoy, which floors the
    # LEVEL (g_q) — this floors the CHANGE (a_q). UNH's real 2025/2026 prints re-accelerated by +0.4pp then
    # +0.07pp (YoY 12.2% -> 12.3%) and fired a CORE conviction reading "+12% up from +12%" (measured 2026-08).
    # 2pp (0.02) is the STARTING floor: it cuts the sub-2pp noise tail (5/86 live sig-lab fires — UNH, LQDT,
    # BAH, RSI, LFST, all <= 1.5pp) while keeping every real inflection (HIMS +34pp, COIN +59pp, ...). A fixed
    # POINTS floor, deliberately scale-blind: a relative floor mishandles the g_prev <= 0 turns, which are the
    # strongest signals. Set 0.0 to restore the pre-floor "any positive flip fires" behavior. Calibration dial.
    revenue_accel_min_accel: float = 0.02
    # Liveness = how long the inflection edge stays relevant, anchored at the inflection quarter's FILED date,
    # DECOUPLED from grade (R8 — like a catalyst, unlike insider). 180d ≈ two quarters: the edge persists into
    # the next print, and a co-located breakout within ~6 months still arms on it. STARTING calibration.
    revenue_accel_alpha_liveness_days: int = 180
    # RULE (c) — the CITED QUARTER's maximum age at knowability (operator sign-off 2026-10-22, docs/DETECTORS.md):
    # revenue acceleration may NOT fire on a quarter whose period ended more than this many days before the
    # date its number first became knowable (``knowable_from``, D3a). A 10-Q/10-K that RESTATES a year-old
    # comparative makes that old quarter's number new knowledge at the later filing (D3a rule (a): exact
    # equality), and it fired as if it were fresh — MEASURED in the editions preview (2026-10-22): 10 Edition-1
    # triggers on 9 companies cited such a quarter (a comparative restated a year later, 403 d; a quarter first
    # knowable 792 d after its period ended; a late filer's own quarter, 191 d). The old quarter
    # stays STORED, SHOWN and a comparison base (its YoY / prior quarter); it just cannot be the quarter the
    # trigger fires on. 135 d is the operator's number (for scale: the slowest standard SEC deadline is a
    # non-accelerated filer's 10-K, 90 days after its fiscal year-end; a 10-Q is due within 40-45 days).
    # ``> 135`` disqualifies; exactly 135 still fires. ``None`` = no cap (the rule before 2026-10-22 — what a
    # backtest overlay sets to ask "without rule (c)"). DETECTOR dial (read in signals/revenue_acceleration.py).
    revenue_accel_max_quarter_age_days: int | None = Field(default=135, ge=0)
    # **DORMANT — backtest hypothesis dial (H1 leg 1); the default IS today.** The call-strength class the
    # revenue re-acceleration detector emits. R6 fixed it at CORE inline; this lifts that choice onto the
    # config so H1 can ask whether a COMPUTED fundamentals screen should supply a CORE Key 1 at all.
    # Motivating measurement (the H1 hypothesis, ``docs/BACKTEST.md``; dev copy at the 2026-09-14 record edge, before
    # D3a): revenue re-acceleration was the single largest source of arms — 465 of 969 armed member-nights,
    # ahead of the insider buy's 403 — because a fundamentals screen is broad by nature (13-27% of each big
    # basket).
    # The score follows the grade through the SAME pair `catalyst_conviction` uses (0.9 / 0.5), which is
    # the calibration this detector's own comment already says it mirrors — not a new number.
    # NOT a horizon change: demoting to flip leaves `revenue_accel_alpha_liveness_days` alone (R8 decouples
    # liveness from grade here), so H1 leg 1 and H5's horizon sweep stay separable levers.
    # DETECTOR dial (read in signals/revenue_acceleration.py).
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
    # ONLY live conviction is a COMPUTED screen arms solely against a volume-backed CORE confirmation; a
    # momentum-only (flip) breakout is no longer enough for it. A member that also carries a named-actor
    # or operator-ratified conviction (an insider cluster, a 13D, a ratified catalyst) is UNTOUCHED.
    #
    # "Computed" is defined by PROVENANCE SOURCE, in one registry with a test that refuses to leave a new
    # conviction-emitting detector unclassified — `signals/conviction_source.py`. Source, not label prefix:
    # the ratified catalyst's label is free operator text with no prefix to match on, and a label is copy
    # that gets edited (a CallCard expression reword shipped this quarter).
    # Motivating measurement: of the 395 arms carrying revenue re-acceleration without an insider buy,
    # 213 (54%) were momentum-only flip entries.
    # ASSEMBLER dial (read in calls/assembler.py).
    computed_conviction_requires_core_confirmation: bool = False

    # --- DOE/USASpending automated feed grade rule (#10 feed) — [PROPOSED], confirm at review ---
    # A binding DOE CONTRACT obligating at least this much = a `core` catalyst (contracted revenue is real
    # → build); a smaller contract, or any assistance / OTA / grant (not a contract), = `flip`
    # (provisional → small). Reproduces the operator's precedent (LEU's $317M HALEU contract = core; OKLO's
    # $0 pilot OTA = flip). Calibration dial — see signals/doe feed._derive_grade for the flagged
    # large-assistance edge case.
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

    # --- the ENTRY-WINDOW flag (Q14) — DISPLAY context only, never a call input ---
    # An ARMED member's ``entry_window_closing`` turns on once this many TRADING sessions or fewer remain
    # in its entry window — the sessions strictly after the card's asof, through ``arm_until`` (inclusive:
    # the confirmation is live on arm_until itself, CALL_LOGIC §2). 2 = on the night two sessions are left
    # (asof Mon, arm_until Wed) and off at three. Sessions are counted with the ONE session calendar
    # (``domain.trading_days.is_scheduled_day``: Mon-Fri minus the NYSE's full-day closures, F5), so a
    # market holiday inside the window is not counted (CALL_LOGIC §6). Read
    # only by ``_member_call`` to set the flag; it never touches state, verdict, grade, ranking or the
    # confidence bar (#4), and only an armed member can carry it (#7 — Watch / Warming stay quiet).
    entry_window_closing_sessions: int = 2

    # --- volume_breakout / Key 2 (deliberately minimal placeholder) — STARTING calibration ---
    # A price breakout (new short-term closing high + a multi-day return thrust) is the entry; VOLUME
    # grades the confirmation: volume-backed (vol >= breakout_volume_mult x base avg) = full CORE-quality
    # confirmation; a momentum thrust on weak volume still ARMS but as a lower-grade (flip) confirmation
    # — reduced confidence + a volume-gap counter-case (see the assembler). Volume stays central.
    breakout_lookback_days: int = 120
    breakout_base_window: int = 8  # prior closes for the new-closing-high check
    breakout_min_base_bars: int = 5
    breakout_return_days: int = 10  # the momentum-thrust window
    breakout_min_return: float = 0.08  # close-to-close return over breakout_return_days
    breakout_volume_mult: float = 1.5  # vol >= mult x base avg => volume-backed (CORE) confirmation
    breakout_alpha_liveness_days: int = 10
    # **DORMANT — F4 (operator decision 2026-10-30), the H1/H3 precedent; the defaults ARE today.** The UNIT
    # this family's window counts in. ``"calendar"`` (today): the window ends ``breakout_alpha_liveness_days``
    # calendar days after the fire date, so the sessions it gives depend on the fire WEEKDAY (MEASURED over
    # 2025-09-01..2026-09-14: 10 days gives 6-8 sessions, mostly 8 from a Monday fire and 6 from a Friday
    # one). ``"sessions"``: it ends on the ``breakout_alpha_liveness_sessions``-th session after the fire date
    # on the ONE session calendar (``domain.trading_days``), so every fire gives that many sessions to act in.
    # Only BAR-DRIVEN families carry the pair (this one, ``breakout_52w_*``, ``laggard_*``); insider, 13D, 8-K
    # and catalyst windows stay calendar days (operator decision 2026-10-30; the plan's reason: a disclosure's
    # edge may decay in calendar time whether or not the market is open). The window end is
    # computed in ONE place (``signals.common.window_end``) and every reader of the event's
    # ``alpha_liveness_days`` gets it as that calendar span, so F3's next-session test, ``_clock``'s
    # ``arm_until`` and "sessions left" agree by construction. The FLIP BREAKDOWN reads this family's window
    # too (it searches the SAME breakouts the arm cleared — ``signals/breakdown._recent_flip_base``), so it is
    # not given a pair of its own: a breakdown counted on another clock than its breakout would watch a
    # different set of arms. The numbers come from the pre-registered sweep (``docs/BACKTEST.md``), never
    # from an average; flip only on a pass that meets its decision rule plus the operator's sign-off.
    # DETECTOR dials (read in ``signals/common.breakout_window``).
    breakout_alpha_liveness_unit: Literal["calendar", "sessions"] = "calendar"
    # Set exactly when the unit is ``"sessions"`` (``_bar_window_units`` refuses either half alone). Bounds:
    # >= 1 mirrors ``SignalEvent.alpha_liveness_days >= 1`` (a window gives at least one session); <= 60 keeps
    # the whole window inside the detector's own 120-day pull with its 10 base bars to spare on the
    # worst-case night of the covered calendar (``tests/domain/test_bar_window_dials.py`` checks it) — a
    # window longer than the pull would be silently truncated, the failure a sweep must never measure.
    breakout_alpha_liveness_sessions: int | None = Field(default=None, ge=1, le=60)
    # --- §3.1 follow-through / hold quality (R13) — SHARPENS the volume_breakout SCORE (grade unchanged) ---
    # The breakout is real (it still FIRES) and its GRADE stays volume-based; the follow-through is a SCORE
    # input only (R13's rail). A weak close or a failed next-day hold is the false-breakout tell: it scores
    # LOWER (lower confidence — the rejected false breakout). A FRESH breakout with no next bar yet is NOT a
    # failed hold (unknown, not failed) so it isn't penalized; ABSENT high/low data never penalizes (#9 — a
    # missing field is not a weak close). The two penalties are score MULTIPLIER cuts (stack
    # multiplicatively). GRADING a weak-CLOSE breakout DOWN to flip is a separate dial — see
    # breakout_weak_close_grade_down below (default ON). STARTING calibration, not precision.
    breakout_close_strength_min: float = (
        0.70  # (close-low)/(high-low) >= this = a strong (top-of-range) close
    )
    breakout_weak_close_penalty: float = (
        0.30  # score multiplier cut when the breakout bar closes weak
    )
    breakout_failed_hold_penalty: float = (
        0.35  # score multiplier cut when the NEXT bar loses the breakout level
    )
    # §3.1 GRADE-DOWN — v1 DEFAULT ON (operator "go honest", 2026-08-15): a volume-backed breakout that
    # CLOSES WEAK (close_strength < breakout_close_strength_min) grades DOWN core -> flip (a weak-close
    # breakout is a quick-trade, not a structural hold). Measured on the lab: re-verdicts the UNH arm
    # CORE_ENTRY -> starter (still armed); demotes weak-close breakouts lab-wide (member ranking / counter-
    # case) with NO other thesis-level verdict change. Set False to disable.
    breakout_weak_close_grade_down: bool = True
    # Confidence ceiling for a STARTER — a call whose entry grade is flip because EITHER key is weak
    # (an unconfirmed/momentum-only breakout, OR a provisional conviction). An "enter small" call must
    # never read loud: it would invert inverse-loudness and out-rank steadier calls in the Decision
    # Queue. Capped here regardless of how strong the OTHER key is (the noisy-OR of the strong key alone
    # would otherwise float it high). Calibration dial.
    starter_confidence_cap: float = 0.55

    # --- breakout_52w / §2.3 (the STRUCTURAL 52-week breakout confirmation, R9) — SEPARATE detector ---
    # A fresh 52-WEEK closing high on real volume is the structural confirmation behind the 5–10x, distinct
    # from the 8-day momentum tool above (which stays intact). Grade is fixed CORE in the detector
    # (structural — R9, not a config dial, like revenue_acceleration's core). Reads EOD bars ONLY (no new
    # fact table). The RVOL denominator is the ~50-day average volume — the conventional breakout-volume
    # reference, NOT the 8-bar base the momentum tool uses. The min-base-bars gate REFUSES to assert a
    # "52-week high" on less than ~a year of tape (#9 — honest, never a fabricated year-high off 3 months);
    # a name with no volume on the bar declines the volume gate rather than faking a volume-backed breakout.
    # Liveness is 45d (vs the 8-day tool's 10d): a structural core breakout stays an entry window far
    # longer, so arm_until is long for a core hold. STARTING calibration, not precision.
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
    # **DORMANT — F4**, the same pair as ``breakout_alpha_liveness_unit`` / ``_sessions`` (read that comment):
    # ``"calendar"`` = today. 45 calendar days gives 28-33 sessions by fire weekday (MEASURED over
    # 2025-09-01..2026-09-14). <= 45 sessions keeps the window plus the 245 prior bars the 52-week check needs
    # inside the 430-day pull on the worst-case night of the covered calendar (the same test checks it).
    breakout_52w_alpha_liveness_unit: Literal["calendar", "sessions"] = "calendar"
    breakout_52w_alpha_liveness_sessions: int | None = Field(default=None, ge=1, le=45)

    # --- laggard / §1.2 ROTATION (Key-2 sympathy confirmation) — STARTING calibration ---
    # A basket LEADER's live volume_breakout is the cue; a co-basket name LAGGING the basket's move but
    # still in a structural uptrend is the sympathy catch-up candidate. Because Kind.LAGGARD is a
    # confirmation kind (above), the assembler's existing co-location ARMS a laggard that carries an own
    # conviction but hasn't broken out itself (R3/R4) — the detector only ever supplies the confirmation
    # key, never the arm. Dials: the trailing return window whose basket MEDIAN sets the bar, the lag gap
    # below that median, the uptrend SMA gate, the flip sympathy arm window, and the price-pull lookback.
    laggard_return_days: int = 30  # trailing return (TRADING bars) compared across the basket
    laggard_lag_pts: float = (
        0.15  # B lags the basket median return by >= this (15 pts, as a fraction)
    )
    laggard_trend_sma_window: int = 200  # B's close must sit >= its 200d SMA (uptrend intact)
    laggard_alpha_liveness_days: int = (
        15  # the flip sympathy arm window, anchored to the leader breakout
    )
    # **DORMANT — F4**, the same pair as ``breakout_alpha_liveness_unit`` / ``_sessions`` (read that comment):
    # ``"calendar"`` = today. 15 calendar days gives 8-11 sessions by fire weekday (MEASURED as above). The
    # laggard scans no window of its own (it is anchored on the leader's breakout date and emitted only while
    # a leader breakout is live), so <= 60 is a sanity bound, not a fit: a longer value is a typo.
    laggard_alpha_liveness_unit: Literal["calendar", "sessions"] = "calendar"
    laggard_alpha_liveness_sessions: int | None = Field(default=None, ge=1, le=60)
    laggard_lookback_days: int = (
        420  # calendar-day price pull: >= 200 trading bars for the SMA + return
    )

    # --- breakdown / §2.5 (core) + §3.3 (flip): the grade-aware structural DE-ARM (R10/R11/R12) ---
    # The exit half CALL_LOGIC §2 spec'd but never had a detector: a genuine breakdown de-arms an armed
    # entry — price logic in the DETECTOR, the grade-aware veto in the assembler (never price logic in the
    # assembler). Two detectors, one per grade of arm, each a RISK signal carrying which grade it de-arms
    # (SignalEvent.dearm_grade), so a flip-style fast breakdown can NEVER shake a core hold and a core
    # structural break de-arms the core hold even inside its arm_until window. STARTING calibration.
    #
    # CORE (R10): a close below the 200-day SMA (the long base) is the STRUCTURAL break — NEVER the first
    # pullback (a ~20% dip that HOLDS the 200d does not de-arm; the 200d level is exactly what filters a
    # shallow pullback from a structural break). Gated to a genuine break of an established uptrend: it
    # fires only when the most recent price-vs-200d cross was DOWNWARD (a name that ran up then broke), so
    # a chronic downtrend never below its 200d does not fire (honest loudness / #7).
    breakdown_core_sma_window: int = (
        200  # the long base (200d SMA) whose close-below is the core break
    )
    breakdown_core_min_bars: int = (
        200  # below this we cannot honestly compute a 200d SMA -> decline (#9)
    )
    breakdown_core_lookback_days: int = (
        430  # calendar pull: >= 200 trading bars for the SMA + the regime scan
    )
    # FLIP (R11): a close back below the 8-day breakout base the flip entry cleared — the fast de-arm. The
    # base + the freshness window REUSE the 8-day volume_breakout dials (breakout_base_window /
    # breakout_return_days / breakout_alpha_liveness_days / breakout_min_return / breakout_lookback_days):
    # the flip breakdown is that breakout's mirror, so it reads the SAME base the arm cleared.
    #
    # A fired breakdown's score — floored ABOVE the default risk_block_severity (0.7) so a genuine base
    # break clears the veto gate and de-arms; raising risk_block_severity above this tunes the de-arm OFF.
    # A close below the base de-arms (R10/R11), so the score is a fixed severity, not a depth gauge here.
    breakdown_severity: float = 0.8
    # v1 DEFAULT ON (operator "go honest", 2026-08-15): the structural de-arm — a close back below the base a
    # name broke out from de-arms it (the platform's missing EXIT half). The fire-date-at-downcross detectors +
    # the grade-aware, post-dating assembler veto POST-DATE the arm (a name never de-arms concurrent with its
    # own arm). Measured on the lab: prunes given-back breakouts with NO thesis-level verdict change at "today";
    # the one deeper re-verdict is a thesis armed ONLY on given-back flip breakouts (starter -> not_yet). Set
    # False to disable; replay.run's --breakdown-dearm / ALPHADECK_BREAKDOWN_DEARM still force it on for the backtest.
    breakdown_dearm_enabled: bool = True
    # **DORMANT — backtest hypothesis dial (H3); the default IS today.** WHICH de-arm runs, once the master
    # switch above is on: `all` (both, today) or `core_only` (the structural 200d break de-arms a core hold;
    # the fast 8-day flip de-arm no-ops). OFF entirely remains `breakdown_dearm_enabled = False` — this dial
    # never means off, so the two switches read as "whether" and "which" rather than overlapping.
    #
    # The scope gate lives in `detect_flip`, beside the master switch and for the same reason: a suppressed
    # flip breakdown never ENTERS the event stream, so it also leaves no counter-case and no confidence
    # haircut. Gating it in the assembler instead would de-arm nothing while still darkening the card, which
    # is a third behavior nobody asked to measure.
    # Motivating measurement: on 2026-08-18 breakdown risk fired on 58 of one thesis's 90 names in one night,
    # after the de-arm defaulted ON, leaving 9 names armed with both keys live. H3 asks whether that pruning
    # helps or harms.
    # DETECTOR dial (read in signals/breakdown.py).
    breakdown_dearm_scope: Literal["all", "core_only"] = "all"

    # --- insider_sell (RISK — Band 03 S1): clustered discretionary open-market selling ---
    # The risk-side mirror of insider_conviction: Form 4 code-S sales, screened (10b5-1 planned out,
    # unknown kept; issuer-self out; below-day-low set aside; implausible out — the identity/price
    # screens REUSE the buy side's dials below, one truth each), clustered on the buy side's
    # anchor-and-cohesion mechanics, scored bounded-and-capped. Counter-case + setup-strength ONLY:
    # never a veto, never a de-arm (operator decision 1, 2026-08-16). Every numeric default in this
    # block is a [PROPOSED] STARTING PRIOR — a shape argument, NOT a measurement: the sig-lab
    # distribution pass (Band 03 spec §6, a separate later step) finalizes the real values before the
    # operator flips the master switch. See docs/DETECTORS.md (insider_sell) for the dials.
    #
    # MASTER SWITCH — DEFAULT ON (operator flip, 2026-08-19, the sig-lab pass; the corporate_risk
    # precedent): MEASURED safe on real prod data before the flip. The sig-lab off-vs-on pass (asof
    # 2026-08-19, prod, via the production read path call_for_thesis(record=False)) counted 58 fires
    # across 5 theses with ZERO arm-withholdings and ZERO de-arms — a pure counter-case + (situational)
    # setup-strength haircut, never a timing veto (density ~37% on the semi-heavy AI-Memory basket,
    # 5-13% elsewhere). That "cannot withhold" is guaranteed BY CONSTRUCTION, not just measured: the
    # score is capped at insider_sell_max_score (0.60) strictly BELOW risk_block_severity (0.70), so a
    # sell cluster can never cross the veto gate (the ceiling test pins the relation). Set False to
    # disable; replay.run's --insider-sell / ALPHADECK_INSIDER_SELL still force it on for the backtest.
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
    # THE CEILING — the central policy decision (operator decision 1, RATIFIED 2026-08-16): strictly
    # BELOW risk_block_severity (0.70), so a sell cluster can NEVER withhold an Armed call in v1 —
    # its maximum live effect is a ~0.06 setup-strength haircut (risk_penalty_per_signal x score) +
    # the counter-case + a card chip; a verdict cannot move. The ceiling test pins this relation so
    # lifting it later is a VISIBLE diff, made only with the lab's crossing-count measured first.
    insider_sell_max_score: float = 0.60
    # (reused, not new dials: insider_offmarket_below_low_frac + insider_max_plausible_txn_usd are
    # data-sanity/price truths and insider_senior_role_keywords is an identity truth — one place.)

    # --- corporate events (Band 03 S3): the 8-K item-code tape's POLICY MAP + two master switches ---
    # The SEC's own item-code taxonomy IS the classification (#3 — no NLP, no LLM on the fire path);
    # this map is where each code becomes a signal. Config-in-code, applied on READ (the
    # evidence/policy seam): the fact_corporate_event tape stores EVERY 8-K + items (#9), the two
    # detectors (signals/corporate_catalyst.py + signals/corporate_risk.py) filter to this cut, so
    # adding/retuning an item is a config edit that re-derives every call — zero re-ingest, zero
    # data repair. Every value below is a [PROPOSED] STARTING PRIOR — a shape argument, NOT a
    # measurement: the sig-lab distribution pass finalizes them before either switch flips. See
    # docs/DETECTORS.md (corporate_catalyst and corporate_risk) for the dials.
    #
    # MASTER SWITCHES — ONE PER SIDE because the blast radii differ: the trigger side extends the
    # LIVE catalyst family (it can warm/arm), the risk side can withhold an arm on timing. Each
    # detector is registered but detect() no-ops until its switch is on; the pure score() functions
    # stay testable ungated. replay.run's --corporate-catalyst / --corporate-risk
    # (ALPHADECK_CORPORATE_CATALYST / _RISK) set each explicitly for the sig-lab backtest.
    # CATALYST — default OFF (the insider_sell precedent): parked until its own measured operator
    # decision; nothing reaches live cards unmeasured.
    # RISK — DEFAULT ON (operator flip, 2026-08-17; the breakdown_dearm precedent): validated safe
    # on real prod data BEFORE the flip — zero spurious arm-withholdings, zero recorded calls
    # change, so every existing golden stays byte-for-byte unchanged. Set False to disable.
    corporate_catalyst_enabled: bool = False
    corporate_risk_enabled: bool = True
    # The v1 item cut (operator decisions 2026-08-17 + the "1.01 decision" 2026-08-20; full record in
    # docs/DETECTORS.md, corporate_catalyst and corporate_risk).
    # TRIGGERS (kind=CATALYST — Key-1 conviction, co-location arming + own-conviction ranking ride
    # the existing conviction_kinds membership) — corporate_catalyst is now 5.02-ONLY and stays
    # PARKED (its switch below is OFF):
    #   5.02 officer/director change -> type=personnel, FLIP [PROPOSED] (direction is ambiguous — a
    #        departure and a marquee hire file identically; the evidence link does the work), score
    #        0.5 (= _FLIP_SCORE parity), liveness 90d (personnel attention decays fast).
    #   1.01 material definitive agreement — DEMOTED out of the catalyst (operator decision 2026-08-20,
    #        option A). MEASURED: Item 1.01 is ~60% FINANCING, not deals (of 894 live basket 1.01s, ~30%
    #        carry +3.02 dilution, ~31% +2.03 debt), so firing a bullish conviction on it floods ~80
    #        false-bullish arms. Grade does NOT gate arming (the assembler arms on a conviction KIND that
    #        co-locates with a confirmation; grade only labels the verdict), so the lever is the conviction
    #        ROLE, not the grade — 1.01 stops being a conviction entirely (REMOVED from the map; it stays
    #        STORED on the tape #9 and fires nothing). A ratified-subset / located-passage 1.01 path
    #        (#3/#10) is a later build, not this cut.
    # RISKS (kind=CORPORATE_RISK — grade-blind, no dearm_grade; freshness DETECTOR-enforced since the
    # assembler never ages risks; these ride the already-LIVE corporate_risk switch below):
    #   3.01 listing-deficiency notice -> 0.50 moderate (counter-case + confidence haircut,
    #        sub-veto), liveness 180d (~ a real exchange cure period).
    #   3.02 unregistered equity sales -> 0.50 moderate, liveness 180d — the DILUTION-risk half of the
    #        2026-08-20 decision. SINGLE-ITEM by design (the point of A): a 3.02 = unregistered equity
    #        SOLD = dilution regardless of a co-located 1.01, so it routes to risk on its OWN (MEASURED:
    #        99 live basket names in the trailing 180d, incl. 32 with NO 1.01 — a co-item-only split
    #        would miss those). score 0.50 < risk_block_severity 0.70 so it can NEVER withhold an arm
    #        (sub-veto counter-case + a small setup-strength haircut), same shape as 3.01/4.01.
    #   4.01 auditor change -> 0.50 moderate, liveness 180d (a governance flag with a long tail).
    #   4.02 non-reliance / restatement -> 0.80 SEVERE (>= risk_block_severity 0.70 — withholds the
    #        NAME on timing; = breakdown_severity parity: a "don't trust the financials" event is at
    #        least as severe as a structural base break), liveness 365d (trust stays broken until
    #        restated financials land — roughly an annual cycle).
    #   1.03 bankruptcy -> 0.90 SEVERE (the tape's loudest deterministic red flag; below dilution's
    #        0.95 emission ceiling), liveness 365d.
    # Items OUTSIDE this cut (2.02/7.01/8.01 cadence, 3.03/5.03 reverse-split, ...) are STORED on
    # the tape but fire nothing — their deferred detectors are config additions here, no re-ingest.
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

    # --- share_creep (RISK — Band 03 S4): quarterly share-count creep / ATM detection ---
    # The slow-motion dilution signal: an at-the-market program quietly draining into the tape shows up
    # as shares outstanding rising quarter-over-quarter with no loud raise event — the realized-dilution
    # counterpart to dilution_clock's POTENTIAL convert overhang (both emit kind=DILUTION_RISK — two
    # lenses on one phenomenon; operator-confirmed reuse, 2026-08-17). Reads the fact_fundamentals S4
    # shares series (three XBRL concepts stored; the detector walks a fixed availability ladder and
    # never mixes concepts inside one computation). Grade-blind like dilution (grade=None, no
    # dearm_grade — not a de-arm); freshness DETECTOR-enforced (the assembler never ages risks). Every
    # numeric default below is a [PROPOSED] STARTING PRIOR — a shape argument, NOT a measurement: the
    # sig-lab distribution pass finalizes the real values before the operator flips the master switch.
    # See docs/DETECTORS.md (share_creep) for the dials.
    #
    # MASTER SWITCH — DEFAULT ON (operator flip, 2026-08-19, the sig-lab pass; the corporate_risk /
    # insider_sell precedent): MEASURED safe on real prod data. The sig-lab off-vs-on pass (asof
    # 2026-08-19, prod, via the production read path call_for_thesis(record=False)) counted 61 fires
    # across 5 theses with ZERO arm-withholdings — real dilution (e.g. UEC +13.4% QoQ shares), a
    # counter-case + at most a small (~0.05) setup-strength haircut, never a timing veto. Guaranteed
    # BY CONSTRUCTION: share_creep_score (0.50) sits strictly BELOW risk_block_severity (0.70), so
    # creep can never withhold an arm (the ceiling test pins the relation). Set False to disable;
    # replay.run's --share-creep / ALPHADECK_SHARE_CREEP still force it on for the sig-lab backtest.
    share_creep_enabled: bool = True
    # The trailing window, in consecutive QoQ pairs (window+1 quarterly points, each adjacent gap a real
    # quarter): the SUSTAINED-drip prior — a persistent drip is the ATM tell; a one-off jump is usually
    # an explained discrete raise (spec fork 1, operator-confirmed). 4 pairs ≈ a trailing year of
    # quarterly prints. [PROPOSED] prior, lab-finalized.
    share_creep_window_quarters: int = 4
    # The cumulative % rise over the window that fires. Anchored on what the phenomena MEAN in absolute
    # terms (the recalibration discipline, never fit to a name): routine SBC dilution runs ~2-5%/yr; an
    # ACTIVE ATM materially drains ~10-30%/yr. 10% over the trailing window = clearly above routine comp
    # creep. (UEC, the measured real instance, sits at +13.4% trailing-4; MRAM's ~5%/yr SBC-scale drip
    # correctly does NOT fire — honest loudness.) [PROPOSED] prior, lab-finalized.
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
    # Flat moderate score (= the S3 moderate items' 0.50), strictly BELOW risk_block_severity (0.70):
    # slow dilution is a persistent drag on the thesis — counter-case + a setup-strength haircut,
    # sub-veto, NEVER a hard timing veto like a bankruptcy. The ceiling test pins this relation so
    # lifting it later is a VISIBLE diff, made only with the lab's crossing-count measured first.
    # [PROPOSED] prior, lab-finalized.
    share_creep_score: float = 0.50

    # --- activist_stake (Key 1 — Band 03 S5): the SC 13D activist-stake conviction ---
    # A new SC 13D filed ABOUT a basket member = an outside party crossed 5% WITH INTENT to
    # influence — a rare, deliberate, capital-committed act by an informed party (the Brav/Jiang
    # activist event-study literature measures persistent post-FILING abnormal returns). The FORM
    # TYPE is the entire fire decision (#3 — no NLP, no cover parse to fire): 13D-family ORIGINALS
    # fire a CORE Key-1 conviction (grade fixed in the detector, the R6/R9 structural-grade
    # precedent — "core = a rare, deliberate capital commitment", the line 1.01 failed); 13G
    # (passive — mostly index funds crossing 5%, measured ~2 originals/yr/name on real subjects) is
    # STORED on the fact_activist_stake tape but fires NOTHING in v1 (the S3 1.01-flood lesson);
    # amendments (/A) ride the tape + provenance but NEVER re-anchor a fire (direction-blind:
    # increase, sell-down, and exit all file as /A — the measured CMPS 13D/A reporting 4.96%, a
    # sell-down BELOW 5%, must not fire a fresh CORE). Like every conviction it WARMS; arming still
    # needs a co-located confirmation (the two-key gate), and 13D originals are rare per name
    # (measured: 1 per 6 years on the richest real subject), so it cannot flood. Every numeric
    # default below is a [PROPOSED] STARTING PRIOR — a shape argument, NOT a measurement: the
    # sig-lab distribution pass finalizes the real values before the operator flips the master
    # switch. See docs/DETECTORS.md (activist_stake) for the dials.
    #
    # MASTER SWITCH — DEFAULT ON (operator flip, 2026-08-20, the clean re-measure; the corporate_risk /
    # insider_sell / share_creep precedent): MEASURED safe on real prod data before the flip. The
    # off-vs-on re-measure (asof 2026-08-20, prod, via the production read path
    # call_for_thesis(record=False)) counted 29 clean warm fires -> 10 arms, <=4 per thesis (NO flood),
    # and EVERY surviving fire is a real 13D (filer != subject, pct >= 5): RLBY, FRMI, NUCL, BBUC, JAGU,
    # PBM, SPTX, PBLS, STIM, INM, USAQ, XOMA. The _is_misattributed screen (self-filed + sub-5%, shipped
    # the prior commit) is what makes the flip safe — it removed the 5 mis-attributed pre-screen fires
    # (UEC self-filed 7.7%, ISOU self-filed 16.1%, CBRS 0.4%, GME/EBAY 0.01%) while KEEPING the one valid
    # cross-subject (JAGU, IsoEnergy->Jaguar from ISOU's own accession) — per-subject screening, not
    # per-accession. Unlike the risk detectors this is a CONVICTION (Key-1): it WARMS, and arming still
    # needs a co-located confirmation (the two-key gate), so a fire can never arm a name alone. Set False
    # to disable; replay.run's --activist-stake / ALPHADECK_ACTIVIST_STAKE still force it on for the backtest.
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
    # The 13G→13D SWITCH enrichment's minimum gap (days between the EARLIEST prior 13G by the same
    # filer and the firing 13D). A passive holder going activist is the loudest version of the signal,
    # but a 13G and a 13D filed a day or two apart is a RE-CLASSIFICATION / correction, not a genuine
    # passive→active escalation over time (measured: QNTM — Malone Wealth Ventures filed a SCHEDULE 13G
    # 2025-06-11 then a SCHEDULE 13D 2025-06-12, one day later). Requiring at least this gap keeps the
    # enrichment to real escalations (measured: Gemini — Winklevoss Capital Fund's 13G 2025-11-14 → 13D
    # 2026-05-18, ~185 days). The switch only ENRICHES an already-firing CORE 13D's label + provenance;
    # it never changes the fire, grade, or score, so this dial cannot flood. [PROPOSED] prior, lab-finalized.
    activist_switch_min_gap_days: int = 30
    # --- activist EXIT termination (Band 03 S5 follow-on) ----------------------------------------------
    # LIVE — DEFAULT ON since the operator flip of 2026-08-21 (the Band 03 detector precedent: measured
    # safe on real prod data BEFORE the flip). Two measures backed it: (1) parse-reliability 98.1% on
    # structured-era /A covers (the ``pct_owned`` source — schedule13.py's ``percentOfClass``), and (2) a
    # read-only prod off-vs-on measure (the production read path ``call_for_thesis(record=False)``) that
    # terminated exactly 2 GENUINE same-filer sub-5% exits on 1 thesis with ZERO verdict changes. When ON,
    # a fired 13D whose stake has since EXITED terminates: a later 13D-family /A — filed AFTER the fire
    # anchor, ``valid_from <= asof``, BY THE SAME FILER as the anchor — whose ``pct_owned`` is PRESENT and
    # ``< 5.0`` is a real sell-BELOW-5% exit (the reporting holder dropping under the 5% threshold files a
    # direction-blind /A), so the fire returns None instead of staying live the full
    # ``activist_13d_liveness_days`` (180d). ``score`` still GUARDS on this flag — set it False and the
    # detector is byte-identical to pre-flip. SAME-FILER + NULL-SAFE / recall-sacred (#9): ONLY a PRESENT
    # sub-5% pct BY THE ANCHOR's OWN filer terminates — a different activist's /A, a self-filed /A, an
    # unparsed/NULL pct, and an increase / above-5% /A NEVER terminate (direction-blindness preserved on
    # the fire side; only the same-filer sub-5% path is added). ``pct_owned`` is a genuine FIRE INPUT on
    # the exit side (elsewhere the module treats pct as display evidence) — which is why the flip was
    # MEASURED (the insider_sell / share_creep precedent). Set False to disable.
    activist_exit_terminates: bool = True
    # --- the HOLDER SCREEN (option A — operator-approved 2026-10-28) ------------------------------------
    # The SEC requires a 13D from ANYONE above 5% who is not passive: parent companies, founders, CEOs and
    # the sponsors who keep control after a SPAC listing file one too, and none of them is an outside party
    # committing new capital — what this trigger exists to catch. MEASURED on prod (read-only, all 54 cards
    # at asof 2026-10-28): WISeSat (SAIQ) armed two cards on its own parent WISeQey's 88.5% 13D. When ON, a
    # 13D-family ORIGINAL does not anchor a fire when (a) any filer row of the SAME filing (accession, same
    # subject) reports ``pct_owned >= activist_control_pct`` — a CONTROL HOLDER — or (b) any of its filers is
    # an OFFICER or DIRECTOR of the subject — an INSIDER: its ``filer_cik`` matches a ``rpt_owner_cik`` on the
    # subject's own Form 4 rows whose ``insider_role`` names one of ``activist_insider_role_keywords``,
    # dated no earlier than ``activist_insider_lookback_days`` before the 13D (and public by the evaluation,
    # the point-in-time view's own gate). A "10% owner"-only role names none of them and keeps firing (that
    # group mixes founders with real outside funds — the operator's choice). NULL-safe (#9): a missing pct or
    # an unresolved CIK never screens. A screened filing stays on the tape and in the evidence, labeled
    # "control holder" / "insider" (never dropped); it only stops firing. ``pct_owned`` and the filer's
    # identity are FIRE inputs on this path (evidence-only elsewhere) — why the change was measured and
    # signed off first. Set False and every call is byte-identical to before the screen.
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

    # --- Workbench scoring — pip-bucketing cutoffs (Slice 3) — PRE-REGISTERED, not fit to the seed ---
    # The 0-4 "pip" meters score each basket name from the point-in-time facts (re-derived on read). Every
    # cutoff is grounded in what the metric MEANS in absolute terms (the discipline the recalibration pass
    # holds) — NEVER reverse-engineered from the (n=4, clustered) seed names. See docs/WORKBENCH_SCORING.md.
    # Each tuple is the inclusive lower bound for the 1/2/3/4-pip bars.
    #
    # PURITY = % of revenue/business that IS the theme (exposure CONCENTRATION). 80 = the conventional
    # "pure-play" bar; 50 = majority; 25 = a clearly-material segment (well above the ~10% SEC reportable-
    # segment-materiality floor); 10 = the floor of relevance. NOT discounted for pre-revenue (runway +
    # dilution carry funding risk). Seed lands SEPARATELY as a check: LEU 77% -> 3 (a 23% non-nuclear
    # segment, honestly not a pure-play), the three 100% names -> 4.
    purity_pip_pct: tuple[float, float, float, float] = (10.0, 25.0, 50.0, 80.0)
    #
    # RUNWAY = months of funding at the current burn (cash / (quarterly_burn / 3)); a FUNDING-RISK gauge.
    # Grounded in the financing cycle: raises typically land ~12-18mo out; < 6mo signals distress; >= 24mo
    # is ~two raise cycles of cushion. A cash-generative name (burn <= 0) reads max. For a revenue name a
    # single quarter's operating cash use is working-capital noise; the >=24mo -> 4-pip cap keeps the pip
    # honest now (LEU's 160mo -> 4), and the structural revenue-vs-burn refinement is filed (docs/WORKBENCH_SCORING.md).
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
        """F4's unit / session-count pairs move TOGETHER, checked at config time (the policy-bounds pattern:
        a bad edit or overlay fails here, at import or at ``apply_overlay``, never inside a detector on a cron
        night). ``"sessions"`` without a count has no window end; a count under ``"calendar"`` would change
        nothing, and a dial that silently changes nothing reads as "inert on this tape" in a sweep.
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


# --- the policy fingerprint (F1) ---------------------------------------------------------------------
# The record used to confound "the facts changed" with "the policy changed": a `calls` row carried no
# fingerprint of the dials the assembler ran with, so a dial change could not be evaluated against it. These
# two pure helpers are that fingerprint. They live HERE, beside the dials they hash, so the thing being
# fingerprinted and the fingerprint can never drift into separate files.
#
# SCOPE is deliberately `CallConfig` ALONE — the 83 call-engine dials. `ExtractorConfig` (below) is the
# Workbench extractor's config and never reaches the assembler, so folding it in would make the hash move for
# reasons that changed no call.
#
# THE CANONICALIZATION IS PART OF THE CONTRACT, not an implementation detail: the backtest's run manifest
# reproduces it to prove a lab run and a recorded night ran the same policy, so it is spelled out and pinned
# by a test rather than left to whatever `model_dump` happens to do.
#
# THE TRAP, and why this is a hand-written walk instead of the obvious one-liner. The obvious recipe —
# `json.dumps(cfg.model_dump(mode="json"), sort_keys=True)` — is NOT DETERMINISTIC ACROSS PROCESSES.
# `CallConfig` carries three `frozenset` dials (`conviction_kinds`, `confirmation_kinds`,
# `insider_senior_role_keywords`); `model_dump` renders a frozenset as a list in SET-ITERATION order, which
# depends on PYTHONHASHSEED and therefore differs in every new interpreter. MEASURED 2026-09-16: three
# consecutive `python -c` runs on an unchanged DEFAULT_CONFIG produced three different digests. Shipped, that
# would have stamped a fresh "policy" on every cron night — the column would have read as a nightly policy
# change and been worse than no column at all, and a single-process determinism test would never have caught
# it.
#
# So: a SET is sorted (its order carries no meaning and must not reach the digest), and a LIST/TUPLE keeps
# its order (the pip ladders `purity_pip_pct` / `runway_pip_months` / `dilution_pip_pct` are ORDERED
# thresholds — "sort every list" would make an ascending and a descending ladder hash identically, which is
# the same class of bug pointed the other way). Dict keys are sorted; nested models recurse by field name;
# enums render as their wire value. An unhandled type RAISES rather than falling back to `str()`, whose
# default object repr embeds a memory address and would quietly reintroduce the very bug this walk exists to
# kill — a new dial of an exotic type fails the suite here, in the repo, not on a prod night
# (`signals/horizons.py`'s "a reader with no declaration fails a TEST" discipline).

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
    """The sha256 fingerprint of ``cfg`` — 64 lowercase hex chars. Pure: no clock, no DB, no I/O.

    Stamped on every ``calls`` row beside the card (never inside it — a card field would fake a change in
    ``repositories.calls_repo._canonical`` and re-record every thesis the first time a dial moved).

    The recipe, which the backtest's manifest reproduces: ``_canonical_config(cfg)`` (sets sorted, list order
    kept, dict keys sorted, enums as wire values), then ``json.dumps(..., sort_keys=True,
    separators=(",", ":"))``, UTF-8, sha256, lowercase hex. The block comment above says why the walk is
    hand-written rather than a ``model_dump`` one-liner — the short version is that the one-liner produces a
    DIFFERENT hash in every process.
    """
    blob = json.dumps(_canonical_config(cfg), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def short_hash(full: str | None) -> str | None:
    """The 8-char DISPLAY prefix of an already-computed config hash, or ``None`` for ``None``.

    Takes the HASH, not a ``CallConfig``, so it works identically on a freshly computed fingerprint and on
    one read back from the ``calls`` row — and so the slice exists in exactly ONE place. Every surface that
    shows a shortened policy hash (the Scoreboard drawer's identity line; a replay snapshot's banner) composes
    it through here; nothing slices a hash inline, and the frontend never slices at all (the full hash still
    rides the wire — #6, show the work).
    """
    return None if full is None else full[:_HASH_PREFIX_LEN]


class ExtractorConfig(DomainModel):
    """The scoring-fact extractor's detector dials (Slice hybrid-1) — kept here, never hardcoded in the
    extractor, under the same no-magic-number discipline as ``CallConfig`` (a behavioral guard proves a
    changed dial changes a flag). Starting calibrations against the seed oracle, not claims of precision.
    """

    # YTD detector: a cash-flow period whose span exceeds this is a year-to-date column, not a quarter, so
    # the quarter must be DERIVED (YTD - prior period). A clean fiscal quarter is ~89-92 days. (NNE.)
    quarterly_span_max_days: int = 100
    # the quarter's lower bound (V2 extractor correctness PR 2, plan condition 4): a burn is AUTO only when it
    # spans quarterly_span_min_days..quarterly_span_max_days (inclusive), native or derived; outside it the value
    # is offered flagged ``burn-span``. The 2026-11-15 audit's short spans were 54 and 61 days (AIAI, ZEOX), its
    # long ones 183-275 (a missing prior year to date). A proposed dial (decision D5 can tune it), not measured.
    quarterly_span_min_days: int = 80
    # one-time detector: a NON-ROUTINE operating line (accrued/settlement — NOT routine working capital like
    # inventory/AR/trade-AP, and NOT a non-cash add-back) whose magnitude is at least this fraction of
    # |operating cash use| is anomalous -> flag for ratification (the operator decides whether to back it
    # out). SMR's ENTRA1 settlement (the AP-and-accrued line) is ~84%; routine working-capital swings (LEU's
    # inventory is 139%!) are excluded by category, not by size, so they don't trip it.
    one_time_line_fraction: float = 0.70
    # corroborating keyword-class for the located passage (NEVER names a specific item like ENTRA1) — a
    # one-time line whose label matches strengthens the flag and anchors the passage.
    one_time_keywords: tuple[str, ...] = (
        "settlement",
        "milestone",
        "litigation",
        "impairment",
        "nonrecurring",
        "one-time",
        "contribution",
    )
    # F7 (R1): a quarter that GENERATED cash while its year-to-date pace BURNS (``burn <= 0 < ytd_quarterly_burn``) is
    # ``possible-one-time`` too, its sentence naming both figures, the passage on the year to date's printed
    # operating-cash-flow line. An inflow booked in net income moves no reconciliation line, so the line rule above
    # cannot see it: XNCR's 25.0M milestone (revenue, a dimensioned fact only), LEXX's 2.46M R&D tax credit (other
    # income, a custom tag). Ships OFF: on, an applied AUTO value of this shape becomes a queued FLAG, which reverses
    # operator decision D3 for it (``domain/burn_pace.py``: the pace is a visible caveat, never a queued flag); turning
    # it on is the user's decision. The pace caveat is the same either way.
    one_time_cash_positive_quarter: bool = False
    # cash composition (V2 extractor correctness PR 1): when a filer also reports the combined
    # ``CashCashEquivalentsAndShortTermInvestments`` on the cash date, cash + the short-term investments read
    # must equal it within this fraction, else the value is flagged ``investments-unreconciled``. Two tags of
    # ONE balance sheet differ only by rounding; 0.5% is the plan's proposed bound, not a measured one.
    investments_reconcile_tolerance: float = 0.005
    # the burn PACE CHECK (V2 extractor correctness PR 3, ``domain.burn_pace.pace_divergence``; operator decision D3:
    # a visible caveat on the applied value, never a flag, never a tier change). The latest quarter's burn is
    # "divergent" from the year-to-date quarterly pace when it is under pace_ratio_low or over pace_ratio_high times
    # the pace's (the plan's 0.5x-2x; the 2026-11-15 audit: 39 of 200 burners outside it, UP's 17.1M quarter against a
    # 69.9M-a-quarter nine months). Opposite signs are their own reading. Proposed dials (decision D5 can tune them).
    pace_ratio_low: float = 0.5
    pace_ratio_high: float = 2.0
    # the longest span a year to date can have and still be a FISCAL year to date (52-53-week years run to 371
    # days): a longer row (a development-stage company's inception-to-date column) is never read as a pace.
    pace_ytd_max_days: int = 371
    # a QUARTER DERIVED ACROSS FILINGS (W1-4): an earlier year to date of the same tag whose start lies at most this
    # many days from the year to date's own (a 52/53-week year: FUBO's 10-K starts 3 days before its 10-Qs). Shapes a
    # FLAG's offer (``ytd-derived-across-filings``), never a tier.
    ytd_start_slack_days: int = 7

    # --- the W1 AUTO cases (operator decision D4, 2026-11-26; docs/PLATFORM_EXTRACTION.md "What the machine applies
    # from a filing's own inline XBRL"). One dial per case; each off gives the FLAG-only offer it replaced. ---
    # A1: a share count read from the cited 10-Q/10-K's own inline-XBRL cover is AUTO when the cover tags its counts at
    # one as-of date (on or after the period end, not after the filing date), every count is a plain class of common
    # stock, and their sum is within this fraction of the same filing's EPS share base (basic weighted average of the
    # cited period). The same bound narrows ``class-outside-eps`` to a cover sum MORE than it above the base. D4.1: 2%
    # (on the 2026-11-25 queue 96 of 199 waiting quarterly share counts; 80 at 1%, 108 at 5%). None: off (the inline
    # cover is offered, never applied). Since the class-economics change (steward W1, 2026-11-30) the figure compared is
    # the classes weighted by the filing's own words (``ingest.edgar.class_economics``); a gap past it is
    # ``eps-base-disagrees``.
    cover_eps_tolerance: float | None = 0.02
    # A TOKEN CLASS (steward W1, operator default 2026-11-30): a cover class of at most this many shares AND under
    # ``token_class_max_fraction`` of the weighted total whose economics the filing does not state is left out of the
    # count and named in the note (CHTR's single Class B and Class C shares), never weighted. The smallest real class
    # of the 2026-11-29 pass, CRLBF's 81,492 proportionate voting shares (x200), is far above it.
    token_class_max_shares: int = 1_000
    token_class_max_fraction: float = 0.00001
    # A2: a cash-and-burn candidate read from the cited document because companyfacts is behind is AUTO when it is the
    # registrant's own undimensioned figures and every AUTO check passes on them, the one-time check on reconciliation
    # lines of the offered quarter itself (derived like the quarter); two quarters behind, the previous 10-Q's own
    # year to date is read (one more document). False: always FLAG ``companyfacts-behind`` (W1-2).
    cash_auto_companyfacts_behind: bool = True
    # A3: ``DebtSecuritiesCurrent`` / ``DebtSecuritiesNoncurrent`` are counted like the other short- and long-term
    # investment tags (NVDA's 34,143M). Measured on the fork's 1,341 applied cash values (2026-11-26): one changes
    # (AUPH, 45.8M -> 486.5M, its balance sheet's short-term investments), no double count. False: only named in a
    # FLAG's note (W1-2).
    debt_securities_counted: bool = True
    # A6: the aggregate working-capital line (``IncreaseDecreaseInOperatingCapital``) is routine working capital,
    # never a ``possible-one-time`` line (FEIM's). False: it can trip the flag (W1-4).
    operating_capital_routine: bool = True
    # The cash-composition guards (2026-11-26: the fork audit of the 18 AUTO-applied cash values found CNP and LEXX
    # wrong). Equity: an investment tag (``_STI`` / ``_LT_MARKETABLE``) whose value equals a same-dated
    # equity-securities balance of the registrant is not counted, and the note names both (CNP's 425M of AT&T, Charter
    # and WBD stock tagged ``MarketableSecuritiesCurrent``). False: counted as before.
    investments_equity_guard: bool = True
    # Statement: given the raw document, a counted investment tagged outside the statement tables (those holding the
    # cash fact or a balance-sheet total on the cash date) and only in a deferred-tax table is not counted, flagged
    # ``investments-unconfirmed`` when that lowers the figure (LEXX's 349,120). Narrowed from "anywhere outside the
    # statements", which moved 18 of 100 replayed applied values, mostly note-only debt securities. False: as before.
    investments_statement_guard: bool = True

    # --- annual-cover shares (the dark names, Retrieval Slice 1 — ingest/edgar/annual_shares.py) ---
    # The window AFTER the located cover instruction searched for the count. The instruction sentence
    # ends and the count follows within a sentence or a short per-class table; measured sufficient
    # across every readable 20-F/40-F cover in a real basket (measured; PR #221).
    annual_cover_segment_chars: int = 900
    # A chosen count older than this (days, aged against the request's `today`) wears `stale-cover` —
    # mirroring the FE's ">~6mo old" `.wb-stale-shares` badge (`staleSharesMonths`), so the backend
    # flag and the UI badge tell ONE staleness story rather than two.
    annual_stale_cover_days: int = 183
    # The implausibility floor: a WINNING value below this is emitted WITH `implausible-count`, never
    # suppressed (recall #9 — a suppressed value is worse than a flagged one). QNTM's companyfacts
    # `dei` claims 12 shares against a cover of 3,887,729. PROPOSED dial (spec §9), not a measured fact.
    annual_implausible_floor_shares: float = 1_000.0
    # The ADS-ratio absurdity bound (spec §10.3): a parsed ratio above this is read only when its words AND its
    # digits state it and agree ("thirty two thousand and five hundred (32,500)", LGHL's 2025-11-26 change, W4);
    # otherwise it is UNREAD (suppress), never applied. Real ratios in the measured universe run 1..120, a few
    # several hundred (BLRX 600), LGHL 32,500 after three changes.
    annual_ads_ratio_max: int = 1000
    # ...and nothing above this hard ceiling, or below this floor (an ADS of a thousandth of a share), is read at
    # all (W4: Genmab's ADS is one-tenth of one ordinary share, 0.1).
    annual_ads_ratio_ceiling: int = 100_000
    annual_ads_ratio_floor: float = 0.001
    # The annual share-count rule (the extractor plan's PR 5, ``domain.platform_values.annual_shares_auto_eligible``):
    # the machine writer APPLIES an annual-cover count whose only flags are the annual ones (`annual-cover`,
    # `stale-cover`) when its own as-of date is at most this many days before today (market clock); an older one
    # still waits for the steward. 400 ≈ one annual cycle plus the 20-F filing lag (an audit of 30 such counts
    # found all 30 right; measured ages: median 319 days, 125 of 130 at 400 or less). Operator-approved "about 400".
    annual_shares_auto_max_age_days: int = 400
    # THE AGE LIMIT (steward W3, S20; operator default 2026-11-30, 18 months): a share count whose own as-of date is
    # more than this many days before today is never offered (``ingest.edgar.share_age``: the candidate keeps the old
    # count in its note and passage, no value, flag ``no-current-sec-count``), and a value already shown that passes
    # it is listed for the steward (``past-age-limit``), never dropped. ATEYY's 2015 20-F count was offered in 2026.
    shares_max_age_days: int = 548
    # THE 6-K READER (steward W3, S22): how many documents of one inline-XBRL 6-K may be FETCHED while looking for its
    # tagged share counts (``ingest.edgar.interim_6k``), after its index headers. The statements sit in one EX-99
    # exhibit (LAES's EX-99.1); the cap bounds a filing whose header lists several.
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
