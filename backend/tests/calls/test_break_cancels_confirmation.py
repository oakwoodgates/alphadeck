"""A breakdown cancels the confirmations dated before it, whatever date a later conviction carries
(CALL_LOGIC section 2). Two layers: the real price detectors over made-up prices, night by night, and hand-built
events for the cases that turn on dates and grades. Made-up companies only."""

from __future__ import annotations

import random
import uuid
from datetime import date, timedelta

import pytest

from calls.assembler import assemble_call
from domain.call import CallCard
from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Grade, State, Verdict
from domain.signal import SignalEvent
from domain.thesis import BasketMember, Position
from domain.trading_days import is_scheduled_day
from signals import breakdown, breakout_52w, volume_breakout
from tests.calls.factories import (
    ASOF,
    SID,
    breakdown_event,
    breakout_event,
    dilution_event,
    insider_event,
    make_thesis,
)

_CFG = DEFAULT_CONFIG.model_copy(update={"breakdown_dearm_enabled": True})
CORE, FLIP = Grade.CORE, Grade.FLIP


# --- the real detectors over made-up prices ---------------------------------------------------------


class _Tape:
    """300 quiet sessions between 9.60 and 9.95, then ``story``: one (close, volume) per session. Night
    ``i`` is the story's i-th session and reads only the bars up to it."""

    def __init__(self, story: list[tuple[float, int]]) -> None:
        quiet = [(9.60 + 0.05 * ((i * 7) % 8), 1_000_000) for i in range(300)]
        days: list[date] = []
        d = date(2025, 1, 2)
        while len(days) < len(quiet) + len(story):
            if is_scheduled_day(d):
                days.append(d)
            d += timedelta(days=1)
        self.nights = days[300:]
        self._bars = [
            {"d": d, "open": c, "high": c * 1.004, "low": c * 0.98, "close": c, "volume": v}
            for d, (c, v) in zip(days, quiet + story)
        ]

    def card(self, i: int, filings: list[tuple[int, Grade]]) -> CallCard:
        """The card on night ``i``; ``filings`` = the insider buys, each (night it became public, grade)."""
        night = self.nights[i]
        bars = [b for b in self._bars if b["d"] <= night]
        events = [
            insider_event(grade).model_copy(update={"asof": self.nights[n]})
            for n, grade in filings
            if n <= i
        ]
        for score in (
            volume_breakout.score,
            breakout_52w.score,
            breakdown.flip_score,
            breakdown.core_score,
        ):
            event = score(bars, SID, night, _CFG)
            if event is not None:
                events.append(event)
        return assemble_call(make_thesis(), events, night, _CFG)


def _armed(card: CallCard) -> list[Grade | None]:
    return [m.entry_grade for m in card.armed_members]


def _withheld(card: CallCard) -> list[str]:
    """Each reason's own first words, for the one company."""
    return [r.label.split(":")[0] for m in card.risk_withheld_members for r in m.reasons]


_M = 1_000_000  # an ordinary day's volume; 3x is volume-backed


def test_a_filing_on_the_night_the_breakout_fails_does_not_arm_until_the_base_is_reclaimed():
    # breaks out (momentum only), holds, falls back under the 9.95 base, stays under, reclaims it
    tape = _Tape([(10.90, _M), (10.70, _M), (9.70, _M), (9.60, _M), (10.20, _M)])
    filed = [(2, FLIP)]
    assert tape.card(1, filed).state is State.WARMING  # the breakout alone: one key
    for night in (2, 3):
        card = tape.card(night, filed)
        assert card.state is State.WARMING and card.armed_members == []
        assert card.key_conviction.turned and card.key_confirmation.turned
        assert _withheld(card) == ["Fast breakdown"]
        assert card.risk_withheld_members[0].reasons[0].effect == "de_armed"
    back = tape.card(4, filed)
    assert back.state is State.ARMED and _armed(back) == [FLIP] and _withheld(back) == []


