from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, timedelta
from uuid import UUID

from calls.confidence import confidence
from calls.counter_case import deterministic_counter_case
from calls.grading import call_grade, grade_rank, weaker_grade
from domain.call import CallCard, KeyState, MemberCall, TriggerRef
from domain.config import CallConfig
from domain.enums import Grade, Kind, Role, State, Verdict
from domain.signal import SignalEvent
from domain.thesis import Catalyst, Thesis
from domain.trading_days import is_scheduled_day, next_scheduled_day
from signals.common import entry_signal_is_live, window_end
from signals.conviction_source import is_computed_conviction
from signals.revenue_acceleration import DETECTOR_NAME as REVENUE_ACCEL_DETECTOR

# The LLM (M4b) supplies counter-case prose via this hook; it never sets state/verdict/grade/triggers.
CounterCaseFn = Callable[[Thesis, list[SignalEvent], list[str], list[str]], str]


# --- which KEY does an event turn? (the two-key partition, §2) -------------------------------------
# Kind membership is the rule, with ONE targeted exception the backtest can flip (`revenue_accel_key`,
# DORMANT — default `conviction`, byte-identical). The exception is keyed on `SignalEvent.detector`
# rather than on the kind, because THREE detectors emit `Kind.CATALYST` — the operator-ratified catalyst,
# the 8-K item code, and this computed screen — so moving the KIND between the two sets would move all
# three and H1's hypothesis could not be isolated. `detector` is a marker the event already carries and
# which never reaches the wire (`TriggerRef` has no detector field), so no schema, enum or card changes.
#
# Every kind-membership read in this module goes through these two, so the partition has ONE definition
# and a future exception cannot be added to four of the ten sites.


def _is_conviction(e: SignalEvent, cfg: CallConfig) -> bool:
    """Does this event turn Key 1 (conviction)?"""
    if e.detector == REVENUE_ACCEL_DETECTOR:
        return cfg.revenue_accel_key == "conviction"
    return e.kind in cfg.conviction_kinds


def _is_confirmation(e: SignalEvent, cfg: CallConfig) -> bool:
    """Does this event turn Key 2 (confirmation)?"""
    if e.detector == REVENUE_ACCEL_DETECTOR:
        return cfg.revenue_accel_key == "confirmation"
    return e.kind in cfg.confirmation_kinds


def _conviction_events(sec: UUID, live_entry: list[SignalEvent], cfg: CallConfig):
    return [e for e in live_entry if e.security_id == sec and _is_conviction(e, cfg)]


def _confirmation_events(sec: UUID, live_entry: list[SignalEvent], cfg: CallConfig):
    return [e for e in live_entry if e.security_id == sec and _is_confirmation(e, cfg)]


def _key1_requirement_met(sec: UUID, live_entry: list[SignalEvent], cfg: CallConfig) -> bool:
    """H1 leg 3 (``computed_conviction_requires_core_confirmation``, DORMANT — default False, so this
    returns True before reading anything and the call path is byte-identical).

    When ON: a member whose ONLY live conviction is a COMPUTED screen (a rule fired over reported numbers
    — see ``signals/conviction_source.py``) arms solely against a volume-backed CORE confirmation. A
    member that also carries a named-actor or operator-ratified conviction is untouched, which is the
    point: the hypothesis is about what a SCREEN is worth as a sole Key 1, not about raising the bar
    everywhere.

    Reads the CONFIRMATION grade, not the member's entry grade, because the requirement is specifically
    "volume-backed" — ``volume_breakout`` grades CORE on volume backing and FLIP on momentum alone, and
    it is the momentum-only half (213 of the 395 insider-less revenue-accel arms) the hypothesis suspects.
    """
    if not cfg.computed_conviction_requires_core_confirmation:
        return True
    conv = _conviction_events(sec, live_entry, cfg)
    if not conv or any(not is_computed_conviction(e) for e in conv):
        return (
            True  # no conviction at all, or a non-computed one present -> the ordinary rule stands
        )
    return any(e.grade is Grade.CORE for e in _confirmation_events(sec, live_entry, cfg))


