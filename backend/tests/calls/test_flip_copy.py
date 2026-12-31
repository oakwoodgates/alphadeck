"""The card says why a flip-grade confirmation is not core (CALL_LOGIC §3), and nothing else on the card
moves with the reason. Made-up companies only."""

from __future__ import annotations

import itertools
import uuid
from datetime import date

import pytest

from calls.assembler import assemble_call
from calls.flip_copy import FLIP_COPY, FlipCopy
from domain.call import CallCard
from domain.config import DEFAULT_CONFIG
from domain.enums import FlipReason, Grade, Kind, State
from domain.signal import SignalEvent
from domain.thesis import BasketMember, Position
from tests.calls.factories import (
    ASOF,
    SID,
    breakdown_event,
    breakout_event,
    dilution_event,
    insider_event,
    make_thesis,
)

OTHER = uuid.UUID(int=0x3333)
THIRD = uuid.UUID(int=0x4444)
REASONS: list[FlipReason | None] = [*FlipReason, None]
LABELS = {
    FlipReason.LIGHT_VOLUME: "Momentum-only breakout: made-up tape on 1.1x avg volume",
    FlipReason.WEAK_CLOSE: "Volume-backed breakout: made-up tape on 2.1x avg volume",
    FlipReason.NO_BREAKOUT: "Laggard rotation: made-up tape trails the basket median",
    None: "Made-up confirmation",
}


def _thesis(**overrides):
    return make_thesis(
        basket=[
            BasketMember(ticker="QZAA", role="r", security_id=SID),
            BasketMember(ticker="QZBB", role="r", security_id=OTHER),
            BasketMember(ticker="QZCC", role="r", security_id=THIRD),
        ],
        **overrides,
    )


def _flip(reason: FlipReason | None, sid: uuid.UUID = SID, **updates) -> SignalEvent:
    event = breakout_event(grade=Grade.FLIP, score=0.45, security_id=sid)
    return event.model_copy(update={"flip_reason": reason, "label": LABELS[reason]} | updates)


def _assert_words(card: CallCard, copy: FlipCopy) -> None:
    assert card.key_confirmation.detail == copy.detail
    assert card.counter_case.startswith(copy.caveat)
    assert card.expression == copy.expression


def test_every_reason_has_its_own_words():
    assert set(FLIP_COPY) == set(REASONS)
    for field in ("detail", "caveat", "expression"):
        assert len({getattr(c, field) for c in FLIP_COPY.values()}) == len(REASONS)


@pytest.mark.parametrize("reason", REASONS)
def test_an_armed_card_words_all_three_lines_by_the_reason(reason):
    card = assemble_call(_thesis(), [insider_event(), _flip(reason)], ASOF, DEFAULT_CONFIG)
    assert card.state is State.ARMED and card.confirmation_grade is Grade.FLIP
    _assert_words(card, FLIP_COPY[reason])


def test_only_light_volume_says_the_volume_is_missing():
    """The text never contradicts the trigger's label: volume that came is never called missing, and a
    laggard is never called a breakout of its own."""
    for reason, copy in FLIP_COPY.items():
        for text in (copy.detail, copy.caveat, copy.expression):
            low = text.lower()
            missing = "momentum-only" in low or "hasn't" in low or "not yet volume" in low
            assert missing is (reason is FlipReason.LIGHT_VOLUME), text
            assert ("closed weak" in low) is (reason is FlipReason.WEAK_CLOSE), text
            assert ("laggard" in low) is (reason is FlipReason.NO_BREAKOUT), text


@pytest.mark.parametrize("reason", REASONS)
def test_a_warming_and_a_managing_card_show_the_reason_without_the_caveat(reason):
    warming = assemble_call(_thesis(), [_flip(reason)], ASOF, DEFAULT_CONFIG)
    held = _thesis(position=Position(opened_on=date(2026, 6, 1)))
    managing = assemble_call(held, [insider_event(), _flip(reason)], ASOF, DEFAULT_CONFIG)
    assert (warming.state, managing.state) == (State.WARMING, State.MANAGING)
    for card in (warming, managing):
        assert card.key_confirmation.detail == FLIP_COPY[reason].detail
        assert FLIP_COPY[reason].caveat not in card.counter_case


TIE_ORDER = [FlipReason.WEAK_CLOSE, FlipReason.LIGHT_VOLUME, FlipReason.NO_BREAKOUT, None]


