"""The laggard check on stored prices when one member lacks the night's bar: the live call, the replay mirror
and the nightly's Admin report agree on who was compared."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.config import DEFAULT_CONFIG
from domain.enums import Kind
from domain.thesis import BasketMember, Thesis
from domain.trading_days import is_scheduled_day
from pipeline import laggard_sessions
from pipeline.call_for_thesis import call_for_thesis, load_call_inputs
from pipeline.core import assemble_from_pit
from pipeline.ingest_skips import diff_skips, thesis_skips
from pipeline.laggard_sessions import laggard_left_out
from repositories import thesis_repo

_NIGHT = date(2026, 6, 2)
_PRIOR = date(2026, 6, 1)
_KNOWN = datetime(2100, 1, 1, tzinfo=timezone.utc)
_N = 261


def _line(n: int, a: float, b: float) -> list[float]:
    return [a + (b - a) * i / (n - 1) for i in range(n)]


_CLOSES = {
    "LEAD": [50.0] * 260 + [65.0],  # +30%, on 3x volume: the breakout
    "COMV": _line(231, 80.0, 100.0) + _line(30, 100.0, 120.0),
    "LAGG": _line(231, 60.0, 160.0) + _line(30, 160.0, 152.0),
    "LATE": _line(231, 60.0, 160.0) + _line(30, 160.0, 144.0),
}


def _sessions(end: date) -> list[date]:
    out, d = [], end
    while len(out) < _N:
        if is_scheduled_day(d):
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def _seed(db, *, late_ends: date) -> tuple[Thesis, dict[str, uuid.UUID]]:
    ids = {t: uuid.uuid4() for t in _CLOSES}
    for ticker, sid in ids.items():
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO security_master (id, tenant_id, ticker, valid_from) "
                "VALUES (%s, %s, %s, '2020-01-01')",
                (sid, DEFAULT_TENANT_ID, ticker),
            )
        days = _sessions(late_ends if ticker == "LATE" else _NIGHT)
        for i, (d, c) in enumerate(zip(days, _CLOSES[ticker])):
            append_fact(
                db,
                "fact_price_eod",
                {
                    "tenant_id": DEFAULT_TENANT_ID,
                    "security_id": sid,
                    "d": d,
                    "open": c,
                    "high": c,
                    "low": c,
                    "close": c,
                    "volume": 3000 if (ticker, i) == ("LEAD", _N - 1) else 1000,
                    "valid_from": d,
                },
            )
    thesis = Thesis(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        name="Rotation basket",
        narrative="n",
        basket=[BasketMember(ticker=t, role="m", security_id=s) for t, s in ids.items()],
    )
    thesis_repo.upsert(db, thesis)
    db.commit()
    return thesis, ids


def _laggards(card) -> list[tuple]:
    return [(t.security_id, t.label) for t in card.triggers_fired if t.kind is Kind.LAGGARD]


def _report(db, thesis, card):
    return laggard_left_out(db, thesis, card, asof=_NIGHT, known_at=_KNOWN, cfg=DEFAULT_CONFIG)


def _card(db, thesis):
    return call_for_thesis(db, thesis.id, _NIGHT, known_at=_KNOWN, record=False)


def test_live_and_mirror_name_the_same_laggard_and_the_nightly_lists_who_was_left_out(db, tmp_path):
    pytest.importorskip("duckdb")
    from replay.export import export_snapshot
    from replay.pit import ReplayPointInTimeData, connect_mirror

    thesis, ids = _seed(db, late_ends=_PRIOR)
    card = _card(db, thesis)
    assert [sid for sid, _ in _laggards(card)] == [ids["LAGG"]]

    loaded, _ = load_call_inputs(db, thesis.id, _NIGHT, known_at=_KNOWN)
    export_snapshot(db, tmp_path, workspace=DEFAULT_TENANT_ID)
    con = connect_mirror(tmp_path)
    try:
        rep = ReplayPointInTimeData(con, asof=_NIGHT, known_at=_KNOWN, workspace=DEFAULT_TENANT_ID)
        assert assemble_from_pit(rep, loaded, _NIGHT).model_dump() == card.model_dump()
    finally:
        con.close()

    (skip,) = _report(db, thesis, card)
    assert (skip.kind, skip.security_id) == ("laggard_other_session", ids["LATE"])
    assert skip.accession == "LATE: last price 2026-06-01, most of its card at 2026-06-02"

    from types import SimpleNamespace

    diff = diff_skips(
        thesis_skips(SimpleNamespace(ingested=[], laggard_skips=(skip,))), None, evaluated=True
    )
    assert diff.payload()["ingest_skips"]["laggard_other_session"]["total"] == 1


def test_nothing_is_reported_when_all_are_compared_or_no_check_ran(db):
    thesis, ids = _seed(db, late_ends=_NIGHT)
    card = _card(db, thesis)
    assert [sid for sid, _ in _laggards(card)] == [ids["LATE"]]
    assert _report(db, thesis, card) == ()
    quiet = card.model_copy(update={"triggers_fired": []})
    assert _report(db, thesis, quiet) == ()


def test_a_fault_in_the_report_never_raises(db, monkeypatch, capsys):
    thesis, _ = _seed(db, late_ends=_PRIOR)
    card = _card(db, thesis)

    def boom(*a, **k):
        raise RuntimeError("no view")

    monkeypatch.setattr(laggard_sessions, "load_call_inputs", boom)
    assert _report(db, thesis, card) == ()
    assert "laggard check report failed" in capsys.readouterr().out
