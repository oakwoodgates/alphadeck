"""The data flags' reader (split plan S3, ``pipeline/data_flags.py``) on REAL views of prod's data — the
``tests/fixtures/splits/s3`` extracts (see its README): each security's tape, split rows, share count and bar
versions exactly as ``PointInTimeData`` read them on a read-only copy of prod (2026-10-22 16:14 UTC).
"""

from __future__ import annotations

import gzip
import json
from datetime import date, datetime
from decimal import Decimal
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from domain import data_flags as m
from domain.splits import price_factor
from pipeline import data_flags as df
from pipeline.split_basis import BarVersion, TapeBar, flap_findings
from skips.kinds import (
    FLAG_FEED_STOP_UNREAD,
    FLAG_FUNDAMENTALS_UNREAD,
    FLAG_RUN_RECORD_UNREAD,
    FLAG_SPLIT_FIX_UNREAD,
)
from skips.tally import SkipTally, UnreadInput

FX = Path(__file__).resolve().parents[1] / "fixtures" / "splits" / "s3"
STALE_DAYS = 5  # ``Settings.tape_stale_days``


@cache
def _views() -> list[dict]:
    with gzip.open(FX / "views.json.gz", "rt", encoding="utf-8") as fh:
        return json.load(fh)["views"]


def _dec(v):
    return None if v is None else Decimal(v)


def _date(v):
    return None if v is None else date.fromisoformat(v[:10])


def view(ticker: str, asof: str) -> dict:
    v = next(x for x in _views() if x["ticker"] == ticker and x["asof"] == asof)
    bars = [
        {"d": date.fromisoformat(d), "close": _dec(c), "volume": _dec(vol)}
        for d, c, vol in v["bars"]
    ]
    splits = []
    for r in v["splits"]:
        row = dict(r)
        for k in ("key_date", "effective_date", "sec_filed", "polygon_execution_date"):
            row[k] = _date(row.get(k))
        for k in ("ratio_from", "ratio_to"):
            row[k] = _dec(row[k])
        splits.append(row)
    shares = None
    if v["shares"]:
        shares = {**v["shares"], "valid_from": _date(v["shares"]["valid_from"])}
    versions = {
        date.fromisoformat(d): [
            BarVersion(datetime.fromisoformat(at), None if c is None else float(c)) for at, c in vs
        ]
        for d, vs in v["versions"].items()
    }
    return {
        "sid": UUID(v["security_id"]),
        "ticker": v["ticker"],
        "asof": date.fromisoformat(v["asof"]),
        "bars": bars,
        "splits": splits,
        "shares": shares,
        "versions": versions or None,
    }


def flags_of(ticker: str, asof: str, **kw) -> m.MemberFlags:
    v = view(ticker, asof)
    return df.member_flags(
        v["sid"],
        v["ticker"],
        bars=v["bars"],
        split_rows=v["splits"],
        asof=v["asof"],
        stale_days=STALE_DAYS,
        versions=v["versions"],
        shares=v["shares"],
        **kw,
    )


def kinds(mf: m.MemberFlags) -> list[str]:
    return [f.kind for f in mf.flags]


@cache
def _provenance() -> dict:
    return json.loads((FX / "provenance.json").read_text(encoding="utf-8"))


# --- the S2 follow-up: a repaired name's old flip history draws nothing ------------------------------------


def test_btoc_repaired_its_old_flaps_are_settled_and_it_carries_no_flag():
    v = view("BTOC", "2026-10-22")
    # the stored version history still FLAPS (T4 reads it: 291 bars on 10-21's artifact) ...
    flaps = flap_findings(v["versions"], flap_since=date(2026, 7, 24))
    assert flaps and len(flaps[0].dates) > 200
    # ... but every flapping bar's newest version sits on the split list's scale (the repair re-scaled it)
    tape = [TapeBar(b["d"], float(b["close"]), float(b["volume"] or 0)) for b in v["bars"]]
    from domain.splits import listed_from_row

    settled = df.settled_flaps(
        flaps[0].dates, tape, [listed_from_row(r) for r in v["splits"]], asof=v["asof"]
    )
    assert settled == set(flaps[0].dates)
    mf = flags_of("BTOC", "2026-10-22")
    assert mf.flags == () and not mf.marked