def test_arm_fail_dearm_reclaim_rearm_on_the_same_breakout():
    tape = _Tape([(10.90, _M), (10.70, _M), (9.70, _M), (10.20, _M)])
    filed = [(0, FLIP)]
    cards = [tape.card(i, filed) for i in range(4)]
    assert [_armed(c) for c in cards] == [[FLIP], [FLIP], [], [FLIP]]
    assert _withheld(cards[2]) == ["Fast breakdown"]
    breakouts = {t.event_date for c in cards for t in c.triggers_fired if "breakout" in t.kind}
    assert breakouts == {tape.nights[0]}  # one breakout all the way through


def test_a_second_filing_does_not_rearm_a_dearmed_member():
    tape = _Tape([(10.90, _M), (10.70, _M), (9.70, _M), (9.60, _M), (9.60, _M)])
    filed = [(0, FLIP), (3, FLIP)]
    assert [_armed(tape.card(i, filed)) for i in range(5)] == [[FLIP], [FLIP], [], [], []]


# a volume-backed 52-week breakout, a crash through the 200-day average, a floor near 6, a climb to 8
_CRASH = [(10.90, 3 * _M), (10.80, _M), (9.00, _M), (7.50, _M), (6.00, _M)]
_FLOOR = [(5.90 + 0.05 * ((i * 3) % 5), _M) for i in range(18)]


def test_a_filing_after_the_200_day_break_does_not_arm_the_old_52_week_breakout():
    tape = _Tape(_CRASH + _FLOOR)
    filed = [(0, CORE), (20, CORE)]
    assert _armed(tape.card(1, filed)) == [CORE]
    for night in range(2, len(tape.nights)):
        card = tape.card(night, filed)
        assert card.armed_members == [], night
        assert "Structural break" in _withheld(card), night


def test_a_new_volume_breakout_under_the_old_level_and_the_200_day_average_arms_core():
    tape = _Tape(_CRASH + _FLOOR + [(6.10, _M), (6.15, _M), (8.00, 3 * _M)])
    last = len(tape.nights) - 1
    card = tape.card(last, [(0, CORE), (20, CORE)])
    assert card.state is State.ARMED and _armed(card) == [CORE]
    assert card.verdict is Verdict.CORE_ENTRY and _withheld(card) == []
    # still under the 200-day average: the break is on the card, dated before the new breakout
    broke = next(r.event_date for r in card.risk_signals if r.label.startswith("Structural"))
    assert broke == tape.nights[2] < tape.nights[last]


def test_a_dip_that_holds_the_200_day_average_never_dearms_a_core_entry():
    # back under the 9.95 base, above the average (about 9.8): the fast break fires, no core one does
    tape = _Tape([(10.90, 3 * _M), (10.70, _M), (9.90, _M)])
    card = tape.card(2, [(0, CORE)])
    assert [r.label.split(":")[0] for r in card.risk_signals] == ["Fast breakdown"]
    assert _armed(card) == [CORE] and _withheld(card) == []


# --- hand-built events: ages in days before the as-of -----------------------------------------------


def _aged(event: SignalEvent, days: int) -> SignalEvent:
    return event.model_copy(update={"asof": ASOF - timedelta(days=days)})


def _buy(days: int, grade: Grade = CORE) -> SignalEvent:
    return _aged(insider_event(grade), days)


def _year_high(days: int) -> SignalEvent:
    return _aged(breakout_event(CORE, liveness=45), days)


def _momentum(days: int) -> SignalEvent:
    return _aged(breakout_event(FLIP, 0.45), days)


def _break(days: int, grade: Grade) -> SignalEvent:
    return breakdown_event(grade, asof=ASOF - timedelta(days=days))


def _card(events, cfg: CallConfig = _CFG, position: Position | None = None) -> CallCard:
    return assemble_call(make_thesis(position=position), events, ASOF, cfg)