@pytest.mark.parametrize(("nearer", "further"), list(itertools.combinations(TIE_ORDER, 2)))
def test_with_several_reasons_the_one_nearest_to_core_speaks(nearer, further):
    for pair in ((nearer, further), (further, nearer)):
        # across the card, when no member can arm
        events = [_flip(r, sid) for r, sid in zip(pair, (OTHER, THIRD))]
        card = assemble_call(_thesis(), events, ASOF, DEFAULT_CONFIG)
        assert card.key_confirmation.detail == FLIP_COPY[nearer].detail
        # and on one armed member
        armed = assemble_call(
            _thesis(), [insider_event(), *(_flip(r) for r in pair)], ASOF, DEFAULT_CONFIG
        )
        _assert_words(armed, FLIP_COPY[nearer])


@pytest.mark.parametrize("leader", [FlipReason.WEAK_CLOSE, FlipReason.LIGHT_VOLUME])
def test_an_armed_laggard_speaks_for_itself_not_for_the_leader(leader):
    events = [insider_event(), _flip(leader, OTHER), _flip(FlipReason.NO_BREAKOUT)]
    card = assemble_call(_thesis(), events, ASOF, DEFAULT_CONFIG)
    assert card.armed_security_id == SID
    _assert_words(card, FLIP_COPY[FlipReason.NO_BREAKOUT])


def test_a_core_confirmation_beside_a_flip_one_shows_no_flip_words():
    events = [insider_event(), breakout_event(), _flip(FlipReason.WEAK_CLOSE)]
    card = assemble_call(_thesis(), events, ASOF, DEFAULT_CONFIG)
    text = " ".join((card.key_confirmation.detail, card.counter_case, card.expression))
    assert card.confirmation_grade is Grade.CORE
    assert not any(
        line in text for c in FLIP_COPY.values() for line in (c.detail, c.caveat, c.expression)
    )


@pytest.mark.parametrize("reason", REASONS)
def test_the_words_key_on_the_reason_never_the_kind(reason):
    a, b = (
        assemble_call(_thesis(), [insider_event(), _flip(reason, kind=kind)], ASOF, DEFAULT_CONFIG)
        for kind in (Kind.TECHNICAL_BREAKOUT, Kind.LAGGARD)
    )
    assert (a.key_confirmation, a.counter_case, a.expression) == (
        b.key_confirmation,
        b.counter_case,
        b.expression,
    )


def test_an_armed_member_with_no_confirmation_of_its_own_borrows_no_reason():
    """With ``arming_requires_confirmation`` off a conviction can arm alone while another member confirms."""
    cfg = DEFAULT_CONFIG.model_copy(update={"arming_requires_confirmation": False})
    events = [insider_event(), _flip(FlipReason.WEAK_CLOSE, OTHER)]
    card = assemble_call(_thesis(), events, ASOF, cfg)
    assert card.armed_security_id == SID and card.confirmation_grade is None
    assert card.key_confirmation.detail == "Awaiting market confirmation."


def _call(card: CallCard) -> dict:
    out = card.model_dump(mode="json")
    del out["expression"], out["counter_case"], out["key_confirmation"]["detail"]
    return out


def test_the_reason_changes_no_part_of_the_call():
    """Every other field is equal whatever the reason, across states, grades, risks and members."""
    convictions = [
        [],
        [insider_event()],
        [insider_event(grade=Grade.FLIP)],
        [insider_event(), insider_event(security_id=OTHER)],
    ]
    risks = [
        [],
        [dilution_event()],
        [breakdown_event(dearm_grade=Grade.FLIP)],
    ]
    positions = [None, Position(opened_on=date(2026, 6, 1), security_id=SID)]
    states = set()
    for conv, risk, position in itertools.product(convictions, risks, positions):
        thesis = _thesis(position=position)
        cards = [
            assemble_call(
                thesis,
                [*conv, _flip(a, label="same"), _flip(b, OTHER, label="same"), *risk],
                ASOF,
                DEFAULT_CONFIG,
            )
            for a, b in itertools.product(REASONS, repeat=2)
        ]
        states.add(cards[0].state)
        assert all(_call(c) == _call(cards[0]) for c in cards)
    assert states == {State.WARMING, State.ARMED, State.MANAGING}