def test_a_flapping_bar_with_no_split_on_the_list_after_it_is_not_settled():
    v = view("BTOC", "2026-10-22")
    flaps = flap_findings(v["versions"], flap_since=date(2026, 7, 24))
    tape = [TapeBar(b["d"], float(b["close"]), float(b["volume"] or 0)) for b in v["bars"]]
    # the list read without BTOC's 2026-10-15 split: nothing normalizes the vendor's flips any more
    assert df.settled_flaps(flaps[0].dates, tape, [], asof=v["asof"]) == set()


def test_a_flap_T4_SETTLES_draws_no_flag_even_where_the_S2_bar_rule_would_not_settle_it():
    """The same settled rule as Admin's quiet line: with the split list read away, the S2 per-bar rule
    leaves BTOC's flapping bars (a mixed-scale flag) — unless T4's name-level settle check found no night's
    view reads them on two bases (``flaps_settled``, which ``read_flags`` computes)."""
    v = view("BTOC", "2026-10-22")
    common = {
        "bars": v["bars"],
        "split_rows": [],
        "asof": v["asof"],
        "stale_days": STALE_DAYS,
        "versions": v["versions"],
        "shares": v["shares"],
    }
    loud = df.member_flags(v["sid"], v["ticker"], **common)
    assert m.MIXED_SCALE in kinds(loud)
    quiet = df.member_flags(v["sid"], v["ticker"], **common, flaps_settled=True)
    assert m.MIXED_SCALE not in kinds(quiet)


def test_btoc_split_row_names_its_sources_and_the_repair_that_corrected_its_history(tmp_path):
    (tmp_path / "20261022T094736Z-split-basis.json").write_text(
        json.dumps(_provenance()["repair"]), encoding="utf-8"
    )
    corr = df.repair_corrections(tmp_path)
    mf = flags_of("BTOC", "2026-10-22", corrections=corr)
    (s,) = mf.splits
    assert (s.label, s.status, s.effective_date) == (
        "1-for-16 reverse split",
        "confirmed",
        date(2026, 10, 15),
    )
    assert s.confirmed_by == "the SEC filing and Massive.com agree" and s.took_effect
    assert s.sec_form == "8-K" and s.sec_filed == date(2026, 10, 9) and s.factor == 16.0
    # 10-15 is the first bar at the new price; the newest bar (10-21) is four bars after it
    assert s.bars_ago == 4
    assert s.corrected_on == date(2026, 10, 22)
    assert "had not adjusted" in (s.corrected_note or "")
    # a view of a day before the repair ran never shows it (no lookahead)
    v = view("BTOC", "2026-10-22")
    past = df.split_labels(v["sid"], v["splits"], asof=date(2026, 10, 21), corrections=corr)
    assert past[0].corrected_on is None


def test_a_bar_is_credited_to_the_split_it_lacked_and_a_revoked_repair_corrects_nothing(tmp_path):
    (tmp_path / "20261022T094736Z-split-basis.json").write_text(
        json.dumps(_provenance()["repair"]), encoding="utf-8"
    )
    corr = df.repair_corrections(tmp_path)
    artl = "40d75d6c-21c1-452f-97a0-1e83bfe0a62b"
    # ARTL's one re-scaled bar (2024-09-04, x9) lacked only its 2026-08-31 1-for-9 split
    assert (artl, date(2026, 8, 31)) in corr
    assert (artl, date(2026, 3, 10)) not in corr and (artl, date(2025, 6, 13)) not in corr
    (tmp_path / "20261023T000000Z-split-basis-revoke.json").write_text(
        json.dumps(
            {"kind": df.REPAIR_REVOKE_KIND, "revokes": _provenance()["repair"]["recorded_at"]}
        ),
        encoding="utf-8",
    )
    assert df.repair_corrections(tmp_path) == {}