def assemble_call(
    thesis: Thesis,
    events: list[SignalEvent],
    asof: date,
    cfg: CallConfig,
    counter_case_fn: CounterCaseFn | None = None,
    *,
    held: Sequence[str] = (),
) -> CallCard:
    """Pure, deterministic call-assembler: same (thesis, events, asof, cfg, held) -> same CallCard.

    This is the read path — the API recomputes the CallCard live at the requested ``asof`` from the
    dated signal stream (re-derived from the bitemporal facts, not a persisted firing layer); the
    ``calls`` table only stores the result as an accountability record. See docs/CALL_LOGIC.md.

    ``held`` (S5, CALL_LOGIC §2b) — the split-night hold's lines, one per member whose price-path triggers
    were held tonight ("Breakout on BTOC held: possible unconfirmed 1-for-16 reverse split (...)"). The
    held triggers are already out of ``events`` (``pipeline.core`` read them on the bars before the step);
    here they only join ``missing[]``, after its own entries, so a hold is never silent (#6). Empty (the
    default, every night without a hold) = the card is exactly what it was before S5.
    """
    fired_entry = [e for e in events if e.role == Role.ENTRY_TRIGGER and e.fired]
    active_risk = [e for e in events if e.role == Role.RISK_SIGNAL and e.fired]
    # Two risk MECHANISMS, split on a PROPERTY (``dearm_grade``) — never a per-kind branch (the
    # through-line): a GRADE-BLIND block (dilution etc.) withholds the NAME on timing at any grade; a
    # GRADE-AWARE de-arm (a breakdown, R12) de-arms an armed entry ONLY when its ``dearm_grade`` matches
    # the member's ENTRY grade. Dilution carries no ``dearm_grade``, so its withhold / confidence-haircut
    # behavior is exactly as before — grade-awareness is specific to the breakdown de-arm.
    block_risks = [r for r in active_risk if r.dearm_grade is None]
    dearm_risks = [r for r in active_risk if r.dearm_grade is not None]

    # Date-aware liveness (§2): a fired entry trigger counts only while inside its alpha-liveness window —
    # since F3, only while the first session AFTER this night is on or before the window's end
    # (``entry_signal_is_live``), so no night shows a trigger nobody can act on. ``e.asof`` is the trigger's
    # FIRE date (the event date), so an Armed call stays sticky across a consolidation (the breakout firing
    # is still live) and lapses once that firing ages out.
    live_entry = [e for e in fired_entry if _live(e, asof)]

    # Two keys + CO-LOCATION (§2): a conviction trigger only warms; arming needs a confirmation on
    # the SAME security. Group/sector ("group breakout") confirmation across a basket is a separate,
    # explicitly-labeled mode (M5) — not folded into this single-name arm.
    conv_secs = {e.security_id for e in live_entry if _is_conviction(e, cfg)}
    conf_secs = {e.security_id for e in live_entry if _is_confirmation(e, cfg)}
    armed_secs = conv_secs & conf_secs
    conviction_on = bool(conv_secs)
    confirmation_on = bool(conf_secs)

    # Per-member risk scoping (M5 Part A): a severe (grade-blind) risk withholds only the NAME it's on,
    # never the theme. Reads block_risks only — a breakdown never lands here (it takes the grade-aware path).
    blocked_secs = {r.security_id for r in block_risks if r.score >= cfg.risk_block_severity}
    # The ACTIONABLE armed members = co-located AND not risk-blocked (conviction alone can arm when the
    # config doesn't require confirmation). Ranked for the menu + the headline; the headline is the top.
    pool = armed_secs if cfg.arming_requires_confirmation else (armed_secs or conv_secs)
    # H1 leg 3, DORMANT (default False -> the comprehension is the identity). Applied to the POOL rather
    # than to `armed_secs` so it also covers the conviction-alone branch above: a computed screen with no
    # volume-backed confirmation must not arm under EITHER arming mode, or the two dials would interact.
    arming_pool = {s for s in pool if _key1_requirement_met(s, live_entry, cfg)}
    # Grade-aware structural de-arm (R12), POST-DATING the arm: drop a member whose ENTRY grade a severe
    # breakdown targets AND whose break fired strictly AFTER the arm formed (a give-back after the entry,
    # never a break already true at the arming bar — the UNH bounce-inside-a-downtrend case). A core
    # structural break de-arms a core hold (even inside arm_until); a flip fast breakdown de-arms a flip
    # entry; neither crosses grades.
    dearmed_secs = {
        r.security_id
        for r in dearm_risks
        if r.security_id in arming_pool and _is_dearming(r, live_entry, cfg)
    }
    ranked_actionable = rank_members(
        arming_pool - blocked_secs - dearmed_secs, live_entry, asof, cfg
    )
    # The security we grade for the thesis-level headline — and that the Board/Decision Queue show.
    armed_sec = ranked_actionable[0] if ranked_actionable else None

    # Two grades, kept distinct (§4): the CONVICTION grade is the thesis quality; the ENTRY grade is
    # the weaker of the two keys and drives the verdict the operator acts on. Graded on the armed
    # security when armed, else across the live basket (so a Warming card still shows core conviction).
    scope = armed_sec
    conviction_events = [
        e
        for e in live_entry
        if _is_conviction(e, cfg) and (scope is None or e.security_id == scope)
    ]
    confirmation_events = [
        e
        for e in live_entry
        if _is_confirmation(e, cfg) and (scope is None or e.security_id == scope)
    ]
    conviction_grade = call_grade(conviction_events)
    confirmation_grade = call_grade(confirmation_events)
    entry_grade = weaker_grade(conviction_grade, confirmation_grade)

    # Hold dimension (§4) — keyed on the conviction's HORIZON, not its kind: a conviction whose
    # alpha-liveness reaches the hold threshold is hold-and-build (a small/flip-grade entry is a
    # STARTER); a short-horizon one is sentiment -> do-not-hold (a small entry is FLIP-only). So a
    # provisional-but-long catalyst holds while a fast insider flip doesn't, and the next signal kind
    # inherits correct behavior from its own horizon (no per-kind branch).
    conviction_holdable = any(
        (e.alpha_liveness_days or 0) >= cfg.conviction_hold_threshold_days
        for e in conviction_events
    )

    # Risk-veto (§2), per-member: the thesis arms iff some member is actionable; it's WITHHELD on risk when
    # co-located members exist but every one is risk-blocked or de-armed (the veto holds timing, never the
    # thesis). A grade-blind block counts on any arming-pool member; a grade-aware breakdown counts only
    # where it actually de-armed (a grade match) — a flip-breakdown on a core hold is NOT a blocker. Built
    # over active_risk (a list) so the surfaced order is deterministic.
    blocking_risks = [
        r
        for r in active_risk
        if r.security_id in arming_pool
        and (
            (
                r.dearm_grade is None and r.score >= cfg.risk_block_severity
            )  # grade-blind block (dilution)
            or _is_dearming(r, live_entry, cfg)  # grade-aware, post-dating breakdown (R12)
        )
    ]
    can_arm = bool(ranked_actionable)
    risk_blocked = bool(arming_pool) and not can_arm and bool(blocking_risks)
    # Did a breakdown (fast or structural) cause the withhold? Drives the de-arm-specific expression (a
    # signal-validity event, never a sell — #4/#5), distinct from a pre-arm risk block.
    dearmed = risk_blocked and any(r.dearm_grade is not None for r in blocking_risks)
    # WHICH breakdown de-armed it (Q12) picks the de-arm copy: the dearm_grade of every breakdown that
    # actually de-armed a member. `_is_dearming` only passes a breakdown whose dearm_grade MATCHES its
    # member's entry grade, so this is exactly the set of entry grades the broken-down members carried
    # — {FLIP} fast breakdown, {CORE} structural break, both = mixed. NOT the card's own entry_grade:
    # a de-armed card grades across the whole live basket (scope None), and MEASURED on the record 16
    # of the 28 pure fast-breakdown de-arm rows carried a card-level entry_grade of "core".
    dearm_grades = frozenset(r.dearm_grade for r in blocking_risks if r.dearm_grade is not None)

    state = _state(thesis, live_entry, asof, can_arm, risk_blocked, cfg)

    # Graded confirmation (§3): a momentum-only (flip-grade) breakout still arms, but as a STARTER —
    # reduced confidence, a volume-gap counter-case, and a cautious expression. Volume stays central.
    momentum_only = (
        bool(confirmation_events) and confirmation_grade != Grade.CORE and state == State.ARMED
    )
    # A STARTER = any armed call whose entry grade is flip — i.e. EITHER key is weak (a momentum-only
    # breakout OR a provisional conviction). Drives the confidence cap so an enter-small call never reads
    # loud: the weak key has to pull confidence down even when the other key is strong (§7).
    is_starter = state == State.ARMED and entry_grade == Grade.FLIP

    missing = _missing(conviction_on, confirmation_on, blocking_risks, held)

    # Confidence is an ARMED-state metric (§7): the Armed card's bar. For a not-yet card
    # (Incubating/Warming) there is no entry to size, so it's None — never computed across the live
    # basket, which would noisy-OR unrelated breakouts (e.g. four separate names) into a false "high".
    # When armed it's scoped to the armed security's live triggers (grading is already scoped there),
    # so an unrelated live trigger on another name can't inflate it (a no-op for single-name HIMS).
    confidence_value = (
        confidence(
            [e for e in live_entry if e.security_id == armed_sec],
            [r for r in active_risk if r.security_id == armed_sec],
            cfg,
            is_starter=is_starter,
        )
        if state == State.ARMED and armed_sec is not None
        else None
    )

    # Two fire-date-anchored clocks (§6). exit_by = the HOLD horizon (the conviction key) and drives
    # the catalyst surface; arm_until = the ENTRY window (the confirmation key) — the arm lapses on the
    # first night whose next session is after it (F3: ``next_scheduled_day(asof) > arm_until``, through
    # ``_live``), so an armed card's arm_until is always on or after the session it is acted on. Both
    # anchored to each trigger's fire date, so they don't slide as asof advances.
    exit_by = _clock(conviction_events)
    arm_until = _clock(confirmation_events)

    caveats = (
        [
            "Confirmation is momentum-only, not volume-backed — the market hasn't put real "
            "participation behind this yet."
        ]
        if momentum_only
        else []
    )

    # The Confirmation key's detail reflects the ACTUAL confirmation grade (not a hardcoded
    # "volume-backed"), so it can't overstate a momentum-only breakout or contradict the caveat above.
    confirmation_detail = (
        "Awaiting market confirmation."
        if not confirmation_on
        else (
            "The market is confirming (a volume-backed breakout)."
            if confirmation_grade == Grade.CORE
            else "Momentum-only — not yet volume-confirmed."
        )
    )
    if counter_case_fn is not None:
        counter_case = counter_case_fn(thesis, active_risk, missing, caveats)
    else:
        counter_case = deterministic_counter_case(thesis, active_risk, missing, caveats)

    # M5 Part A — the per-member ranked menu (reuses the scoped helpers per member; no new arming logic):
    # the actionable armed members, RANKED (freshness band on liveness runway, grade within), then the
    # confirmation-only "watch" tier ("moving, no conviction yet"). The headline above is armed_members[0].
    armed_members = [
        _member_call(sec, live_entry, active_risk, asof, cfg) for sec in ranked_actionable
    ]
    watch_secs = sorted(
        conf_secs - conv_secs,
        key=lambda s: (grade_rank(_confirmation_grade(s, live_entry, cfg)), s.int),
        reverse=True,
    )
    watch_members = [_member_call(sec, live_entry, active_risk, asof, cfg) for sec in watch_secs]

    # Per-member Managing attribution (§4): when the open position carries the held NAME (the take
    # row's security_id — absent on a thesis-level take and the seed-era stored columns, which
    # attribute nothing), the held member's call LEADS armed_members with the two ACTION fields
    # overridden: verdict = managing (the action is "manage", not "enter") and confidence = None
    # (an entry-sizing bar; the thesis-level Managing rule, applied per-member). Built by the same
    # scoped helper as every member, so its live grades/clocks/triggers ride along — computed
    # facts, unchanged. The held name never sits in the watch tier; the entry ranking below it is
    # untouched. No-lookahead is inherited: state is MANAGING only when the as-of-derived position
    # is open (§2), so a future-dated fill neither flips the state nor attributes a member.
    position = thesis.position
    if state is State.MANAGING and position is not None and position.security_id is not None:
        held = position.security_id
        held_call = _member_call(held, live_entry, active_risk, asof, cfg).model_copy(
            # entry_window_closing too: the held name is past its entry, so an "entry window closing"
            # flag would be noise on a Managing row (#7 — that loudness belongs to Armed only)
            update={"verdict": Verdict.MANAGING, "confidence": None, "entry_window_closing": False}
        )
        armed_members = [held_call] + [m for m in armed_members if m.security_id != held]
        watch_members = [m for m in watch_members if m.security_id != held]

    return CallCard(
        thesis_id=thesis.id,
        asof=asof,
        state=state,
        verdict=_verdict(state, conviction_grade, entry_grade, conviction_holdable),
        conviction_grade=conviction_grade,
        confirmation_grade=confirmation_grade,
        entry_grade=entry_grade,
        armed_security_id=armed_sec if state == State.ARMED else None,
        expression=_expression(
            state,
            conviction_grade,
            entry_grade,
            risk_blocked,
            dearmed,
            momentum_only,
            conviction_on,
            confirmation_on,
            conviction_holdable,
            dearm_grades=dearm_grades,
        ),
        exit_by=exit_by,
        arm_until=arm_until,
        catalyst_surface=_catalyst_surface(thesis.catalysts, exit_by),
        confidence=confidence_value,
        key_conviction=KeyState(
            turned=conviction_on,
            label="Conviction",
            detail=(
                "A conviction entry trigger fired — the 'why now is real'."
                if conviction_on
                else "No conviction trigger yet."
            ),
        ),
        key_confirmation=KeyState(
            turned=confirmation_on,
            label="Confirmation",
            detail=confirmation_detail,
        ),
        triggers_fired=[
            TriggerRef(
                label=e.label,
                kind=e.kind,
                grade=e.grade,
                event_date=e.asof,  # the trigger's fire/event date, surfaced on the row
                security_id=e.security_id,
                sources=list(e.provenance),
            )
            for e in live_entry
        ],
        risk_signals=[
            TriggerRef(
                label=r.label,
                kind=r.kind,
                grade=None,
                event_date=r.asof,
                security_id=r.security_id,
                sources=list(r.provenance),
            )
            for r in active_risk
        ],
        missing=missing,
        counter_case=counter_case,
        safe_sleeve=None,
        armed_members=armed_members,
        watch_members=watch_members,
    )


