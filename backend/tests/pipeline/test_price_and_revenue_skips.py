"""What the price and fundamentals ingest leaves out reaches the steward: the pass's skip rows, the next
pass's baseline, Admin's Nightly issues line, and the hand-run tools' own output."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from db.session import DEFAULT_TENANT_ID
from domain.security import Security
from ingest.edgar.client import EdgarClient
from ingest.prices.eod_loader import ingest_prices
from ingest.prices.gap_fill import FillPlan
from ingest.prices.ingest_security import BarsResult, ingest_bars_for_security
from ingest.prices.split_normalize import UNREAD_NO_NEIGHBOR, UNREAD_UNPROVEN, ScaleUnread
from pipeline import daily, fill_price_gaps, resolve_price_symbols, skip_list
from pipeline import ingest_thesis as IT
from pipeline.backfill_splits import Member
from pipeline.cron_run_log import previous_ingest_skips, write_cron_run_log
from pipeline.ingest_fundamentals import NameResult, ingest_fundamentals_for_securities
from pipeline.ingest_skips import diff_skips, thesis_skips
from skips.kinds import (
    PRICE_FILL_UNREAD,
    PRICE_PROTECTED_SCALE,
    PRICE_SCALE_UNREAD,
    REVENUE_Q4_REJECTED,
    SHARE_ROW_UNREAD,
)
from tests import split_s2_fixtures as fx

NIGHT = datetime(2026, 10, 21, 2, 30, tzinfo=timezone.utc)


def _sec(sid=None, ticker="AAA", cik="0000000009") -> Security:
    return Security(id=sid or uuid.uuid4(), tenant_id=DEFAULT_TENANT_ID, ticker=ticker, cik=cik)


def _bars_result(first: date = date(2026, 1, 5)) -> BarsResult:
    split = fx.splits("BTOC")[0]
    return BarsResult(
        3,
        0,
        scale_unread=(
            ScaleUnread(UNREAD_NO_NEIGHBOR, split, first, date(2026, 1, 9), 5),
            ScaleUnread(UNREAD_UNPROVEN, split, first, date(2026, 1, 9), 5),
        ),
        fill_unreadable=(date(2026, 11, 23),),
    )


def test_the_price_leg_s_rows_are_named_by_company_and_split_never_by_sliding_dates():
    sec = _sec()
    rows = IT.price_skips(_bars_result(), sec)
    assert [r.kind for r in rows] == [PRICE_SCALE_UNREAD, PRICE_SCALE_UNREAD, PRICE_FILL_UNREAD]
    assert rows[0].reason.startswith("5 session(s), 2026-01-05 to 2026-01-09: ")
    assert rows[2].accession == "missing closes of AAA" and "2026-11-23" in rows[2].reason
    later = IT.price_skips(_bars_result(first=date(2026, 1, 6)), sec)
    assert [r.key for r in later] == [r.key for r in rows]
    assert IT.price_skips(BarsResult(1, 0), sec) == ()


def test_a_kept_massive_bar_s_rows_are_a_fixed_phrase_and_a_count():
    sec = _sec()
    kept = BarsResult(
        1, 0, protected_unlisted=2, protected_unclear=3, protected_revised=5, answers_unscaled=4
    )
    rows = IT.price_skips(kept, sec)
    assert {r.kind for r in rows} == {PRICE_PROTECTED_SCALE}
    assert [r.reason for r in rows] == [
        "2 session(s): the history moved by a factor no listed split has, so nothing was rescaled",
        "3 session(s): they lack a listed split and no observed move says to follow it",
        "5 session(s): they carry a split factor the list no longer has",
        "4 session(s): not recorded, the scale Yahoo answered on is not settled",
    ]


def test_the_rows_reach_the_artifact_admin_and_the_next_pass_s_baseline(tmp_path):
    sec = _sec()
    price = IT.price_skips(_bars_result(), sec)
    q4 = IT.Skip(REVENUE_Q4_REJECTED, "0000000009-26-000001", sec.id, "AAA", "why", form="10-K")
    result = daily.ThesisRunResult(
        thesis_id=uuid.uuid4(),
        name="T",
        recorded=True,
        ingested=[IT.NameResult("AAA", sec.id, 0, 0, ingest_skips=price)],
        fundamentals=(NameResult("AAA", sec.id, ingest_skips=(q4,)),),
    )
    tonight = thesis_skips(result)
    assert tonight == [*price, q4]
    path = write_cron_run_log(
        [result],
        asof=date(2026, 10, 20),
        allow_live=True,
        started_at=NIGHT,
        finished_at=NIGHT + timedelta(hours=1),
        base_dir=tmp_path,
        skips=diff_skips(tonight, None, evaluated=True),
    )
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert {k.spec.key: k.new for k in skip_list.new_loss_lines([doc])} == {
        PRICE_FILL_UNREAD: 1,
        PRICE_SCALE_UNREAD: 2,
        REVENUE_Q4_REJECTED: 1,
    }
    (shown,) = skip_list.to_rows(
        skip_list.kind_rows(doc, REVENUE_Q4_REJECTED), {str(sec.id): sec.cik}
    )
    assert (shown.accession, shown.form, shown.reason) == ("0000000009-26-000001", "10-K", "why")
    known = previous_ingest_skips(base_dir=tmp_path)
    assert diff_skips(tonight, known, evaluated=True).new == ()


def _table_count(db, table: str, sid) -> int:
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table} WHERE security_id = %s", (sid,))
        return cur.fetchone()["n"]


class _Vendor:
    def __init__(self, bars):
        self.bars = bars

    def get_bars(self, ticker, *, allow_live=False, force_refresh=False):
        return [dict(b) for b in self.bars]


def test_prices_new_to_the_store_before_a_split_are_stored_and_reported(db):
    """The store holds BTOC's newest pre-split bars and all after; the vendor serves the older history too. Every
    vendor bar the store lacked is written, the far ones as served, and the leg names them."""
    vendor = fx.yahoo("BTOC")
    split = max((s for s in fx.splits("BTOC")), key=lambda s: s.effective_date)
    before = [b["d"] for b in vendor if b["d"] < split.effective_date]
    start = before[-30]
    sid = fx.seed_security(db, "BTOC")
    fx.seed_splits(db, sid, "BTOC")
    ingest_prices(db, sid, [b for b in vendor if b["d"] >= start], tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    n0 = _table_count(db, "fact_price_eod", sid)

    def night():
        out = ingest_bars_for_security(
            db,
            _sec(sid, "BTOC"),
            tenant_id=DEFAULT_TENANT_ID,
            allow_live=True,
            force_refresh=True,
            source=_Vendor(vendor),
            now=NIGHT,
        )
        db.commit()
        return out

    res = night()
    if res.split_refused:
        # a guarded split judged these bars whole and wrote none: named there, not twice
        assert res.scale_unread == () and _table_count(db, "fact_price_eod", sid) == n0
        return
    assert _table_count(db, "fact_price_eod", sid) == n0 + res.reversioned
    assert {u.why for u in res.scale_unread} == {UNREAD_NO_NEIGHBOR}
    assert res.scale_unread[0].first == vendor[0]["d"]
    again = night()
    assert (again.total, again.scale_unread) == (0, ())


def test_the_fundamentals_step_reports_what_the_parse_left_out(db, security_id, tmp_path):
    def row(start, end, val, filed, accn, **kw):
        return {"start": start, "end": end, "val": val, "filed": filed, "accn": accn, **kw}

    facts = {
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            row("2023-01-01", "2023-03-31", 100, "2023-05-10", "q1"),
                            row("2023-01-01", "2023-09-30", 600, "2023-11-08", "q3"),
                            row("2023-01-01", "2023-12-31", 500, "2024-02-20", "fy", form="10-K"),
                        ]
                    }
                },
                "CommonStockSharesOutstanding": {
                    "units": {"shares": [{"end": "2023-03-31", "val": 10, "filed": "2023-05-10"}]}
                },
            }
        }
    }
    path = tmp_path / "companyfacts" / "CIK0001234567.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(facts), encoding="utf-8")
    [res] = ingest_fundamentals_for_securities(
        db,
        [_sec(security_id, "DEVCO", "0001234567")],
        client=EdgarClient(cache_dir=tmp_path, allow_live=False),
        tenant_id=DEFAULT_TENANT_ID,
    )
    assert (res.error, res.appended, res.screened) == (None, 1, ())
    assert _table_count(db, "fact_fundamentals", security_id) == 1
    assert [(s.kind, s.accession, s.security_id) for s in res.ingest_skips] == [
        (REVENUE_Q4_REJECTED, "fy", security_id),
        (SHARE_ROW_UNREAD, "CommonStockSharesOutstanding of DEVCO, 2023-03-31", security_id),
    ]


@pytest.mark.parametrize("apply", [False, True])
def test_the_gap_fill_tool_names_the_sessions_it_could_not_read(apply):
    days = (date(2026, 11, 23),)
    member = Member(DEFAULT_TENANT_ID, uuid.uuid4(), "AAA", None, None)
    row = fill_price_gaps.NamePlan(
        member,
        plan=None if apply else FillPlan(unreadable=days),
        written=BarsResult(0, 0, fill_unreadable=days) if apply else None,
    )
    out = "\n".join(fill_price_gaps.report([row], apply=apply))
    assert "its answer had rows that could not be read; no close for 2026-11-23" in out


def test_the_symbol_tool_prints_each_history_it_could_not_read(monkeypatch, capsys):
    receipt = resolve_price_symbols.ThesisReceipt(
        uuid.uuid4(), DEFAULT_TENANT_ID, "T", unread=[("AAA", "AAAF", "HTTP 500")]
    )

    class _Conn:
        def close(self):
            pass

    monkeypatch.setattr(resolve_price_symbols, "connect", _Conn)
    monkeypatch.setattr(resolve_price_symbols, "run_resolve", lambda conn, **kw: [receipt])
    resolve_price_symbols.main(["--dry-run"])
    out = capsys.readouterr().out
    assert "HISTORY NOT READ AAA: AAAF was compared as 0 bars — HTTP 500" in out
    assert "1 price history(ies) not read" in out