def test_the_repair_kinds_mirror_the_repair_tool():
    from pipeline import repair_split_basis

    assert df.REPAIR_KIND == repair_split_basis.KIND
    assert df.REPAIR_REVOKE_KIND == repair_split_basis.KIND_REVOKE
    assert df.DEFAULT_REPAIRS_DIR == repair_split_basis._DEFAULT_LOG_DIR


# --- mixed-scale history: the refused stale tails ----------------------------------------------------------


@pytest.mark.parametrize(
    ("ticker", "cliff"), [("JAGX", date(2024, 9, 17)), ("KITT", date(2024, 9, 25))]
)
def test_the_refused_stale_tail_is_a_mixed_scale_flag_that_reaches_no_cell(ticker, cliff):
    mf = flags_of(ticker, "2026-10-22")
    assert kinds(mf) == [m.MIXED_SCALE]
    (f,) = mf.flags
    assert f.level == m.IN_DOUBT and f.since == cliff and f.dates == (cliff,)
    # no column on the row reads a bar from 2024-09: the flag is real, the row's numbers are not touched
    assert f.columns == () and not mf.marked
    assert "history only" in f.reason


# --- split needs review --------------------------------------------------------------------------------


def test_mvnc_split_needs_review_reaches_the_cells_across_it_and_the_market_cap():
    mf = flags_of("MVNC", "2026-10-22")
    assert kinds(mf) == [m.SPLIT_REVIEW, m.MKTCAP_SHARES]
    review, cap = mf.flags
    assert review.since == date(2026, 10, 13) and "1-for-100 reverse split" in review.reason
    # the 2026-10-13 step sits inside every window but the 1d return's (the newest bar is 10-21)
    assert "ret_1d" not in review.columns
    assert {"ret_7d", "ret_1y", "sma", "path", "rvol8", "ins_30d"} <= set(review.columns)
    assert review.evidence and review.evidence[0].label.startswith("Massive.com")
    assert cap.level == m.IN_DOUBT and cap.columns == ("mktcap",)
    assert "share count is from 2026-05-07" in cap.reason
    assert mf.marked


def test_wshp_split_predates_its_tape_so_the_flag_reaches_no_cell():
    mf = flags_of("WSHP", "2026-10-22")
    assert kinds(mf) == [m.SPLIT_REVIEW]
    (f,) = mf.flags
    assert f.since == date(2025, 10, 22) and f.columns == () and not mf.marked
    assert "SEC 6-K" in f.reason


def test_a_fundamentals_lag_rides_beside_the_row_flags_and_never_marks_a_cell():
    """Data hygiene (2026-10-24): MVNC with a fundamentals reading beside its two real flags — the lag is
    the last flag (it reaches no cell), the row mark still speaks only for the reaching ones."""
    from pipeline.fundamentals_lag import FundamentalsLag

    lag = FundamentalsLag(
        cik="0000000001",
        form="10-Q",
        accession="0000000001-26-000001",
        filed=date(2026, 8, 10),
        period=date(2026, 6, 30),
        last_period=date(2026, 3, 31),
    )
    mf = flags_of("MVNC", "2026-10-22", fundamentals_lag=lag)
    assert kinds(mf) == [m.SPLIT_REVIEW, m.MKTCAP_SHARES, m.FUNDAMENTALS_LAG]
    lagging = mf.flags[-1]
    assert (
        lagging.columns == () and lagging.level == m.IN_DOUBT and lagging.since == date(2026, 8, 10)
    )
    assert lagging.label == "fundamentals not current"
    assert "Clears on its own" in lagging.clears
    assert mf.marked  # by the split's cells, as before


def test_zcsh_forward_split_needs_review_on_todays_view():
    mf = flags_of("ZCSH", "2026-10-22")
    assert kinds(mf)[0] == m.SPLIT_REVIEW
    assert "3-for-1 forward split" in mf.flags[0].reason
    assert mf.splits[0].status == "needs_review" and not mf.splits[0].took_effect


# --- a stopped feed --------------------------------------------------------------------------------------