def _live(e: SignalEvent, asof: date) -> bool:
    """A fired entry trigger counts only while inside its alpha-liveness window (``e.asof`` = its fire date):
    while the first session after ``asof`` is on or before ``fire date + alpha_liveness_days`` (F3).
    """
    if e.alpha_liveness_days is None:
        raise ValueError("fired entry trigger is missing alpha_liveness_days")
    return entry_signal_is_live(e.asof, e.alpha_liveness_days, asof)


# (`_member_events(sec, live_entry, kinds)` lived here. Every caller now goes through
# `_conviction_events` / `_confirmation_events` at the top of this module, so that the two-key partition
# has ONE definition and the `revenue_accel_key` exception cannot be applied to some sites and not others.
# Left as a note rather than kept as an unused helper: a kind-membership shortcut sitting in scope is an
# invitation to bypass the classifiers.)


def _confirmation_grade(sec: UUID, live_entry: list[SignalEvent], cfg: CallConfig) -> Grade | None:
    return call_grade(_confirmation_events(sec, live_entry, cfg))


def _entry_grade(sec: UUID, live_entry: list[SignalEvent], cfg: CallConfig) -> Grade | None:
    """The member's ENTRY grade — the weaker of its co-located conviction / confirmation keys (§4). The
    grade a structural breakdown must MATCH (``dearm_grade ==``) to de-arm the member (R12)."""
    return weaker_grade(
        call_grade(_conviction_events(sec, live_entry, cfg)),
        call_grade(_confirmation_events(sec, live_entry, cfg)),
    )


