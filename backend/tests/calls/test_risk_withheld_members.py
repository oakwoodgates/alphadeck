"""The members a risk withholds from arming: the group, the ``missing[]`` line, and the proof that naming
them changes no call. ``golden/risk_withheld_before.json`` holds each case's card as the assembler built it
before the group existed; every other field must still equal it. Made-up companies only."""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

from calls.assembler import assemble_call
from domain.call import CallCard
from domain.config import DEFAULT_CONFIG
from domain.enums import Grade, Kind, State, Verdict
from domain.thesis import BasketMember, Position
from tests.calls.factories import (
    ASOF,
    breakdown_event,
    breakout_event,
    dilution_event,
    insider_event,
    make_thesis,
)

GOLDEN = Path(__file__).parent / "golden" / "risk_withheld_before.json"
_CFG = DEFAULT_CONFIG.model_copy(update={"breakdown_dearm_enabled": True})

A, B, C, D = (uuid.UUID(int=0xA000 + i) for i in range(4))
TICKERS = {A: "QZAA", B: "QZBB", C: "QZCC", D: "QZDD"}
FLIP_LABEL = "Fast breakdown: fell back below the 8-day breakout base (a de-arm, not a sell)"
BLOCK_LABEL = "Runway ~4 months at current burn; recent ATM shelf on file"

# the only fields the group's arrival may move
MOVED = {"missing", "counter_case", "risk_withheld_members"}


def _core(sid):
    return [insider_event(security_id=sid), breakout_event(security_id=sid)]


def _flip(sid):
    return [insider_event(security_id=sid), breakout_event(Grade.FLIP, 0.45, security_id=sid)]


def _watch(sid):
    return [breakout_event(security_id=sid)]


def _block(sid):
    return dilution_event().model_copy(update={"security_id": sid})


def _dearm(sid, grade=Grade.FLIP):
    return breakdown_event(grade, security_id=sid)


def _held(sid, opened: date = ASOF):
    return Position(entry_price=10.0, opened_on=opened, security_id=sid)


# case -> (events, the open position)
CASES = {
    "all_clear": (_core(A) + _flip(B), None),
    "armed_one_dearmed": (_core(A) + _flip(B) + [_dearm(B)], None),
    "armed_one_blocked": (_core(A) + _core(B) + [_block(B)], None),
    "armed_mixed": (_core(A) + _flip(B) + _core(C) + [_dearm(B), _block(C)], None),
    "all_withheld": (_flip(A) + _core(B) + [_dearm(A), _block(B)], None),
    "two_risks_one_company": (_flip(A) + [_block(A), _dearm(A)], None),
    "mismatched_breakdown": (_core(A) + [_dearm(A)], None),
    "severe_risk_on_watch": (_core(A) + _watch(B) + [_block(B)], None),
    "no_confirmation": ([insider_event(security_id=A), _block(A)], None),
    "held_under_a_risk": (_core(A) + _core(B) + [_block(A)], _held(A)),
    "held_only_and_withheld": (_core(A) + [_block(A)], _held(A)),
    "held_clear_other_withheld": (_core(A) + _flip(B) + [_dearm(B)], _held(A)),
    "position_opens_later": (_core(A) + [_block(A)], _held(A, ASOF + timedelta(days=9))),
}


def _card(name: str) -> CallCard:
    events, position = CASES[name]
    thesis = make_thesis(
        basket=[BasketMember(ticker=t, role="", security_id=s) for s, t in TICKERS.items()],
        position=position,
    )
    return assemble_call(thesis, events, ASOF, _CFG)


def _groups(card: CallCard) -> dict[str, list[tuple[str, str]]]:
    return {
        TICKERS[m.security_id]: [(r.effect, r.label) for r in m.reasons]
        for m in card.risk_withheld_members
    }


@pytest.mark.parametrize("name", CASES)
def test_naming_the_withheld_members_changes_no_call(name):
    before = json.loads(GOLDEN.read_text(encoding="utf-8"))[name]
    after = _card(name).model_dump(mode="json")
    assert set(after) - set(before) == {"risk_withheld_members"}
    assert {k: v for k, v in after.items() if k not in MOVED} == {
        k: v for k, v in before.items() if k not in MOVED
    }
    # every line that is not a risk line stays, in its order
    risk = "Risk must clear before arming"
    assert [m for m in after["missing"] if not m.startswith(risk)] == [
        m for m in before["missing"] if not m.startswith(risk)
    ]


def test_an_armed_card_lists_the_withheld_members_and_lacks_nothing():
    card = _card("armed_mixed")
    assert card.state is State.ARMED and card.missing == []
    assert "Still missing" not in card.counter_case
    assert _groups(card) == {
        "QZCC": [("blocked", BLOCK_LABEL)],
        "QZBB": [("de_armed", FLIP_LABEL)],
    }
    dearm = next(m for m in card.risk_withheld_members if m.security_id == B).reasons[0]
    # the matching risk_signals row carries the sources (invariant #6)
    row = next(r for r in card.risk_signals if r.security_id == B)
    assert (dearm.kind, dearm.event_date, dearm.label) == (row.kind, row.event_date, row.label)
    assert dearm.kind is Kind.BREAKDOWN and row.sources


def test_a_withheld_card_names_each_company_in_its_missing_line():
    card = _card("all_withheld")
    assert card.state is State.WARMING and card.armed_members == []
    assert card.missing == [
        f"Risk must clear before arming QZAA: {FLIP_LABEL}",
        f"Risk must clear before arming QZBB: {BLOCK_LABEL}",
    ]
    assert set(_groups(card)) == {"QZAA", "QZBB"}


def test_a_member_with_two_risks_is_listed_once_with_both_reasons():
    assert _groups(_card("two_risks_one_company")) == {
        "QZAA": [("blocked", BLOCK_LABEL), ("de_armed", FLIP_LABEL)]
    }


@pytest.mark.parametrize(
    "name", ["all_clear", "mismatched_breakdown", "severe_risk_on_watch", "no_confirmation"]
)
def test_a_risk_that_withholds_no_arm_lists_no_one(name):
    assert _card(name).risk_withheld_members == []


@pytest.mark.parametrize("name", CASES)
def test_a_company_is_on_one_list_only(name):
    card = _card(name)
    ids = [
        m.security_id
        for m in (*card.armed_members, *card.watch_members, *card.risk_withheld_members)
    ]
    assert len(ids) == len(set(ids))


def test_a_held_member_leads_the_armed_list_and_is_not_repeated():
    card = _card("held_under_a_risk")
    assert card.state is State.MANAGING and card.missing == []
    assert card.armed_members[0].security_id == A
    assert card.armed_members[0].verdict is Verdict.MANAGING
    assert card.risk_withheld_members == []
    assert any(r.security_id == A for r in card.risk_signals)  # its risk still shows there
    assert set(_groups(_card("held_clear_other_withheld"))) == {"QZBB"}


def test_a_card_stored_before_the_field_loads_with_an_empty_group():
    for stored in json.loads(GOLDEN.read_text(encoding="utf-8")).values():
        assert "risk_withheld_members" not in stored
        assert CallCard.model_validate(stored).risk_withheld_members == []


def test_no_substance_change_against_cards_stored_before_the_field():
    """What an edition cut compares (``editions.cut.substance``) is equal on every case, though the full
    card is not."""
    from editions.cut import substance
    from scoreboard.diff import count

    stored = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for name in CASES:
        card = _card(name)
        diff = substance(card.thesis_id, [CallCard.model_validate(stored[name])], [card])
        assert count([diff]).n_theses_changed == 0, name