def _skyt_reading() -> df.StopReading:
    doc = {
        "asof": _provenance()["skyt_stale"]["asof"],
        "theses": [{"name": "t", "tape_stale": [_provenance()["skyt_stale"]["row"]]}],
    }
    return df.stop_readings(doc)[UUID(_provenance()["skyt_stale"]["row"]["security_id"])]


def test_skyt_stopped_trading_is_known_wrong_on_every_price_cell():
    mf = flags_of("SKYT", "2026-10-22", reading=_skyt_reading())
    (f,) = mf.flags
    assert f.kind == m.FEED_STOPPED and f.level == m.KNOWN_WRONG
    assert f.since == date(2026, 8, 7)
    assert f.reason.startswith("Stopped trading 2026-08-07: a delisting form was filed 2026-08-10")
    assert f.columns == m.PRICE_CELLS + m.VOLUME_CELLS + ("mktcap",)


def test_hllk_renamed_feed_on_the_night_the_nightly_read_it():
    """HLLK's real stale row from the 2026-10-19 pass (renamed: EDGAR listed SDCO). The operator adopted SDCO
    after that pass and the re-pull hole-filled the tape, so today's view carries no stopped-feed flag; the
    flag the 10-19 view showed is this one."""
    row = _provenance()["hllk_stale"]
    doc = {"asof": row["asof"], "theses": [{"name": row["thesis"], "tape_stale": [row["row"]]}]}
    reading = df.stop_readings(doc)[UUID(row["row"]["security_id"])]
    f = df.stopped_flag(
        date(2026, 9, 24),
        asof=date(2026, 10, 19),
        stale_days=STALE_DAYS,
        reading=reading,
        ticker="HLLK",
    )
    assert f is not None and f.level == m.KNOWN_WRONG and f.since == date(2026, 9, 24)
    assert f.reason == (
        "Price feed stopped 2026-09-24: renamed (EDGAR now lists SDCO); the vendor's series under HLLK ended."
    )
    assert "Price feed repairs" in f.clears


def test_without_the_nightly_reading_a_stopped_feed_says_only_what_the_tape_shows():
    (f,) = flags_of("SKYT", "2026-10-22").flags
    assert f.reason.startswith("Price feed stopped: no price since 2026-08-07 (76 days)")
    # a reading of a DIFFERENT stop is not borrowed
    other = df.StopReading(edge=date(2026, 7, 1), closed_at=date(2026, 7, 2))
    (g,) = flags_of("SKYT", "2026-10-22", reading=other).flags
    assert g.reason == f.reason


# --- the S5 split-night hold, read through its own rule -------------------------------------------------


@pytest.mark.parametrize(
    ("ticker", "asof", "words"),
    [
        ("SMTK", "2026-08-20", "stepped x59 on 08-20"),
        ("ZCSH", "2026-09-29", "stepped down to 1/3.1 on 09-29"),
    ],
)
def test_the_split_night_hold_is_a_flag_with_the_call_affected(ticker, asof, words):
    mf = flags_of(ticker, asof)
    f = mf.flags[0]
    assert f.kind == m.SPLIT_HOLD and f.call_affected and f.level == m.IN_DOUBT
    assert words in f.reason and "held on the call card" in f.reason
    assert f.columns == m.PRICE_CELLS + m.VOLUME_CELLS and f.since == date.fromisoformat(asof)
    assert mf.marked


@pytest.mark.parametrize(("ticker", "asof"), [("SMTK", "2026-08-20"), ("ZCSH", "2026-09-29")])
def test_the_flag_and_the_call_card_read_the_same_hold(ticker, asof):
    """The flag is the call path's own hold, read the same way: ``signals.split_hold.find_holds`` over the same
    view holds the same step with the same reason — the card's held line and the row's flag never disagree.
    """
    from signals.base import window_prices
    from signals.split_hold import find_holds

    v = view(ticker, asof)

    class _View:  # the two accessors find_holds reads, over the extracted view
        def price_history(self, sid, lookback_days=None):
            return window_prices(list(v["bars"]), v["asof"], lookback_days)

        def split_events(self, sid):
            return list(v["splits"])

    thesis = SimpleNamespace(basket=[SimpleNamespace(security_id=v["sid"], ticker=ticker)])
    holds = find_holds(_View(), thesis, v["asof"])
    (f,) = [x for x in flags_of(ticker, asof).flags if x.kind == m.SPLIT_HOLD]
    assert holds[v["sid"]].cut == f.since
    reason = holds[v["sid"]].reason
    assert f.reason.startswith(reason[:1].upper() + reason[1:])