def _arm_date(sec: UUID, live_entry: list[SignalEvent]) -> date | None:
    """The member's ARM date — the latest fire date among its live entry triggers (when the entry setup
    last formed). A structural breakdown de-arms only when it fires strictly AFTER this. None when the
    member has no live entry trigger."""
    dates = [e.asof for e in live_entry if e.security_id == sec]
    return max(dates) if dates else None


def _is_dearming(r: SignalEvent, live_entry: list[SignalEvent], cfg: CallConfig) -> bool:
    """Does this breakdown risk actually DE-ARM its member (R12 + the post-date rule)? Three gates:
    (1) severe (score >= the veto threshold) and carries a ``dearm_grade``; (2) that grade MATCHES the
    member's ENTRY grade — so a flip-breakdown never de-arms a core hold and vice-versa; (3) it fired
    strictly AFTER the member's arm formed (``r.asof > _arm_date``) — a give-back AFTER the entry, never a
    break already true at (or before) the arming bar (the UNH bounce-inside-a-downtrend case). Price logic
    lives in the detector (CALL_LOGIC §2); this is the grade match + the timing gate only."""
    if r.dearm_grade is None or r.score < cfg.risk_block_severity:
        return False
    if r.dearm_grade != _entry_grade(r.security_id, live_entry, cfg):
        return False
    arm_date = _arm_date(r.security_id, live_entry)
    return arm_date is not None and r.asof > arm_date


