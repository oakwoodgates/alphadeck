from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from uuid import UUID

from calls.confidence import confidence
from calls.counter_case import deterministic_counter_case
from calls.grading import call_grade, grade_rank, weaker_grade
from domain.call import (
    CallCard,
    KeyState,
    MemberCall,
    RiskWithheldMember,
    RiskWithheldReason,
    TriggerRef,
)
from domain.config import CallConfig
from domain.enums import Grade, Kind, Role, State, Verdict
from domain.signal import SignalEvent
from domain.thesis import Catalyst, Thesis
from domain.trading_days import is_scheduled_day, next_scheduled_day
from signals.common import entry_signal_is_live, window_end
from signals.conviction_source import is_computed_conviction
from signals.revenue_acceleration import DETECTOR_NAME as REVENUE_ACCEL_DETECTOR

# The LLM supplies counter-case prose via this hook; it never sets state/verdict/grade/triggers.
CounterCaseFn = Callable[[Thesis, list[SignalEvent], list[str], list[str]], str]


# --- which KEY does an event turn? (the two-key partition, §2) -------------------------------------
# Kind membership is the rule, with one exception set by `cfg.revenue_accel_key`. The exception keys
# on `SignalEvent.detector`, not the kind, because several detectors emit `Kind.CATALYST`.
# Every kind-membership read in this module goes through these two, so the partition has one
# definition.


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
    """Whether the member may arm under ``cfg.computed_conviction_requires_core_confirmation``.

    Off (the default): always True. On: a member whose only live conviction is a computed screen
    (``signals/conviction_source.py``) arms only against a CORE confirmation; any non-computed
    conviction leaves the ordinary rule in place. Reads the confirmation grade, not the entry grade,
    because the requirement is on the confirmation alone.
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
    """Pure, deterministic call assembler: same (thesis, events, asof, cfg, held) -> same CallCard.

    ``held`` holds the split-night hold's lines (CALL_LOGIC §2b), one per member whose price-path
    triggers were held. The caller has already removed those triggers from ``events``; the lines are
    appended to ``missing`` so a hold is never silent (invariant #6). See docs/CALL_LOGIC.md.
    """
    fired_entry = [e for e in events if e.role == Role.ENTRY_TRIGGER and e.fired]
    active_risk = [e for e in events if e.role == Role.RISK_SIGNAL and e.fired]
    # Two risk mechanisms, split on a property (``dearm_grade``), never on kind: a grade-blind block
    # (dilution) withholds the name at any grade; a grade-aware de-arm (a breakdown) de-arms an
    # armed entry only when its ``dearm_grade`` matches the member's entry grade.
    block_risks = [r for r in active_risk if r.dearm_grade is None]
    dearm_risks = [r for r in active_risk if r.dearm_grade is not None]

    # Date-aware liveness (§2): a fired entry trigger counts only while the first session after this
    # night is on or before its window's end, so no night shows a trigger nobody can act on.
    # ``e.asof`` is the fire date, so a firing ages out on its own clock. An Armed call can end sooner:
    # a severe risk withholds the member, or a break cancels the confirmation it rests on (below).
    live_entry = [e for e in fired_entry if _live(e, asof)]

    # Two keys + co-location (§2): a conviction trigger only warms; arming needs a confirmation on
    # the same security.
    conv_secs = {e.security_id for e in live_entry if _is_conviction(e, cfg)}
    conf_secs = {e.security_id for e in live_entry if _is_confirmation(e, cfg)}
    armed_secs = conv_secs & conf_secs
    conviction_on = bool(conv_secs)
    confirmation_on = bool(conf_secs)

    # Per-member risk scoping: a severe grade-blind risk withholds only the name it is on, never the
    # theme. Breakdowns take the grade-aware path instead.
    blocked_secs = {r.security_id for r in block_risks if r.score >= cfg.risk_block_severity}
    # The members that could arm on their keys: the co-located ones (conviction alone can arm when the
    # config doesn't require confirmation). The actionable members are these less the risk-blocked and
    # the de-armed, ranked for the menu; the headline is the top one.
    pool = armed_secs if cfg.arming_requires_confirmation else (armed_secs or conv_secs)
    # Applied to the pool rather than `armed_secs` so it also covers the conviction-alone branch: a
    # computed screen without a core confirmation must not arm under either arming mode.
    arming_pool = {s for s in pool if _key1_requirement_met(s, live_entry, cfg)}
    # Grade-aware de-arm (``_standing_triggers``): a member with nothing left to arm on is withheld by
    # the breaks that cancelled it. One with something left is read off what stands (``call_entry``):
    # its grades, clocks, setup strength and triggers. ``live_entry`` stays the full evidence, for the
    # state and ``triggers_fired``.
    dearmed_by: dict[UUID, list[SignalEvent]] = {}
    call_entry = live_entry
    for sec in arming_pool:
        standing, breaks = _standing_triggers(sec, live_entry, dearm_risks, cfg)
        if not standing:
            dearmed_by[sec] = breaks
        elif breaks:
            call_entry = [e for e in call_entry if e.security_id != sec or e in standing]
    withheld_secs = blocked_secs | dearmed_by.keys()
    ranked_actionable = rank_members(arming_pool - withheld_secs, call_entry, asof, cfg)
    # The security we grade for the thesis-level headline — and that the Board/Decision Queue show.
    armed_sec = ranked_actionable[0] if ranked_actionable else None

    # Two grades, kept distinct (§4): the CONVICTION grade is the thesis quality; the ENTRY grade is
    # the weaker of the two keys and drives the verdict the operator acts on. Graded on the armed
    # security when armed, else across the live basket (so a Warming card still shows core conviction).
    scope = armed_sec
    conviction_events = [
        e
        for e in call_entry
        if _is_conviction(e, cfg) and (scope is None or e.security_id == scope)
    ]
    confirmation_events = [
        e
        for e in call_entry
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
            or r in dearmed_by.get(r.security_id, ())  # a breakdown that de-armed it
        )
    ]
    can_arm = bool(ranked_actionable)
    risk_blocked = bool(arming_pool) and not can_arm and bool(blocking_risks)
    # Did a breakdown cause the withhold? Drives the de-arm expression (a signal-validity event,
    # never a sell: invariants #4, #5), distinct from a pre-arm risk block.
    dearmed = risk_blocked and any(r.dearm_grade is not None for r in blocking_risks)
    # Which breakdown de-armed it picks the de-arm copy: the matched entry grades of the de-armed
    # members. Not the card's own entry_grade, which a de-armed card computes across the whole
    # basket.
    dearm_grades = frozenset(r.dearm_grade for r in blocking_risks if r.dearm_grade is not None)

    state = _state(thesis, live_entry, asof, can_arm, risk_blocked, cfg)

    # Graded confirmation (§3): a flip confirmation still arms, with capped confidence, a counter-case
    # caveat and, on a core conviction, a cautious expression. The flag needs an Armed card whose headline
    # member has a flip confirmation: a momentum-only breakout, a volume-backed one that closed weak or a
    # laggard.
    momentum_only = (
        bool(confirmation_events) and confirmation_grade != Grade.CORE and state == State.ARMED
    )
    # A STARTER = any armed call whose entry grade is flip — i.e. EITHER key is weak (a flip
    # confirmation OR a flip conviction). Drives the confidence cap so an enter-small call never reads
    # loud: the weak key has to pull confidence down even when the other key is strong (§7).
    is_starter = state == State.ARMED and entry_grade == Grade.FLIP

    # A risk line is about the card: with a member actionable the card lacks nothing, and the withheld
    # members are named in their own group below.
    missing = _missing(
        conviction_on,
        confirmation_on,
        [] if can_arm else blocking_risks,
        {m.security_id: m.ticker for m in reversed(thesis.basket) if m.security_id is not None},
        held,
    )

    # Confidence is an ARMED-state metric (§7): the Armed card's bar. For a not-yet card
    # (Incubating/Warming) it is None: computed across the basket it would noisy-OR unrelated
    # breakouts into a false "high". When armed it is scoped to the armed security's live triggers.
    confidence_value = (
        confidence(
            [e for e in call_entry if e.security_id == armed_sec],
            [r for r in active_risk if r.security_id == armed_sec],
            cfg,
            is_starter=is_starter,
        )
        if state == State.ARMED and armed_sec is not None
        else None
    )

    # Two fire-date-anchored clocks (§6). exit_by = the HOLD horizon (the conviction key) and drives
    # the catalyst surface; arm_until = the ENTRY window (the confirmation key), which lapses on the
    # first night whose next session is after it (through ``_live``). Both are anchored to each
    # trigger's fire date, so they do not slide as asof advances.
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

    # The Confirmation key's detail: awaiting when no member has a live confirmation, else by
    # ``confirmation_grade``, where anything but core reads as momentum-only. It does not test the state,
    # so a Warming or Managing card with a flip confirmation shows that detail without the caveat above.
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

    # The per-member menu: the actionable armed members, ranked by ``rank_members``, then the
    # confirmation-only "watch" tier. The headline above is armed_members[0].
    armed_members = [
        _member_call(sec, call_entry, active_risk, asof, cfg, withheld=False)
        for sec in ranked_actionable
    ]
    watch_secs = sorted(
        conf_secs - conv_secs,
        key=lambda s: (grade_rank(_confirmation_grade(s, call_entry, cfg)), s.int),
        reverse=True,
    )
    watch_members = [
        _member_call(sec, call_entry, active_risk, asof, cfg, withheld=sec in withheld_secs)
        for sec in watch_secs
    ]
    risk_withheld_members = [
        RiskWithheldMember(
            security_id=sec,
            reasons=[
                RiskWithheldReason(
                    effect="blocked" if r.dearm_grade is None else "de_armed",
                    label=r.label,
                    kind=r.kind,
                    event_date=r.asof,
                )
                for r in blocking_risks
                if r.security_id == sec
            ],
        )
        for sec in rank_members({r.security_id for r in blocking_risks}, call_entry, asof, cfg)
    ]

    # Per-member Managing attribution (§4): when the open position names a security, that member's
    # call leads armed_members with verdict = managing and confidence = None; its grades, clocks and
    # triggers are unchanged. The held name never sits in the watch tier or the risk-withheld group.
    # State is MANAGING only when the as-of position is open, so a future-dated fill attributes nothing.
    position = thesis.position
    if state is State.MANAGING and position is not None and position.security_id is not None:
        held = position.security_id
        held_call = _member_call(
            held, call_entry, active_risk, asof, cfg, withheld=held in withheld_secs
        ).model_copy(
            # entry_window_closing too: the held name is past its entry, so an "entry window closing"
            # flag would be noise on a Managing row (invariant #7: that loudness belongs to Armed)
            update={"verdict": Verdict.MANAGING, "confidence": None, "entry_window_closing": False}
        )
        armed_members = [held_call] + [m for m in armed_members if m.security_id != held]
        watch_members = [m for m in watch_members if m.security_id != held]
        risk_withheld_members = [m for m in risk_withheld_members if m.security_id != held]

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
        risk_withheld_members=risk_withheld_members,
    )


def _live(e: SignalEvent, asof: date) -> bool:
    """A fired entry trigger counts while the first session after ``asof`` is on or before its
    fire date (``e.asof``) plus ``alpha_liveness_days``.
    """
    if e.alpha_liveness_days is None:
        raise ValueError("fired entry trigger is missing alpha_liveness_days")
    return entry_signal_is_live(e.asof, e.alpha_liveness_days, asof)


def _confirmation_grade(sec: UUID, live_entry: list[SignalEvent], cfg: CallConfig) -> Grade | None:
    return call_grade(_confirmation_events(sec, live_entry, cfg))


def _entry_grade(sec: UUID, live_entry: list[SignalEvent], cfg: CallConfig) -> Grade | None:
    """The member's ENTRY grade: the weaker of its conviction and confirmation keys (§4)."""
    return weaker_grade(
        call_grade(_conviction_events(sec, live_entry, cfg)),
        call_grade(_confirmation_events(sec, live_entry, cfg)),
    )


def _standing_triggers(
    sec: UUID, live_entry: list[SignalEvent], breakdowns: list[SignalEvent], cfg: CallConfig
) -> tuple[list[SignalEvent], list[SignalEvent]]:
    """The de-arm rule (CALL_LOGIC §2): a severe breakdown targeting the member's entry grade cancels
    every confirmation dated before it, and the grade is then read again from what stands. Returns the
    member's live triggers still standing (empty: it cannot arm) and the breakdowns that cancelled.
    """
    standing = [e for e in live_entry if e.security_id == sec]
    severe = [r for r in breakdowns if r.security_id == sec and r.score >= cfg.risk_block_severity]
    # with no confirmation (``arming_requires_confirmation`` off) the arm rests on its latest trigger
    basis = _confirmation_events(sec, standing, cfg) or [max(standing, key=lambda e: e.asof)]
    breaks: list[SignalEvent] = []
    while basis:
        grade = _entry_grade(sec, standing, cfg)
        hits = [r for r in severe if r.dearm_grade is grade and any(e.asof < r.asof for e in basis)]
        if not hits:
            break
        breaks += hits
        cutoff = max(r.asof for r in hits)
        cancelled = [e for e in basis if e.asof < cutoff]
        basis = [e for e in basis if e not in cancelled]
        standing = [e for e in standing if e not in cancelled]
    if not basis or not _key1_requirement_met(sec, standing, cfg):
        return [], breaks
    return standing, breaks


def rank_members(
    secs: set[UUID], live_entry: list[SignalEvent], asof: date, cfg: CallConfig
) -> list[UUID]:
    """Rank armed members best-first by the tuple (is_fresh, entry-grade rank, is_own, runway_days,
    conviction score, id), never fused into one score. Runway is the conviction hold clock
    (``exit_by - asof``), not the dilution cash runway; under ``cfg.headline_lapsing_soon_days`` a
    member is not fresh and ranks below every fresh one regardless of grade.
    """

    def key(sec: UUID) -> tuple[bool, int, bool, int, float, int]:
        conv = _conviction_events(sec, live_entry, cfg)
        conf = _confirmation_events(sec, live_entry, cfg)
        exit_by = _clock(conv)
        # liveness runway in days; no liveness window (None) = effectively unbounded (date.max) -> "fresh"
        runway_days = ((exit_by or date.max) - asof).days
        is_fresh = runway_days >= cfg.headline_lapsing_soon_days
        conviction_score = max((e.score for e in conv), default=0)
        # Own above theme within the same band and grade. Read off `conv` (the classified
        # convictions) so an event reclassified out of Key 1 cannot count as the member's own
        # conviction.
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
    *,
    withheld: bool,
) -> MemberCall:
    """One basket member's own call. An armed member (co-located, not ``withheld`` by a risk) gets a
    verdict and confidence; a confirmation-only "watch" member gets its grades and clocks but no
    verdict."""
    conv = _conviction_events(sec, live_entry, cfg)
    conf = _confirmation_events(sec, live_entry, cfg)
    conviction_grade = call_grade(conv)
    confirmation_grade = call_grade(conf)
    # theme-armed: this member's conviction is the theme fallback, not its own. A display flag only.
    theme_armed = any(e.kind is Kind.THEME_CONVICTION for e in conv) and not any(
        e.kind in cfg.own_conviction_kinds for e in conv
    )
    member_risk = [r for r in active_risk if r.security_id == sec]
    # Applied here as well as at the thesis level so the menu and the headline never disagree about
    # whether a name armed.
    armed = (
        bool(conv)
        and (bool(conf) or not cfg.arming_requires_confirmation)
        and not withheld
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
        # entry_window_closing = the ENTRY window closing: few trading sessions left through
        # arm_until. Display only; no decision above reads it.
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
        # core conviction (full size): a full core entry only when the confirmation is core too;
        # otherwise a STARTER that upgrades when a core confirmation lands.
        return Verdict.CORE_ENTRY if entry_grade == Grade.CORE else Verdict.STARTER_ENTRY
    # Warming: a hold-worthy conviction is a real thesis waiting on confirmation (not_yet); a
    # short-horizon flip conviction is sentiment (flip_only).
    if conviction_grade == Grade.FLIP and not conviction_holdable:
        return Verdict.FLIP_ONLY
    return Verdict.NOT_YET


def sessions_left(asof: date, until: date) -> int:
    """Trading sessions strictly after ``asof`` through ``until`` inclusive; ``0`` when
    ``until <= asof``. Counted on ``domain.trading_days.is_scheduled_day``, so a market holiday is
    not a session (CALL_LOGIC §6)."""
    n = 0
    d = asof + timedelta(days=1)
    while d <= until:
        if is_scheduled_day(d):
            n += 1
        d += timedelta(days=1)
    return n


def _entry_window_closing(asof: date, arm_until: date | None, cfg: CallConfig) -> bool:
    """True when the entry window (``arm_until``) has at most ``cfg.entry_window_closing_sessions``
    trading sessions left. ``None`` (no confirmation clock) and a lapsed window never flag.
    """
    if arm_until is None or next_scheduled_day(asof) > arm_until:
        return False
    return sessions_left(asof, arm_until) <= cfg.entry_window_closing_sessions


def _clock(events: list[SignalEvent]) -> date | None:
    """The latest ``signals.common.window_end`` over a set of triggers; None if none carry one."""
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
    tickers: Mapping[UUID, str],
    held: Sequence[str] = (),
) -> list[str]:
    """What the CARD lacks to arm. ``blocking_risks`` is empty when some member can arm; each line names
    the company its risk is on (``tickers``)."""
    missing: list[str] = []
    if not conviction_on:
        missing.append("Conviction trigger (e.g. insider cluster / structural catalyst)")
    if not confirmation_on:
        missing.append("Volume-confirmed breakout (the confirmation key)")
    for r in blocking_risks:
        ticker = tickers.get(r.security_id)
        who = f" {ticker}" if ticker else ""
        missing.append(f"Risk must clear before arming{who}: {r.label}")
    # The split-night hold's lines (CALL_LOGIC §2b)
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
            # A breakdown de-armed the arm: a signal-validity event, never a sell instruction
            # (invariants #4, #5).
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


# --- the de-arm copy (operator-approved, verbatim) ------------------------------------------------
# Chosen by which breakdown de-armed the arm (`dearm_grades`). The numbers are written into the
# approved prose (`breakout_base_window`, `breakdown_core_sma_window`); `test_expression_boundary`
# pins both dials so a retune fails loudly. CALL_LOGIC §2 lists the re-arm routes the copy omits.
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
    """The de-arm copy for the de-arming breakdowns' grades: {FLIP} -> flip copy, {CORE} -> core
    copy, anything else (both, or empty) -> the mixed copy, which names no base."""
    if dearm_grades == frozenset({Grade.FLIP}):
        return _DEARM_FLIP
    if dearm_grades == frozenset({Grade.CORE}):
        return _DEARM_CORE
    return _DEARM_MIXED