def test_a_released_hold_is_no_flag():
    # ZCSH's 09-29 step on today's view: three sessions are long past, the hold released (no flag of its own)
    assert m.SPLIT_HOLD not in kinds(flags_of("ZCSH", "2026-10-22"))


# --- the run-artifact readers ----------------------------------------------------------------------------


def test_first_night_corrections_read_what_the_price_leg_writes():
    """The contract between ``ingest_thesis.split_reads_of`` (the artifact writer) and this reader."""
    from pipeline.ingest_thesis import split_reads_of

    sid = UUID("11111111-1111-1111-1111-111111111111")
    reads = split_reads_of(
        [
            SimpleNamespace(
                security_id=sid,
                ticker="AXG",
                price_bars_split_normalized={"first_night": 380},
                price_split_first_night=("1-for-200 reverse split 2026-10-26",),
            )
        ]
    )
    doc = {"mode": "live", "asof": "2026-10-26", "split_reads": reads}
    corr = df.first_night_corrections([doc])
    c = corr[(str(sid), date(2026, 10, 26))]
    assert (c.on, c.bars, c.source) == (date(2026, 10, 26), 380, "first_night")
    assert df.first_night_corrections([{**doc, "mode": "no-live"}]) == {}


# --- price_only: the reads a price dashboard never keeps --------------------------------------------------


def _reaches_price(f: m.DataFlag) -> bool:
    """The dashboards' own reach rule (``dashboards.baskets.reaches_price``): a price cell among the columns."""
    return any(cell in m.PRICE_CELLS for cell in f.columns)


def test_the_price_reaching_flags_never_depend_on_shares_the_lag_or_the_insider_holds():
    """``read_flags(price_only=True)`` drops the three reads feeding flags that reach no price cell. Proven on
    every real view: with a share count, a fundamentals lag and an owed insider hold GIVEN or OMITTED, the flags
    that reach a price cell are identical (the market cap, the lag and the held rows reach none)."""
    from pipeline.fundamentals_lag import FundamentalsLag

    lag = FundamentalsLag(
        cik="0000000001",
        form="10-Q",
        accession="0000000001-26-000001",
        filed=date(2026, 5, 15),
        period=date(2026, 3, 31),
        last_period=date(2025, 12, 31),
    )
    views = _views()
    assert views
    for raw in views:
        v = view(raw["ticker"], raw["asof"])
        hold = {"accession": "0000000001-26-000002", "filed": v["asof"]}
        common = dict(
            bars=v["bars"],
            split_rows=v["splits"],
            asof=v["asof"],
            stale_days=STALE_DAYS,
            versions=v["versions"],
        )
        full = df.member_flags(
            v["sid"],
            v["ticker"],
            shares=v["shares"],
            fundamentals_lag=lag,
            owed_holds=(hold,),
            **common,
        )
        bare = df.member_flags(
            v["sid"], v["ticker"], shares=None, fundamentals_lag=None, owed_holds=(), **common
        )
        assert [f for f in full.flags if _reaches_price(f)] == [
            f for f in bare.flags if _reaches_price(f)
        ], (raw["ticker"], raw["asof"])
        # the omitted inputs only ever remove flags that reach no price cell
        assert not any(
            _reaches_price(f)
            for f in full.flags
            if f.kind in (m.FUNDAMENTALS_LAG, m.INSIDER_HOLD_OWED)
        )
        assert full.splits == bare.splits and full.notes == bare.notes