def rank_members(
    secs: set[UUID], live_entry: list[SignalEvent], asof: date, cfg: CallConfig
) -> list[UUID]:
    """Rank armed members for the per-member menu (M5 Part A): a freshness BAND on liveness runway PRIMARY,
    grade WITHIN the band — separate axes as a deterministic tuple, never fused into one score (the
    through-line). "Runway" = the member's LIVENESS horizon (``exit_by - asof``, the conviction hold clock
    from ``_clock`` / ``alpha_liveness_days``) — NOT the dilution cash-runway. A member with fewer than
    ``cfg.headline_lapsing_soon_days`` of runway left is "lapsing-soon" and ranks below any "fresh" member
    *regardless of grade* (so a core arm about to lapse doesn't headline over a long-runway starter).
    Tuple, best-first: (is_fresh, entry-grade rank, is_own, runway_days, conviction score, id) — `is_own`
    (M5b) orders a name armed on its OWN conviction above one armed only on the theme conviction (the
    fallback), as a within-band tiebreak after grade; freshness stays primary (the within-band weighting
    is a tuning candidate, not a dial today).
    """

    def key(sec: UUID) -> tuple[bool, int, bool, int, float, int]:
        conv = _conviction_events(sec, live_entry, cfg)
        conf = _confirmation_events(sec, live_entry, cfg)
        exit_by = _clock(conv)
        # liveness runway in days; no liveness window (None) = effectively unbounded (date.max) -> "fresh"
        runway_days = ((exit_by or date.max) - asof).days
        is_fresh = runway_days >= cfg.headline_lapsing_soon_days
        conviction_score = max((e.score for e in conv), default=0)
        # own-above-theme (M5b): a name with its OWN conviction outranks a theme-armed one within the
        # same band + grade. Keyed on the conviction SOURCE (a property), not the kind (the through-line).
        # Read off `conv` (the member's CLASSIFIED convictions) rather than re-scanning `live_entry`, so an
        # event reclassified out of Key 1 cannot still count as "its own conviction" here. Identical under
        # the default, since `own_conviction_kinds` is a subset of `conviction_kinds`.
        is_own = any(e.kind in cfg.own_conviction_kinds for e in conv)
        return (
            is_fresh,
            grade_rank(weaker_grade(call_grade(conv), call_grade(conf))),
            is_own,
            runway_days,
            conviction_score,
            sec.int,
        )

    return sorted(secs, key=key, reverse=True)


