from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest

from calls.assembler import assemble_call
from domain.config import DEFAULT_CONFIG
from domain.enums import FlipReason, Grade, Kind, Role, State
from domain.split_hold import Hold, SplitStep
from domain.thesis import BasketMember, Thesis
from domain.trading_days import is_scheduled_day
from pipeline import core
from signals import breakout_52w, laggard, split_hold, volume_breakout
from tests.calls.factories import breakout_event, insider_event

_LEADER = uuid.UUID(int=0x1EAD)
_B = uuid.UUID(int=0x0B)  # the laggard candidate
_C = uuid.UUID(int=0x0C)  # a co-mover, not lagging
_TID = uuid.UUID(int=0x7777)
_ASOF = date(
    2026, 6, 2
)  # == the factory ASOF, so the injected breakout/insider events are live here


class _FakePit:
    """The narrow slice of the point-in-time view the laggard detector reads: ascending EOD closes per
    security, dated on the sessions up to ``_ASOF`` or to the member's own ``ends``."""

    asof = _ASOF

    def __init__(
        self,
        closes_by_sid: dict[uuid.UUID, list[float]],
        ends: dict[uuid.UUID, date] | None = None,
    ) -> None:
        self._closes = closes_by_sid
        self._ends = ends or {}

    def price_history(self, security_id, lookback_days=None):
        closes = self._closes.get(security_id, [])
        days = _days_to(self._ends.get(security_id, _ASOF), len(closes))
        return [{"d": d, "close": c} for d, c in zip(days, closes)]


def _days_to(end: date, n: int) -> list[date]:
    """``end`` and the ``n - 1`` sessions before it, ascending."""
    out = [end]
    while len(out) < n:
        d = out[-1] - timedelta(days=1)
        while not is_scheduled_day(d):
            d -= timedelta(days=1)
        out.append(d)
    return out[::-1][-n:] if n else []


def _ramp(segments: list[tuple[int, float, float]]) -> list[float]:
    """Concatenated linear ramps: each ``(n, start, end)`` is ``n`` bars from ``start`` to ``end``."""
    out: list[float] = []
    for n, s, e in segments:
        out += [s + (e - s) * (i / max(n - 1, 1)) for i in range(n)]
    return out


# LEADER: flat then +40% over the last 30 bars (the breakout name; 30d return ~= +0.40)
_LEADER_UP = _ramp([(180, 100.0, 100.0), (30, 100.0, 140.0)])
# C: flat then +20% over the last 30 bars (a co-mover at the basket median; not lagging)
_C_UP = _ramp([(180, 100.0, 100.0), (30, 100.0, 120.0)])
# B: a long uptrend (60 -> 160) then a mild -5% pullback -> ABOVE its 200d SMA but a low 30d return
_B_LAG = _ramp([(180, 60.0, 160.0), (30, 160.0, 152.0)])


def _thesis() -> Thesis:
    return Thesis(
        id=_TID,
        name="Rotation basket",
        narrative="a moving theme with a laggard",
        ticker=None,
        basket=[
            BasketMember(ticker="LEAD", role="leader", security_id=_LEADER),
            BasketMember(ticker="LAGB", role="laggard", security_id=_B),
            BasketMember(ticker="COMV", role="co-mover", security_id=_C),
        ],
    )


def _leader_breakout():
    # a live volume_breakout on the leader (kind TECHNICAL_BREAKOUT), fire-dated at _ASOF
    return breakout_event(grade=Grade.CORE, security_id=_LEADER)


def test_fixture_returns_are_what_the_rule_needs():
    """Anchor the tape: LEADER +40%, C +20%, B -5% over 30 bars; the basket median is +20%, so the
    threshold (median - 15pts) is +5% and B (-5%) is the sole laggard. B sits above its 200d SMA."""
    cfg = DEFAULT_CONFIG
    assert round(laggard._return(_LEADER_UP, cfg.laggard_return_days), 2) == 0.40
    assert round(laggard._return(_C_UP, cfg.laggard_return_days), 2) == 0.20
    assert round(laggard._return(_B_LAG, cfg.laggard_return_days), 2) == -0.05
    assert _B_LAG[-1] >= laggard._sma(_B_LAG, cfg.laggard_trend_sma_window)  # uptrend intact