def test_read_flags_price_only_skips_the_fundamentals_the_owed_holds_and_the_share_count(
    monkeypatch,
):
    import signals.base

    v = view("BTOC", "2026-10-22")
    sid = v["sid"]
    seen: dict[str, int] = {"lags": 0, "owed": 0, "shares": 0, "bases": 0}

    class FakePit:
        def __init__(self, *_a, **_kw):
            pass

        def price_history(self, _sid):
            return v["bars"]

        def split_events(self, _sid):
            return v["splits"]

        def shares_outstanding_facts(self, _sid):
            seen["shares"] += 1
            return []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def execute(self, *_a, **_kw):
            pass

        def fetchall(self):
            return []

    class FakeConn:
        def cursor(self):
            return FakeCursor()

    def fundamentals_lags(*_a, **_kw):
        seen["lags"] += 1
        return {}

    def owed_holds(*_a, **_kw):
        seen["owed"] += 1
        return {}, {}

    def predecessor_bases(*_a, **_kw):
        seen["bases"] += 1
        return {}

    monkeypatch.setattr(signals.base, "PointInTimeData", FakePit)
    monkeypatch.setattr(df, "fundamentals_lags", fundamentals_lags)
    monkeypatch.setattr(df, "owed_holds", owed_holds)
    monkeypatch.setattr(df, "predecessor_bases", predecessor_bases)
    monkeypatch.setattr(df, "_settled_flap_names", lambda *_a, **_kw: set())

    def read(**kw):
        return df.read_flags(
            FakeConn(),
            tenant_id=UUID(int=1),
            security_ids=[sid],
            tickers={sid: v["ticker"]},
            asof=v["asof"],
            known_at=None,
            clock="record",
            stale_days=STALE_DAYS,
            **kw,
        )

    full = read()
    # the default read still makes all four
    assert seen == {"lags": 1, "owed": 1, "shares": 1, "bases": 1}

    seen.update(lags=0, owed=0, shares=0, bases=0)
    fast = read(price_only=True)
    assert seen == {"lags": 0, "owed": 0, "shares": 0, "bases": 0}
    assert [f for f in fast[sid].flags if _reaches_price(f)] == [
        f for f in full[sid].flags if _reaches_price(f)
    ]


# --- the share-basis withhold says what clears it (a count past the close waits for the tape, not the steward) ---


def _split_row(first: date, status: str = "confirmed") -> dict:
    return {
        "key_date": first,
        "effective_date": first,
        "ratio_from": Decimal(10),
        "ratio_to": Decimal(1),
        "status": status,
    }


@pytest.mark.parametrize("status", ["confirmed", "announced", "needs_review"])
def test_a_count_past_a_split_the_tape_has_not_reached_clears_with_the_tape(status):
    shares = {"shares": 1_000_000, "valid_from": date(2026, 9, 30)}
    flag = df.market_cap_flag(
        shares, date(2026, 8, 14), [_split_row(date(2026, 8, 17), status)], asof=date(2026, 10, 1)
    )
    assert flag is not None and flag.level == m.KNOWN_WRONG and flag.columns == ("mktcap",)
    assert flag.reason.startswith("Market cap withheld: the last close (2026-08-14)")
    assert flag.clears.startswith("Clears when the price tape reaches the split's first session")
    assert "steward" not in flag.clears


def test_a_basis_the_steward_must_settle_keeps_its_clear_text():
    """No basis, filed after the split, the tape past it: only the steward's basis (or a newer count) clears it."""
    shares = {
        "shares": 1_000_000,
        "valid_from": date(2026, 8, 1),
        "filing_accepted": datetime(2026, 8, 20, 20, 0),
    }
    flag = df.market_cap_flag(
        shares, date(2026, 8, 21), [_split_row(date(2026, 8, 17))], asof=date(2026, 8, 24)
    )
    assert flag is not None and "has not been settled" in flag.reason
    assert flag.clears.startswith("Clears when the steward sets the count's share basis")
    # setting the basis settles it; a basis past the last close then waits for the tape
    assert "which settles it" in flag.clears
    assert flag.clears.endswith(
        "a basis dated after the last close then waits for the price tape to reach it."
    )


# --- an input that could not be read --------------------------------------------------------------------------

_A, _B = UUID(int=1), UUID(int=2)