def _member_call(
    sec: UUID,
    live_entry: list[SignalEvent],
    active_risk: list[SignalEvent],
    asof: date,
    cfg: CallConfig,
) -> MemberCall:
    """One basket member's own call (M5 Part A). An ARMED member (co-located + not risk-blocked) gets a
    verdict + confidence; a confirmation-only "watch" member gets its breakout grade + clock but no verdict.
    Reuses the same scoped helpers as the thesis-level call — no new arming logic."""
    conv = _conviction_events(sec, live_entry, cfg)
    conf = _confirmation_events(sec, live_entry, cfg)
    conviction_grade = call_grade(conv)
    confirmation_grade = call_grade(conf)
    # theme-armed (M5b): this member's conviction is the theme FALLBACK, not its own — a display flag
    # (the basis), not a behavior branch. Keyed on the conviction source, never re-coupled to behavior.
    theme_armed = any(e.kind is Kind.THEME_CONVICTION for e in conv) and not any(
        e.kind in cfg.own_conviction_kinds for e in conv
    )
    member_risk = [r for r in active_risk if r.security_id == sec]
    # Grade-aware, consistent with the thesis-level veto (same _is_dearming predicate): a grade-blind risk
    # (dilution — no dearm_grade) blocks on severity; a grade-aware breakdown blocks only when it targets
    # THIS member's entry grade AND post-dates the arm. Dilution's behavior is unchanged.
    blocked = any(
        (r.dearm_grade is None and r.score >= cfg.risk_block_severity)
        or _is_dearming(r, live_entry, cfg)
        for r in member_risk
    )
    # H1 leg 3, DORMANT (default False -> `_key1_requirement_met` returns True before reading anything).
    # Applied here as well as at the thesis level so the per-member menu and the thesis headline can never
    # disagree about whether a name armed.
    armed = (
        bool(conv)
        and (bool(conf) or not cfg.arming_requires_confirmation)
        and not blocked
        and _key1_requirement_met(sec, live_entry, cfg)
    )

    exit_by = _clock(conv)
    arm_until = _clock(conf)
    entry_grade: Grade | None = None
    verdict: Verdict | None = None
    conf_value: float | None = None
    lapsing = False
    entry_window_closing = False
    if armed:
        entry_grade = weaker_grade(conviction_grade, confirmation_grade)
        holdable = any(
            (e.alpha_liveness_days or 0) >= cfg.conviction_hold_threshold_days for e in conv
        )
        verdict = _verdict(State.ARMED, conviction_grade, entry_grade, holdable)
        conf_value = confidence(conv + conf, member_risk, cfg, is_starter=entry_grade == Grade.FLIP)
        # lapsing = the HOLD clock closing: the same freshness band the ranking uses (the dial) on the
        # conviction's exit_by, surfaced for the UI to flag ("hold clock closing"). NOT the entry window.
        lapsing = exit_by is not None and (exit_by - asof).days < cfg.headline_lapsing_soon_days
        # entry_window_closing = the ENTRY window closing (Q14): few trading sessions left through
        # arm_until. Display only — computed AFTER every decision above and read by none of them (#4).
        entry_window_closing = _entry_window_closing(asof, arm_until, cfg)

    return MemberCall(
        security_id=sec,
        verdict=verdict,
        conviction_grade=conviction_grade,
        confirmation_grade=confirmation_grade,
        entry_grade=entry_grade,
        confidence=conf_value,
        exit_by=exit_by,
        arm_until=arm_until,
        lapsing=lapsing,
        entry_window_closing=entry_window_closing,
        theme_armed=theme_armed,
        triggers=[
            TriggerRef(
                label=e.label,
                kind=e.kind,
                grade=e.grade,
                event_date=e.asof,
                security_id=e.security_id,
                sources=list(e.provenance),
            )
            for e in (conv + conf)
        ],
    )


def _state(
    thesis: Thesis,
    live_entry: list[SignalEvent],
    asof: date,
    can_arm: bool,
    blocked: bool,
    cfg: CallConfig,
) -> State:
    position = thesis.position
    if position is not None and (position.opened_on is None or position.opened_on <= asof):
        return State.MANAGING
    if can_arm and not blocked:
        return State.ARMED
    if len(live_entry) >= cfg.warming_min_entry_triggers:
        return State.WARMING
    return State.INCUBATING