def test_laggard_fires_for_the_lagging_uptrend_member():
    pit = _FakePit({_LEADER: _LEADER_UP, _B: _B_LAG, _C: _C_UP})
    out = laggard.detect(pit, _thesis(), [_leader_breakout()], _ASOF, DEFAULT_CONFIG)
    assert [e.security_id for e in out] == [_B]  # only B — LEADER is the leader, C isn't lagging
    ev = out[0]
    assert ev.kind is Kind.LAGGARD and ev.role is Role.ENTRY_TRIGGER
    assert ev.grade is Grade.FLIP  # a flip sympathy confirmation, never a core (R4)
    assert ev.flip_reason is FlipReason.NO_BREAKOUT
    assert ev.asof == _ASOF  # fire-dated at the leader's breakout bar, not the query asof
    assert ev.alpha_liveness_days == DEFAULT_CONFIG.laggard_alpha_liveness_days
    d = ev.provenance[0].detail
    assert d["median"] == 0.2 and d["threshold"] == 0.05 and d["ret"] == -0.05


def test_no_fire_without_a_leader_breakout():
    """No live volume_breakout in the stream -> no rotation cue -> nothing fires (R3)."""
    pit = _FakePit({_LEADER: _LEADER_UP, _B: _B_LAG, _C: _C_UP})
    assert laggard.detect(pit, _thesis(), [], _ASOF, DEFAULT_CONFIG) == []


def test_no_fire_when_not_in_uptrend():
    """Same lag, but B's close is BELOW its 200d SMA (a downtrend) -> the uptrend gate blocks it."""
    b_down = _ramp([(180, 160.0, 60.0), (30, 60.0, 57.0)])  # ret30 ~ -5% but close << 200d SMA
    assert b_down[-1] < laggard._sma(b_down, DEFAULT_CONFIG.laggard_trend_sma_window)
    pit = _FakePit({_LEADER: _LEADER_UP, _B: b_down, _C: _C_UP})
    assert laggard.detect(pit, _thesis(), [_leader_breakout()], _ASOF, DEFAULT_CONFIG) == []


def test_no_fire_when_not_lagging():
    """B keeps its uptrend but rallies +9% over 30 bars -> above the (median - 15pt) bar -> no fire."""
    b_keeping_up = _ramp([(180, 60.0, 160.0), (30, 160.0, 175.0)])  # ret30 ~ +9%
    pit = _FakePit({_LEADER: _LEADER_UP, _B: b_keeping_up, _C: _C_UP})
    assert laggard.detect(pit, _thesis(), [_leader_breakout()], _ASOF, DEFAULT_CONFIG) == []


def test_laggard_arms_a_co_located_conviction_name():
    """R4 end-to-end: B carries an OWN conviction (insider) but hasn't broken out; the laggard supplies
    the confirmation key, so co-location (conv ∩ conf) ARMS B. The leader (breakout, no conviction)
    stays in the watch tier; the laggard is the arm, exactly as ratified."""
    pit = _FakePit({_LEADER: _LEADER_UP, _B: _B_LAG, _C: _C_UP})
    member_events = [_leader_breakout(), insider_event(security_id=_B)]
    lag_events = laggard.detect(pit, _thesis(), member_events, _ASOF, DEFAULT_CONFIG)
    assert [e.security_id for e in lag_events] == [_B]

    card = assemble_call(_thesis(), member_events + lag_events, _ASOF, DEFAULT_CONFIG)
    assert card.state is State.ARMED
    armed = {m.security_id for m in card.armed_members}
    assert _B in armed  # the laggard armed the conviction name that hadn't run yet
    assert (
        _LEADER not in armed
    )  # breakout-only -> the watch tier, never armed on confirmation alone
    assert _LEADER in {m.security_id for m in card.watch_members}


def test_leaders_and_unresolved_members_never_fire():
    """A name that itself broke out is a leader, not a laggard (excluded); an unresolved member (no
    security_id) is skipped without a None-keyed event."""
    thesis = _thesis()
    thesis.basket.append(BasketMember(ticker="GHOST", role="unresolved", security_id=None))
    # give the leader AND B both a breakout: B is now a leader too -> B cannot be its own laggard
    pit = _FakePit({_LEADER: _LEADER_UP, _B: _B_LAG, _C: _C_UP})
    events = [_leader_breakout(), breakout_event(grade=Grade.FLIP, security_id=_B)]
    assert laggard.detect(pit, thesis, events, _ASOF, DEFAULT_CONFIG) == []


# --- only returns that end on one session are compared -------------------------------------------------