def _stops(*rows) -> dict:
    return {"asof": "2099-01-02", "theses": [{"tape_stale": list(rows)}]}


def test_a_malformed_stopped_feed_row_is_reported_and_the_others_still_read():
    good = {"security_id": str(_A), "edge": "2098-12-01"}
    bad = {"security_id": str(_B), "edge": "not a day"}
    tally = SkipTally()
    out = df.stop_readings(_stops(good, bad, "junk", {**good}), tally)
    assert list(out) == [_A]
    assert [(u.kind, u.security_id) for u in tally.rows()] == [
        (FLAG_FEED_STOP_UNREAD, _B),
        (FLAG_FEED_STOP_UNREAD, None),
    ]


def _repairs(tmp_path, **files) -> Path:
    for name, body in files.items():
        text = body if isinstance(body, str) else json.dumps(body)
        (tmp_path / f"{name}-split-basis.json").write_text(text, encoding="utf-8")
    return tmp_path


def _repair(*companies) -> dict:
    return {
        "kind": df.REPAIR_KIND,
        "recorded_at": "2099-02-03T18:00:00+00:00",
        "companies": list(companies),
    }


def _company(sid: UUID, day: str) -> dict:
    split = {"key_date": "2099-01-10", "effective_date": "2099-01-10", "factor": "10"}
    return {"security_id": str(sid), "splits": [split], "bars": [{"d": day, "factor": "10"}]}


def test_a_damaged_repair_record_is_reported_each_read_and_never_hides_the_others(tmp_path):
    """One unreadable file, and one company with a malformed bar date in a good file. The second read answers from
    the memo and still reports them."""
    root = _repairs(
        tmp_path,
        **{
            "20990203T180000Z": _repair(_company(_A, "2099-01-05"), _company(_B, "junk")),
            "20990204T180000Z": "{",
        },
    )
    for _ in range(2):
        tally = SkipTally()
        out = df.repair_corrections(root, tally)
        assert list(out) == [(str(_A), date(2099, 1, 10))]
        assert {(u.source, u.security_id, u.on) for u in tally.rows()} == {
            ("20990204T180000Z-split-basis.json", None, date(2099, 2, 4)),
            ("20990203T180000Z-split-basis.json", _B, date(2099, 2, 3)),
        }
    clean = SkipTally()
    assert df.repair_corrections(tmp_path / "never-ran", clean) == {} and not clean.rows()


def _two_splits(sid: UUID, factor: object) -> dict:
    """A bar that lacked only the newer of two splits. The bar is credited to that one only when its factor reads
    right; any other number falls back to the older."""
    old = {"key_date": "2099-01-10", "effective_date": "2099-01-10", "factor": "10"}
    new = {"key_date": "2099-01-20", "effective_date": "2099-01-20", "factor": factor}
    bar = {"d": "2099-01-05", "label": "raw", "factor": f"x{factor}"}
    return {"security_id": str(sid), "splits": [old, new], "bars": [bar]}


@pytest.mark.parametrize("bad", ["", None, "0", "0/6", "-5/6", "5/0", "nan", "inf", "five"])
def test_a_split_factor_reads_as_the_repair_writes_it_and_an_unreadable_one_is_reported(
    tmp_path, bad
):
    ratios = [("5", "6", "5/6"), ("28.5", "1", "57/2"), ("16", "1", "16")]
    companies = []
    for i, (old, new, text) in enumerate(ratios, start=10):
        factor = price_factor(Decimal(old), Decimal(new))
        assert str(factor) == text and df._split_factor(text) == float(factor)
        companies.append(_two_splits(UUID(int=i), text))
    companies.insert(1, _two_splits(_B, bad))
    root = _repairs(tmp_path, **{"20990203T180000Z": _repair(*companies)})
    tally = SkipTally()
    out = df.repair_corrections(root, tally)
    assert set(out) == {(str(UUID(int=i)), date(2099, 1, 20)) for i in (10, 11, 12)}
    assert [(u.kind, u.security_id) for u in tally.rows()] == [(FLAG_SPLIT_FIX_UNREAD, _B)]