def _verdict(
    state: State,
    conviction_grade: Grade | None,
    entry_grade: Grade | None,
    conviction_holdable: bool,
) -> Verdict:
    if state == State.INCUBATING:
        return Verdict.WATCHING
    if state == State.MANAGING:
        return Verdict.MANAGING
    if state == State.ARMED:
        if conviction_grade == Grade.FLIP:
            # SIZE from grade (flip -> small); HOLD from horizon. A small entry on a hold-worthy
            # conviction is a STARTER (enter small, build); on a short-horizon one it's FLIP-only
            # (do-not-hold). Same archetype as a core-conviction + weak-confirmation starter — both
            # mean "enter small, build" — the difference (build into confirmation firming vs more
            # catalysts) lives in the expression/counter-case, not a separate verdict.
            return Verdict.STARTER_ENTRY if conviction_holdable else Verdict.FLIP_ONLY
        # core conviction (full size): a full core entry only when confirmation is volume-backed
        # (entry grade core); otherwise a STARTER that upgrades to core when volume confirms.
        return Verdict.CORE_ENTRY if entry_grade == Grade.CORE else Verdict.STARTER_ENTRY
    # Warming: a hold-worthy conviction is a real thesis waiting on confirmation (not_yet); a
    # short-horizon flip conviction is sentiment (flip_only).
    if conviction_grade == Grade.FLIP and not conviction_holdable:
        return Verdict.FLIP_ONLY
    return Verdict.NOT_YET


def sessions_left(asof: date, until: date) -> int:
    """Trading sessions strictly AFTER ``asof`` through ``until`` (inclusive) — how many more sessions an
    inclusive window ending on ``until`` stays open once ``asof``'s session is done (the cron records after
    the close). ``0`` when ``until <= asof``. Counted on the ONE session calendar
    (``domain.trading_days.is_scheduled_day``: Mon-Fri minus the NYSE's full-day closures, F5) rather than
    a hand-rolled one, so a market holiday inside the window is not a session (CALL_LOGIC §6).
    Pure: both dates are parameters, never a wall clock."""
    n = 0
    d = asof + timedelta(days=1)
    while d <= until:
        if is_scheduled_day(d):
            n += 1
        d += timedelta(days=1)
    return n


def _entry_window_closing(asof: date, arm_until: date | None, cfg: CallConfig) -> bool:
    """The entry-window flag (Q14): an armed member's entry window (``arm_until``, the confirmation clock)
    has at most ``cfg.entry_window_closing_sessions`` trading sessions left. Computed from the card's own
    ``asof`` and the member's own ``arm_until`` only (no ambient clock — no lookahead). ``None`` (no
    confirmation clock — the conviction-alone arming mode) and a window with no session left never flag:
    the same test as the lapse (F3 — the window is over once the first session after ``asof`` is past
    ``arm_until``), so an armed member always has at least one session left here.
    """
    if arm_until is None or next_scheduled_day(asof) > arm_until:
        return False
    return sessions_left(asof, arm_until) <= cfg.entry_window_closing_sessions


def _clock(events: list[SignalEvent]) -> date | None:
    """The latest window end over a set of triggers — None if none carry one. The end is
    ``signals.common.window_end``, the one place it is computed (F4): a bar-driven window counted in
    sessions arrives here as its calendar span (``signals.common.BarWindow``), so this needs no unit.
    """
    ends = [
        window_end(e.asof, e.alpha_liveness_days)
        for e in events
        if e.alpha_liveness_days is not None
    ]
    return max(ends) if ends else None


def _catalyst_surface(catalysts: list[Catalyst], exit_by: date | None) -> list[Catalyst]:
    if exit_by is None:
        return []
    return [c for c in catalysts if c.when_date is not None and c.when_date <= exit_by]


def _missing(
    conviction_on: bool,
    confirmation_on: bool,
    blocking_risks: list[SignalEvent],
    held: Sequence[str] = (),
) -> list[str]:
    missing: list[str] = []
    if not conviction_on:
        missing.append("Conviction trigger (e.g. insider cluster / structural catalyst)")
    if not confirmation_on:
        missing.append("Volume-confirmed breakout (the confirmation key)")
    for r in blocking_risks:
        missing.append(f"Risk must clear before arming: {r.label}")
    # S5 — the split-night hold's lines (CALL_LOGIC §2b): what a possible unconfirmed split is holding back
    missing.extend(held)
    return missing