def test_a_newer_core_confirmation_arms_core_on_its_own_window_and_triggers():
    """The grade does not change, but the member still reads nothing off the cancelled breakout: its
    window would otherwise promise nights on which the member is withheld."""
    old, new, buy = _year_high(20), _aged(breakout_event(CORE), 2), _buy(30)
    card = _card([buy, old, new, _break(10, CORE)])
    assert card.verdict is Verdict.CORE_ENTRY and _armed(card) == [CORE]
    member = card.armed_members[0]
    assert card.arm_until == member.arm_until == ASOF + timedelta(days=8)  # not the old one's 25
    assert [t.event_date for t in member.triggers] == [buy.asof, new.asof]
    assert card.confidence == member.confidence
    assert member.exit_by == _card([buy, new]).exit_by
    # the full evidence stays on the card
    assert {t.event_date for t in card.triggers_fired} == {buy.asof, old.asof, new.asof}
    # and once the newer breakout's window is over, the member is withheld
    later = assemble_call(
        make_thesis(), [buy, old, new, _break(10, CORE)], ASOF + timedelta(days=8), _CFG
    )
    assert later.armed_members == [] and _withheld(later) == ["Structural break"]


def test_a_blocked_member_is_also_read_off_what_stands():
    events = [_buy(30), _year_high(20), _aged(breakout_event(CORE), 2), _break(10, CORE)]
    card = _card([*events, dilution_event()])
    assert card.armed_members == [] and card.arm_until == ASOF + timedelta(days=8)
    assert [r.effect for m in card.risk_withheld_members for r in m.reasons] == ["blocked"]


def test_a_newer_momentum_confirmation_arms_at_its_own_grade():
    card = _card([_buy(40), _year_high(30), _momentum(2), _break(20, CORE)])
    assert card.state is State.ARMED and card.verdict is Verdict.STARTER_ENTRY
    assert (card.conviction_grade, card.confirmation_grade, card.entry_grade) == (CORE, FLIP, FLIP)
    member = card.armed_members[0]
    assert (member.entry_grade, member.verdict) == (FLIP, Verdict.STARTER_ENTRY)
    assert (
        card.arm_until == member.arm_until == ASOF + timedelta(days=8)
    )  # the new breakout's window
    assert card.confidence == member.confidence
    assert "momentum-only" in card.expression
    # the cancelled breakout and its break stay on the card as evidence
    assert len(card.triggers_fired) == 3 and len(card.risk_signals) == 1


def test_both_confirmations_given_back_withholds_with_both_reasons():
    card = _card([_buy(40), _year_high(30), _momentum(2), _break(20, CORE), _break(0, FLIP)])
    assert card.state is State.WARMING and card.armed_members == []
    assert _withheld(card) == ["Structural break", "Fast breakdown"]


def test_a_core_break_also_cancels_an_older_momentum_confirmation():
    card = _card([_buy(40), _year_high(30), _momentum(9), _break(5, CORE)])
    assert card.armed_members == [] and _withheld(card) == ["Structural break"]


@pytest.mark.parametrize("grade", [CORE, FLIP])
def test_a_break_dated_the_breakouts_own_bar_cancels_nothing(grade):
    card = _card([_buy(40), _aged(breakout_event(grade), 3), _break(3, grade)])
    assert _armed(card) == [grade] and _withheld(card) == []


def test_a_late_filing_never_lets_a_fast_break_shake_a_core_entry():
    card = _card([_buy(0), _aged(breakout_event(CORE), 3), _break(0, FLIP)])
    assert _armed(card) == [CORE] and _withheld(card) == []


def test_a_held_member_stays_managing_and_off_the_withheld_group():
    held = Position(entry_price=10.0, opened_on=ASOF - timedelta(days=9), security_id=SID)
    card = _card([_buy(1), _year_high(30), _break(20, CORE)], position=held)
    assert card.state is State.MANAGING and card.risk_withheld_members == []
    row = card.armed_members[0]
    assert (row.security_id, row.verdict, row.entry_grade) == (SID, Verdict.MANAGING, None)
    assert len(card.risk_signals) == 1