_D = uuid.UUID(int=0x0D)
_PRIOR = date(2026, 6, 1)  # the session before _ASOF
_SATURDAY = date(2026, 5, 30)
# D: a long uptrend, then -10% over 30 bars: in the median it would hide B's lag, and it would lag itself
_D_LAG = _ramp([(180, 60.0, 160.0), (30, 160.0, 144.0)])
_ALL = {_LEADER: _LEADER_UP, _B: _B_LAG, _C: _C_UP, _D: _D_LAG}


def _run(ends, view=lambda pit: pit, closes=_ALL):
    out = laggard.detect(
        view(_FakePit(closes, ends)), _four(), [_leader_breakout()], _ASOF, DEFAULT_CONFIG
    )
    return {e.security_id: e.provenance[0].detail["median"] for e in out}


def _four() -> Thesis:
    thesis = _thesis()
    thesis.basket.append(BasketMember(ticker="LATE", role="m", security_id=_D))
    return thesis


def test_a_member_without_the_sessions_bar_is_out_of_the_median_and_never_the_laggard():
    assert _run({}) == {_D: 0.075}  # all four compared: D's return hides B's lag
    assert _run({_D: _PRIOR}) == {_B: 0.2}  # D's return ends a day early: B's lag is seen


def test_a_night_most_of_the_basket_missed_is_compared_on_the_session_they_share():
    assert _run({_LEADER: _PRIOR, _B: _PRIOR, _C: _PRIOR}) == {_B: 0.2}  # only D has tonight's bar
    assert _run(dict.fromkeys(_ALL, _PRIOR)) == {_D: 0.075}  # nobody has it


def test_a_leader_left_out_of_the_median_is_still_the_cue():
    closes = _ALL | {_D: _C_UP}
    assert _run({_B: _PRIOR, _C: _PRIOR, _D: _PRIOR}, closes=closes) == {_B: 0.2}


def test_align_takes_the_most_shared_session_the_newer_on_a_tie_and_never_a_non_session():
    a, b, c = _LEADER, _B, _C
    assert laggard.align({a: _ASOF, b: _PRIOR, c: _PRIOR}) == (_PRIOR, {a: _ASOF})
    assert laggard.align({a: _ASOF, b: _PRIOR}) == (_ASOF, {b: _PRIOR})
    assert laggard.align({a: _SATURDAY, b: _SATURDAY, c: _PRIOR}) == (
        _PRIOR,
        {a: _SATURDAY, b: _SATURDAY},
    )
    assert laggard.align({a: _SATURDAY}) == (None, {a: _SATURDAY})
    assert laggard.align({}) == (None, {})


def test_a_held_members_cut_bars_are_not_compared():
    """The held view stops at the bar before the step, so the held member's return ends early."""
    step = SplitStep(_PRIOR, _ASOF, 1.0, 16.0, 1000.0, 60.0)
    held = _run({}, view=lambda pit: split_hold.HeldPriceView(pit, {_D: Hold(step, "why")}))
    assert held == {_B: 0.2}


# --- a laggard is never created already expired ------------------------------------------------------


def _leader_on(day: date):
    """The leader's breakout ``day``: the CORE one, live for longer than a laggard's window."""
    return breakout_event(grade=Grade.CORE, security_id=_LEADER).model_copy(
        update={"asof": day, "alpha_liveness_days": DEFAULT_CONFIG.breakout_52w_alpha_liveness_days}
    )


_LAST_LIVE, _FIRST_DEAD = date(2026, 5, 19), date(2026, 5, 18)  # 14 and 15 days before _ASOF
_SESSIONS = DEFAULT_CONFIG.model_copy(
    update={"laggard_alpha_liveness_unit": "sessions", "laggard_alpha_liveness_sessions": 5}
)


@pytest.mark.parametrize(
    ("cfg", "live", "dead"),
    [
        (DEFAULT_CONFIG, _LAST_LIVE, _FIRST_DEAD),
        # five sessions, over a weekend and Memorial Day (May 25)
        (_SESSIONS, date(2026, 5, 27), date(2026, 5, 26)),
    ],
    ids=["calendar", "sessions"],
)
def test_no_laggard_once_the_leaders_breakout_is_past_the_window(cfg, live, dead):
    pit = _FakePit({_LEADER: _LEADER_UP, _B: _B_LAG, _C: _C_UP})
    (ev,) = laggard.detect(pit, _thesis(), [_leader_on(live)], _ASOF, cfg)
    assert (ev.security_id, ev.asof) == (_B, live)
    assert laggard.detect(pit, _thesis(), [_leader_on(dead)], _ASOF, cfg) == []
    # the freshest leader is the anchor: an old one beside a live one changes nothing
    both = [_leader_on(dead), _leader_on(live)]
    assert [e.asof for e in laggard.detect(pit, _thesis(), both, _ASOF, cfg)] == [live]


