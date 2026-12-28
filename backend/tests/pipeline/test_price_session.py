"""The run record's ``price_session`` block: each company's price leg counted once, timed and added up. Pure."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from ingest.prices.session_plan import tally
from pipeline import price_session as ps
from pipeline import tape_crosscheck as tc
from pipeline.daily import ThesisRunResult
from pipeline.ingest_thesis import NameResult
from pipeline.walk_memo import reused_copy

DAY = date(2026, 12, 17)


def _name(**kw):
    return NameResult("ZQA", uuid.uuid4(), 0, 0, None, 0, **kw)


def test_the_legs_are_added_up_and_a_reused_walk_adds_nothing():
    a = _name(price_seconds=1.5, price_version_rows=10)
    b = _name(price_seconds=0.25, leg_errors=(("price", "HTTP 500"),))
    c = _name()  # no price leg ran
    results = [
        ThesisRunResult(thesis_id=uuid.uuid4(), name="T", ingested=[a, b, c]),
        ThesisRunResult(thesis_id=uuid.uuid4(), name="U", ingested=[reused_copy(a)]),
    ]
    at = datetime(2026, 12, 18, 3, tzinfo=timezone.utc)
    cross = tc.TapeCrossCheck(beside=tc.BesideRead(at, 0.02, 7, full=False))
    run = ps.price_session_run(results, cross, session=DAY, source="massive", protecting=True)
    assert run.payload() == {
        "price_session": {
            "source": "massive",
            "protecting": True,
            "session": "2026-12-17",
            "companies": 2,
            "failed": 1,
            "seconds": 1.75,
            "version_rows": 10,
            "beside": {"at": at.isoformat(), "tolerance": 0.02, "rows": 7, "full": False},
            **tally(()),
        }
    }
    assert "beside" not in cross.payload()["tape_crosscheck"]
    assert ps.price_session_line(run) == (
        "price legs · source massive: 2 companies in 1.8s (1 failed), 10 stored version(s) read, "
        "7 kept Yahoo answer(s) compared"
    )


def test_yahoo_prints_no_line_and_a_pass_without_the_block_is_not_run():
    run = ps.price_session_run(
        [], tc.TapeCrossCheck(), session=DAY, source="yahoo", protecting=False
    )
    assert ps.price_session_line(run) is None and ps.price_session_line(ps.PriceSession()) is None
    assert ps.PriceSession().payload()["price_session"]["source"] is None
