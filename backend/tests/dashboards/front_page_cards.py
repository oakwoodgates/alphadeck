"""Hand-built cards for the Front Page tests: invented tickers and card names, one trigger per detector shape."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from uuid import UUID

from dashboards.front_page import FrontPageInputs
from dashboards.front_page.prices import Tape
from dashboards.nights import LogRow
from dashboards.series import Series
from dashboards.what_changed import RecordedCall
from domain.call import CallCard, KeyState, MemberCall, RiskWithheldMember, TriggerRef
from domain.enums import Kind, State, Verdict
from domain.signal import Provenance

T = date(2026, 10, 28)  # a Wednesday
PREV = date(2026, 10, 27)
ORIGIN = date(2026, 10, 29)


def weekdays(last: date, n: int) -> tuple[date, ...]:
    out: list[date] = []
    d = last
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return tuple(reversed(out))


SESSIONS = weekdays(T, 80)


def sid(n: int) -> UUID:
    return uuid.UUID(int=n + 1)


def tid(n: int) -> UUID:
    return uuid.UUID(int=1_000_000 + n)


def price(**detail) -> Provenance:
    return Provenance(source="price", ref="bars", detail=detail)


def ref(kind: Kind, s: UUID, label: str, on: date | None, *sources: Provenance) -> TriggerRef:
    return TriggerRef(kind=kind, security_id=s, label=label, event_date=on, sources=list(sources))


def breakout(s: UUID, on: date = T, close: float = 10.0, high: float = 9.5, **kw) -> TriggerRef:
    detail = {"close": close, "base_high": high, "ret": 0.06, "vol_ratio": 2.0, **kw}
    return ref(Kind.TECHNICAL_BREAKOUT, s, f"8-day breakout, closed {close}", on, price(**detail))


def breakdown(
    s: UUID, on: date = T, close: float = 9.0, high: float = 9.5, broke_out: str = "2026-10-20"
) -> TriggerRef:
    return ref(
        Kind.BREAKDOWN,
        s,
        f"closed {close} below its breakout level {high}",
        on,
        price(close=close, base_high=high, breakout_date=broke_out),
    )


def stake(s: UUID, on: date = T) -> TriggerRef:
    detail = {"form": "SCHEDULE 13D", "filed": on.isoformat(), "filer_name": "Example Fund"}
    return ref(
        Kind.ACTIVIST_STAKE,
        s,
        "13D filed by Example Fund (6.1% of the class)",
        on,
        Provenance(
            source="schedule13", ref="0000000000-26-000001", detail={**detail, "pct_owned": 6.1}
        ),
    )


def card(
    t: UUID, state: State = State.WARMING, *, asof: date = T, armed=(), watch=(), fired=(), **kw
) -> CallCard:
    """``armed``: security ids, each with its own fired triggers as the member's."""
    return CallCard(
        thesis_id=t,
        asof=asof,
        state=state,
        verdict=Verdict.NOT_YET,
        expression="",
        key_conviction=kw.pop("conviction", KeyState(turned=False, label="Conviction")),
        key_confirmation=kw.pop("confirmation", KeyState(turned=False, label="Confirmation")),
        armed_members=[
            MemberCall(security_id=s, triggers=[f for f in fired if f.security_id == s])
            for s in armed
        ],
        watch_members=[MemberCall(security_id=s) for s in watch],
        triggers_fired=list(fired),
        risk_signals=list(kw.pop("risks", ())),
        **kw,
    )


def withheld(s: UUID, risk: TriggerRef, effect: str = "de_armed") -> RiskWithheldMember:
    reason = {
        "effect": effect,
        "label": risk.label,
        "kind": risk.kind,
        "event_date": risk.event_date,
    }
    return RiskWithheldMember(security_id=s, reasons=[reason])


def rec(c: CallCard | None, asof: date | None = None) -> RecordedCall:
    return RecordedCall(asof or (c.asof if c else T), 1, False, c)


def run_rows(t: UUID, nights: dict[date, set[UUID]]) -> list[LogRow]:
    return [
        LogRow(d, 1, False, State.ARMED if ids else State.WARMING, frozenset(ids))
        for d, ids in nights.items()
    ]


def tape(closes: list[float], last: date = T, **kw) -> Tape:
    days = [d for d in SESSIONS if d <= last][-len(closes) :]
    return Tape(Series(tuple(days), tuple(closes)), **kw)


def inputs(now: dict, base: dict, **kw) -> FrontPageInputs:
    """``now`` / ``base``: card id to card (``None`` = a stored card that would not load)."""
    names = kw.pop("names", None) or {t: f"Card {t.int - 1_000_000:02d}" for t in {**base, **now}}
    used = {
        m.security_id
        for c in (*now.values(), *base.values())
        if c is not None
        for m in (*c.armed_members, *c.watch_members, *c.triggers_fired, *c.risk_signals)
    }
    return FrontPageInputs(
        names=names,
        now={t: rec(c, T) for t, c in now.items()},
        baseline={t: rec(c, PREV) for t, c in base.items()},
        latest=kw.pop("latest", T),
        baseline_on=kw.pop("baseline_on", PREV),
        asof=kw.pop("asof", T),
        origin=kw.pop("origin", ORIGIN),
        tickers=kw.pop("tickers", {s: f"T{s.int - 1:03d}" for s in used}),
        sessions=kw.pop("sessions", SESSIONS),
        **kw,
    )