def _expression(
    state: State,
    conviction_grade: Grade | None,
    entry_grade: Grade | None,
    risk_blocked: bool,
    dearmed: bool,
    momentum_only: bool,
    conviction_on: bool,
    confirmation_on: bool,
    conviction_holdable: bool,
    *,
    dearm_grades: frozenset[Grade] = frozenset(),
) -> str:
    if state == State.MANAGING:
        return (
            "Position open (you logged the entry) — Alpha Deck is monitoring the thesis "
            "through the exit-by validity horizon; the counter-case flags a break."
        )
    if state == State.ARMED:
        if conviction_grade == Grade.FLIP:
            if not conviction_holdable:
                return (
                    "FLIP setup — a fast, attention-driven trigger with a short-lived edge that "
                    "decays at the catalyst; not a structural, holdable base. Validity is brief "
                    "(to the exit-by)."
                )
            return (
                "Provisional conviction — real but not yet binding, and the market is "
                "confirming. An early read, not a settled one; the setup firms as the case "
                "hardens (a binding deal, more catalysts)."
            )
        if momentum_only:
            return (
                "Core (structural) thesis, but the breakout is momentum-only — volume hasn't "
                "confirmed. It completes into a confirmed core setup only when a real volume "
                "breakout lands."
            )
        return (
            "CORE setup — a structural, volume-confirmed trigger with a durable edge through "
            "the exit-by. The signal is strongest among the basket's leaders (see the per-name "
            "tape)."
        )
    if risk_blocked:
        if dearmed:
            # a breakdown de-armed the arm. ADVISORY, a signal-validity event — NEVER a sell instruction
            # (#4/#5): the platform withdraws its go-signal; the trade decision stays the operator's.
            # Which copy = which breakdown (Q12).
            return _dearm_expression(dearm_grades)
        # both keys are in and the grade qualifies, but a severe risk withholds the entry on TIMING
        return (
            "Entry withheld on risk/timing — the keys are in, but a severe risk signal must clear "
            "before arming (see the counter-case)."
        )
    if state == State.WARMING:
        if confirmation_on and not conviction_on:
            # the market moved but there's no conviction trigger — a breakout alone isn't a reason
            return (
                "The market's moving (confirmation in) but there's no conviction trigger yet — "
                "watching the theme, not acting. A breakout alone isn't a reason to enter."
            )
        if conviction_grade == Grade.FLIP and not conviction_holdable:
            return (
                "FLIP setup only — a fast, short-lived trigger; the structural core setup "
                "isn't confirmed yet."
            )
        return "Not yet — hold for a volume-confirmed breakout before entering."
    return "Watching — banked idea, nothing to act on. No nag while incubating."


# --- the de-arm copy (Q12, operator-approved 2026-10-18, VERBATIM) ---------------------------------------
# Chosen by WHICH breakdown de-armed the arm (`dearm_grades` — see assemble_call). Every factual clause
# was checked against the code before it shipped (CALL_LOGIC §2): the flip break is a close back below the
# 8-day breakout base (`breakdown.flip_score`, `breakout_base_window` = 8) and it lifts once the close
# reclaims that base or a fresh breakout resets it; the core break is a close below the 200-day SMA
# (`breakdown.core_score`, `breakdown_core_sma_window` = 200) reached by a downward cross, and it lifts on a
# reclaim or once a fresh confirmation post-dates it (`_is_dearming`'s post-date gate). The re-arm routes
# the copy names are real but not exhaustive — CALL_LOGIC §2 lists the two it leaves out. The numbers are
# written into the approved prose; `test_expression_boundary` pins both dials so a retune fails loudly.
_DEARM_FLIP = (
    "De-armed on a fast breakdown — the close fell back below the 8-day breakout base, so the flip "
    "entry signal is no longer valid (a signal-validity event, not a sell). It re-arms if price "
    "reclaims that base while the breakout is still live, or on a fresh breakout."
)
_DEARM_CORE = (
    "De-armed on a structural break — the close fell below the 200-day base, so the core entry signal "
    "is no longer valid (a signal-validity event, not a sell). It re-arms if price reclaims the 200-day "
    "base while the entry triggers are live, or on a fresh confirmation."
)
_DEARM_MIXED = (
    "De-armed on a breakdown — armed names gave back their bases (see the counter-case); a "
    "signal-validity event, not a sell."
)


def _dearm_expression(dearm_grades: frozenset[Grade]) -> str:
    """The de-arm copy for the grades of the breakdowns that de-armed the arm: only fast (flip)
    breakdowns -> the flip copy; only structural (core) breaks -> the core copy; both -> the mixed copy,
    which names no base. An empty set cannot come out of ``assemble_call`` (a de-arm always has at least
    one de-arming breakdown); a direct caller passing none gets the grade-neutral mixed copy rather than
    a claim about a base it cannot name."""
    if dearm_grades == frozenset({Grade.FLIP}):
        return _DEARM_FLIP
    if dearm_grades == frozenset({Grade.CORE}):
        return _DEARM_CORE
    return _DEARM_MIXED