def test_a_held_night_never_names_a_laggard_that_was_already_over(monkeypatch):
    """The held view ends two members' bars a day early, so only the run without the hold finds the
    laggard: named while it was live, silent once it is over."""
    step = SplitStep(_PRIOR, _ASOF, 1.0, 16.0, 1000.0, 60.0)
    held = {_LEADER: Hold(step, "why"), _C: Hold(step, "why")}

    def card(day):
        pit = _FakePit({_LEADER: _LEADER_UP, _B: _B_LAG, _C: _C_UP})
        pit.thesis_catalyst_facts = lambda thesis_id: []
        monkeypatch.setattr(core.split_hold, "find_holds", lambda *a, **k: held)
        monkeypatch.setattr(core, "registered_detectors", lambda: [_only_leader(day)])
        monkeypatch.setattr(core.theme_conviction, "detect_fact", lambda *a, **k: None)
        monkeypatch.setattr(core.theme_conviction, "broadcast", lambda *a, **k: [])
        return core.assemble_from_pit(pit, _thesis(), _ASOF, DEFAULT_CONFIG)

    assert any(split_hold.LAGGARD_TRIGGER in m for m in card(_LAST_LIVE).missing)
    assert not any(split_hold.LAGGARD_TRIGGER in m for m in card(_FIRST_DEAD).missing)


def _only_leader(day):
    def detector(pit, sid, asof, cfg):
        return _leader_on(day) if sid == _LEADER else None

    detector.price_trigger = None
    return detector


def test_an_expired_laggard_never_changed_a_card():
    """The event the detector used to emit past the window, and none: the same card."""
    member = [_leader_on(_FIRST_DEAD), insider_event(security_id=_B)]
    pit = _FakePit({_LEADER: _LEADER_UP, _B: _B_LAG, _C: _C_UP})
    (live,) = laggard.detect(pit, _thesis(), [_leader_on(_LAST_LIVE)], _ASOF, DEFAULT_CONFIG)
    expired = live.model_copy(update={"asof": _FIRST_DEAD})
    without = assemble_call(_thesis(), member, _ASOF, DEFAULT_CONFIG)
    assert assemble_call(_thesis(), [*member, expired], _ASOF, DEFAULT_CONFIG) == without
    assert without.state is not State.ARMED
    # the same laggard while live does arm, so the comparison can tell the two apart
    armed = assemble_call(_thesis(), [*member, live], _ASOF, DEFAULT_CONFIG)
    assert armed.state is State.ARMED


def test_a_laggard_whose_own_breakout_lapsed_is_never_said_to_have_none():
    """A member that broke out itself, long enough ago that the window is over, is a laggard like any
    other. The card may say only that it has no LIVE breakout."""
    closes = _ramp([(165, 60.0, 140.0), (5, 145.0, 170.0), (40, 169.0, 160.0)])
    days = _days_to(_ASOF, len(closes))
    bars = [{"d": d, "close": c, "volume": 1000.0} for d, c in zip(days, closes)]
    broke_out = 169  # the last bar of the jump
    then = volume_breakout.score(bars[: broke_out + 1], _B, days[broke_out], DEFAULT_CONFIG)
    assert then is not None and then.fired
    for detector in (volume_breakout, breakout_52w):
        assert detector.score(bars, _B, _ASOF, DEFAULT_CONFIG) is None  # nothing live tonight

    pit = _FakePit({_LEADER: _LEADER_UP, _B: closes, _C: _C_UP})
    member = [_leader_breakout(), insider_event(security_id=_B)]
    lagging = laggard.detect(pit, _thesis(), member, _ASOF, DEFAULT_CONFIG)
    assert [e.security_id for e in lagging] == [_B]

    card = assemble_call(_thesis(), member + lagging, _ASOF, DEFAULT_CONFIG)
    assert card.armed_security_id == _B
    for text in (card.key_confirmation.detail, card.counter_case, card.expression):
        assert "no live breakout of its own" in text
        assert "no breakout" not in text and "of its own yet" not in text