def test_with_no_confirmation_required_the_break_is_judged_against_the_latest_trigger():
    cfg = _CFG.model_copy(update={"arming_requires_confirmation": False})
    assert _card([_buy(9), _buy(3, FLIP), _break(5, CORE)], cfg).state is State.ARMED
    assert _card([_buy(9), _break(5, CORE)], cfg).state is State.WARMING


def test_a_computed_conviction_left_with_a_momentum_confirmation_is_withheld_not_dropped():
    """Under the dormant core-confirmation requirement, what stands must still meet it."""
    from signals.revenue_acceleration import DETECTOR_NAME

    screen = _aged(insider_event(CORE), 40).model_copy(
        update={
            "detector": DETECTOR_NAME,
            "provenance": [insider_event().provenance[0].model_copy(update={"source": "xbrl"})],
        }
    )
    events = [screen, _year_high(30), _momentum(2), _break(20, CORE)]
    assert _armed(_card(events)) == [FLIP]
    cfg = _CFG.model_copy(update={"computed_conviction_requires_core_confirmation": True})
    card = _card(events, cfg)
    assert card.armed_members == [] and _withheld(card) == ["Structural break"]


def test_a_break_moves_only_the_member_whose_confirmation_it_cancels():
    """Over many made-up baskets, against the same basket with no breakdown at all: a member no break
    cancels keeps its row, and one a break does cancel is read off what stands or withheld, never dropped.
    """
    rng = random.Random(7)
    ids = [uuid.UUID(int=0xA000 + i) for i in range(3)]
    thesis = make_thesis(
        basket=[BasketMember(ticker=f"QZ{i}", role="", security_id=s) for i, s in enumerate(ids)]
    )
    reads = {"arm_until", "entry_window_closing", "confirmation_grade", "triggers"}
    seen = {"same": 0, "lower": 0, "withheld": 0}
    for _ in range(1500):
        entries, breaks = [], []
        for sid in ids:
            mine = [_buy(rng.randint(0, 25), rng.choice([CORE, FLIP]))]
            mine += [
                make(rng.randint(0, 9))
                for make in (_year_high, _momentum, lambda d: _aged(breakout_event(CORE), d))
                if rng.random() < 0.4
            ]
            if rng.random() < 0.1:
                mine.append(dilution_event())
            entries += [e.model_copy(update={"security_id": sid}) for e in mine]
            breaks += [
                _break(rng.randint(0, 12), g).model_copy(update={"security_id": sid})
                for g in (CORE, FLIP)
                if rng.random() < 0.4
            ]
        clear = {m.security_id: m for m in assemble_call(thesis, entries, ASOF, _CFG).armed_members}
        card = assemble_call(thesis, entries + breaks, ASOF, _CFG)
        armed = {m.security_id: m for m in card.armed_members}
        held_back = {m.security_id for m in card.risk_withheld_members}
        assert armed.keys() <= clear.keys() and clear.keys() - armed.keys() <= held_back
        for sid, was in clear.items():
            confirmed = [e for e in entries if e.security_id == sid and "breakout" in e.kind]
            targeting = [
                b for b in breaks if b.security_id == sid and b.dearm_grade is was.entry_grade
            ]
            cancelled = [e for e in confirmed if any(e.asof < b.asof for b in targeting)]
            if sid not in armed:
                assert len(cancelled) == len(confirmed) or was.entry_grade is CORE
                seen["withheld"] += 1
            elif armed[sid].entry_grade is was.entry_grade:
                # what a cancelled confirmation may move; setup strength also takes every risk on the name
                moved = {"confidence"} | (reads if cancelled else set())
                now = armed[sid].model_dump(exclude=moved)
                assert now == was.model_dump(exclude=moved)
                gone = {(e.asof, e.label) for e in cancelled}
                assert not gone & {(t.event_date, t.label) for t in armed[sid].triggers}
                assert len(cancelled) < len(confirmed)
                seen["same"] += 1
            else:
                assert (was.entry_grade, armed[sid].entry_grade) == (CORE, FLIP) and cancelled
                seen["lower"] += 1
    assert min(seen.values()) > 20, seen