def test_a_malformed_first_night_entry_is_reported_and_a_no_live_pass_is_not():
    good = {"first_night": ["10-for-1 2099-01-02"], "reasons": {"first_night": 3}}
    doc = {"mode": "live", "asof": "2099-01-02"}
    reads = {str(_A): good, str(_B): {**good, "reasons": {"first_night": "many"}}}
    tally = SkipTally()
    out = df.first_night_corrections(
        [{**doc, "split_reads": reads}, {"mode": "no-live", "split_reads": {str(_B): None}}], tally
    )
    assert list(out) == [(str(_A), date(2099, 1, 2))]
    assert [(u.kind, u.security_id) for u in tally.rows()] == [(FLAG_SPLIT_FIX_UNREAD, _B)]


def _artifact(run_dir: Path, i: int, **over) -> None:
    doc = {
        "status": "finished",
        "mode": "live",
        "asof": f"2099-01-0{i}",
        "started_at": f"2099-01-0{i}T03:30:00+00:00",
        "tape_evaluated": True,
        "fundamentals_evaluated": True,
        "theses": [],
        **over,
    }
    (run_dir / f"2099010{i}T033000Z.json").write_text(json.dumps(doc), encoding="utf-8")


def test_a_damaged_run_record_reaches_every_company_only_while_nothing_newer_decides(
    tmp_path, monkeypatch
):
    from pipeline import cron_run_log

    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", tmp_path)
    monkeypatch.setattr(df, "DEFAULT_REPAIRS_DIR", tmp_path / "none")
    _artifact(tmp_path, 1)
    (tmp_path / "20990102T033000Z.json").write_text("{", encoding="utf-8")
    reads = df.artifact_reads()
    assert [(u.kind, u.source) for u in reads.run_unread] == [
        (FLAG_RUN_RECORD_UNREAD, "20990102T033000Z.json")
    ]
    _artifact(tmp_path, 3)  # a whole pass newer than the damaged one: it decides the flags
    reads = df.artifact_reads()
    assert reads.run_unread == () and len(reads.unread) == 1  # Admin still counts it


def _member(*, flags=(), splits=()) -> m.MemberFlags:
    return m.MemberFlags(security_id=_A, ticker="AAA", flags=flags, splits=splits)


def test_a_company_carries_only_what_leaves_its_own_flags_unsaid():
    stop = UnreadInput(FLAG_FEED_STOP_UNREAD, "run", "stop", _A)
    fix = UnreadInput(FLAG_SPLIT_FIX_UNREAD, "f", "fix", None, date(2099, 2, 4))
    facts = [UnreadInput(FLAG_FUNDAMENTALS_UNREAD, s, "facts", _A) for s in ("one", "two")]
    other = UnreadInput(FLAG_FUNDAMENTALS_UNREAD, "one", "facts", _B)
    record = UnreadInput(FLAG_RUN_RECORD_UNREAD, "run", "record")
    rows = [stop, fix, *facts, other, record]

    def said(member, **kw):
        kw = {"asof": date(2099, 3, 1), "live": True, "read_stop": None} | kw
        return [u.reason for u in df._member_unread(member, rows, **kw)]

    # no stopped feed and no split: only its own fundamentals check, once
    assert said(_member()) == ["facts"]
    stopped = _member(flags=(SimpleNamespace(kind=m.FEED_STOPPED),))
    assert said(stopped) == ["stop", "facts"]
    assert said(stopped, live=False) == ["facts"]
    split = SimpleNamespace(took_effect=True, corrected_on=None, effective_date=date(2099, 1, 10))
    assert said(_member(splits=(split,))) == ["fix", "facts"]
    # a split after the record was written, or already read as corrected, or a view before the record
    late = SimpleNamespace(took_effect=True, corrected_on=None, effective_date=date(2099, 2, 20))
    done = SimpleNamespace(
        took_effect=True, corrected_on=date(2099, 2, 4), effective_date=date(2099, 1, 10)
    )
    assert said(_member(splits=(late, done))) == ["facts"]
    assert said(_member(splits=(split,)), asof=date(2099, 2, 1)) == ["facts"]
