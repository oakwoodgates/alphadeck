"""The nightly confirms a listed split from Yahoo's history and Massive.com's price (``domain.splits.with_rebase``),
through the real split check and price leg on the test database. Every company, price and filing is made up.

``THU`` is the night before the split, ``FRI`` its listed first session.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from domain.scopes import DATA_TENANT_ID
from domain.security import Security
from domain.splits import (
    REBASE_NO_PRICE,
    REBASE_NO_STEP,
    VIA_POLYGON_TAPE,
    VIA_YAHOO_PRICE,
    CallOff,
    PolygonEvidence,
    RebaseEvidence,
    SecEvidence,
    decide,
    steps_by,
    tape_scale,
    with_rebase,
)
from ingest.prices import ingest_security as isec
from ingest.prices import session_plan as plan
from ingest.prices.session_pick import AGREED
from pipeline import detect_splits as ds
from pipeline import ingest_thesis as it
from replay.export import export_snapshot
from replay.pit import ReplayPointInTimeData, connect_mirror
from repositories import split_repo
from signals.base import PointInTimeData
from tests.ingest.test_session_pick import M, Y, _file, _gap, source  # noqa: F401  (fixture)
from tests.ingest.test_split_undo import (
    DAYS,
    FRI,
    MON,
    THU,
    TUE,
    _call_side,
    _held_rows,
    _on,
    _start,
    _tape,
    _traded,
    _yahoo,
)
from tests.ingest.test_vendor_read import TK, _night, _rows, sec  # noqa: F401  (fixture)

STAYS = "a listed split has traded and still needs review, so its price step stays in the stored history"
ET = ZoneInfo("America/New_York")


def _row(frm, to, first=FRI, id="E-1", ticker=TK):
    return PolygonEvidence(id, ticker, first, Decimal(frm), Decimal(to))


def _filing(frm=None, to=None, *, on=None, kind="trading", filed=THU, **kw):
    return SecEvidence(
        accession=kw.pop("accession", "0000000000-26-000001"),
        form="8-K",
        filed=filed,
        url="https://www.sec.gov/x",
        ratio_from=None if frm is None else Decimal(frm),
        ratio_to=None if to is None else Decimal(to),
        effective_date=on,
        date_kind=kind if on else None,
        about_a_split=True,
        **kw,
    )


@pytest.fixture
def sec_side(monkeypatch, sec):  # noqa: F811
    """What the SEC side reads: ``use(*filings, unread=, index=)``; nothing unless used."""

    def use(*filings, unread=0, index=True):
        class Reader:
            def __init__(self, client, *, memo_dir=None):
                self.submissions = {sec.cik: {} if index else None}
                self.skips = ()
                self.read_here = {s.accession for s in filings} | {
                    f"unread-{i}" for i in range(unread)
                }

            @property
            def evidence(self):
                return {s.accession: s for s in filings} | {
                    a: None for a in self.read_here if a.startswith("unread")
                }

            @evidence.setter
            def evidence(self, memo):
                pass

            def refs(self, conn, m, lo, hi):
                return {s.accession: s for s in filings if lo <= s.filed <= hi}

            def wide_refs(self, m, lo, hi):
                return {}

            def adr_readings(self, m, refs):
                return []

            def read(self, m, refs, *, confirmed=()):
                return list(refs.values()), unread

        sec.cik = "0000000001"
        monkeypatch.setattr(ds, "SecReader", Reader)

    return use


def _detector(night, rows, apply=True):
    return ds.SplitDetector(asof=night, polygon_rows=rows, polygon_status="on", apply=apply)


def _price(db, sec, night, k, *, moved, settle=None, file=True, trade=None):  # noqa: F811
    """The night's price leg. ``trade`` = the factor the as-traded price really stepped by, if not ``k``."""
    real = k if trade is None else trade
    pull = _yahoo(night, real, moved=False)
    if moved:
        for b in pull.bars:
            if b["d"] < FRI:
                for f in ("open", "high", "low", "close"):
                    b[f] *= k
                b["volume"] /= k
    got = isec.ingest_bars_for_security(
        db,
        sec,
        tenant_id=DATA_TENANT_ID,
        force_refresh=True,
        source=pull,
        now=_night(night),
        gap_source=_gap(tonight=_file(night, _traded(night, real)[0]) if file else None),
        settle=settle,
    )
    db.commit()
    return got


def _nightly(db, sec, night, k, rows, *, moved=True, **kw):  # noqa: F811
    """One company's split check, then its price leg, as the nightly runs them."""
    det = _detector(night, rows)
    det.check(db, SimpleNamespace(), sec, tenant_id=DATA_TENANT_ID)
    db.commit()
    got = _price(db, sec, night, k, moved=moved, settle=det.settle, **kw)
    det.landed(sec)
    return got, det


def _list(db, sec):  # noqa: F811
    (v,) = split_repo.latest_versions(db, tenant_id=DATA_TENANT_ID, security_ids=[sec.id])
    db.commit()
    return v


def _versions(db, sec):  # noqa: F811
    return len(_rows(db, "security_split", sec.id))


def _stays(db, sec, got, k, why):  # noqa: F811
    assert _list(db, sec).status == "needs_review"
    assert _on(_tape(db, sec), k) == "old" and got.reversioned == 0
    assert _held_rows(got, sec) == [why if why is None else f"{STAYS}{why}"]


# --- all of it holds ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("protected", [True, False], ids=["protected", "plain"])
@pytest.mark.parametrize(("frm", "to"), [(10, 1), (1, 10), (2, 1), (1, 2)])
def test_confirms_and_moves_once(db, sec, source, frm, to, protected):  # noqa: F811
    k, rows = frm / to, [_row(frm, to)]
    _start(db, sec, source, protected=protected)
    _nightly(db, sec, THU, k, rows)
    # announced nowhere, one source alone: in review, and nothing has traded yet
    assert _list(db, sec).status == "needs_review" and _on(_tape(db, sec), k) == "old"
    got, det = _nightly(db, sec, FRI, k, rows)
    v = _list(db, sec)
    assert (v.status, v.confirmed_via, v.effective_date) == ("confirmed", VIA_YAHOO_PRICE, FRI)
    assert (v.action, v.author) == (split_repo.ACTION_DETECT, split_repo.AUTHOR_DETECT)
    (said,) = det.result.appended
    assert (said.status, said.sources) == ("confirmed", "Massive.com + Yahoo + price")
    assert (got.session.label, got.session.source, got.split_refused) == (AGREED, M, ())
    assert _on(_tape(db, sec), k) == "new" and _held_rows(got, sec) == []
    assert got.protected_revised == 0 and _call_side(db, sec, FRI) is None
    # a price filed before the split reads on the new scale
    scale = tape_scale([v.model_dump()], through=FRI)
    assert 10.0 * scale(THU) == pytest.approx(10.0 * k) and scale(FRI) == 1.0
    # a second run writes nothing: the tables are counted
    tables = ("security_split", "fact_price_eod", "price_bar_fill", "price_bar_vendor_read")
    counts = [len(_rows(db, t, sec.id)) for t in tables]
    again, _ = _nightly(db, sec, FRI, k, rows)
    assert again.total == 0 and [len(_rows(db, t, sec.id)) for t in tables] == counts
    # and the next night's check leaves the confirm alone
    got, _ = _nightly(db, sec, MON, k, rows)
    assert (got.appended, got.reversioned, _versions(db, sec)) == (1, 0, counts[0])
    assert _held_rows(got, sec) == [] and got.protected_revised == 0


def test_yahoo_late_confirms_once(db, sec, source):  # noqa: F811
    """A forward split, which the tape rule never confirms: only this rule can."""
    k, rows = 0.1, [_row(1, 10)]
    _start(db, sec, source)
    _nightly(db, sec, THU, k, rows, moved=False)
    for d in (FRI, MON):
        got, _ = _nightly(db, sec, d, k, rows, moved=False)
        _stays(db, sec, got, k, ": Yahoo's history has not been seen to move by its ratio")
    got, _ = _nightly(db, sec, TUE, k, rows)
    assert _list(db, sec).confirmed_via == VIA_YAHOO_PRICE and _on(_tape(db, sec), k) == "new"
    assert got.split_refused == () and _held_rows(got, sec) == []
    n = (_versions(db, sec), len(_rows(db, "fact_price_eod", sec.id)))
    late = DAYS[DAYS.index(TUE) + 1]
    got, _ = _nightly(db, sec, late, k, rows)
    assert (got.appended, got.reversioned) == (1, 0)
    assert (_versions(db, sec), len(_rows(db, "fact_price_eod", sec.id))) == (n[0], n[1] + 1)


@pytest.mark.parametrize("kind", ["trading", "legal"])
def test_date_disagreement_keeps_listed_date(db, sec, source, sec_side, kind):  # noqa: F811
    """The SEC filing has the ratio on another day; the price stepped on the listed one."""
    far = DAYS[DAYS.index(FRI) + 5]
    sec_side(_filing(1, 10, on=far, kind=kind))
    _start(db, sec, source)
    _nightly(db, sec, FRI, 0.1, [_row(1, 10)])
    v = _list(db, sec)
    assert (v.status, v.confirmed_via) == ("confirmed", VIA_YAHOO_PRICE)
    assert (v.effective_date, v.sec_effective_date) == (FRI, far)


def test_an_sec_filing_alone_is_enough(db, sec, source, sec_side):  # noqa: F811
    sec_side(_filing(1, 10, on=FRI, kind="legal"))
    _start(db, sec, source)
    _nightly(db, sec, FRI, 0.1, [])
    v = _list(db, sec)
    assert (v.confirmed_via, v.value_source) == (VIA_YAHOO_PRICE, "sec")


# --- each condition failing alone -----------------------------------------------------------------------------


def test_stays_when_yahoo_has_not_moved(db, sec, source):  # noqa: F811
    _start(db, sec, source)
    got, _ = _nightly(db, sec, FRI, 0.1, [_row(1, 10)], moved=False)
    # x3 or more: nothing in force, so the step stays
    _stays(db, sec, got, 0.1, ": Yahoo's history has not been seen to move by its ratio")


def test_stays_when_price_did_not_step(db, sec, source):  # noqa: F811
    """Listed in error, and Yahoo carries the same error: the stored prices are right, so no row."""
    _start(db, sec, source, THU)
    before = _tape(db, sec)
    got, _ = _nightly(db, sec, FRI, 10.0, [_row(10, 1)], trade=1.0)
    assert _list(db, sec).status == "needs_review"
    assert {d: c for d, c in _tape(db, sec).items() if d != FRI} == before
    assert _held_rows(got, sec) == []


def test_stays_when_no_massive_price(db, sec, source):  # noqa: F811
    _start(db, sec, source)
    got, _ = _nightly(db, sec, FRI, 0.1, [_row(1, 10)], file=False)
    _stays(db, sec, got, 0.1, ": Massive.com has no price for its listed first session")


def test_stays_when_ratio_under_floor(db, sec, source):  # noqa: F811
    _start(db, sec, source)
    got, _ = _nightly(db, sec, FRI, 1.5, [_row(3, 2)])
    _stays(db, sec, got, 1.5, ": its ratio is too small to tell from a day's move")


@pytest.mark.parametrize("on", [FRI, None], ids=["same_day", "no_date"])
def test_stays_when_sec_ratio_differs(db, sec, source, sec_side, on):  # noqa: F811
    sec_side(_filing(1, 8, on=on))
    _start(db, sec, source)
    det = _detector(FRI, [_row(1, 10)])
    det.check(db, SimpleNamespace(), sec, tenant_id=DATA_TENANT_ID)
    db.commit()
    got = _price(db, sec, FRI, 0.1, moved=True, settle=det.settle)
    versions = split_repo.latest_versions(db, tenant_id=DATA_TENANT_ID, security_ids=[sec.id])
    db.commit()
    assert {v.status for v in versions} == {"needs_review"}
    assert _on(_tape(db, sec), 0.1) == "old"
    assert _held_rows(got, sec) == [f"{STAYS}: an SEC filing states another ratio"]


@pytest.mark.parametrize("ratio", [(1, 10), (None, None)], ids=["same_ratio", "no_ratio"])
def test_stays_when_called_off(db, sec, source, sec_side, ratio):  # noqa: F811
    frm, to = (None if r is None else Decimal(r) for r in ratio)
    sec_side(_filing(calloff=CallOff("decision", frm, to), abstain_reason="called off"))
    _start(db, sec, source)
    got, _ = _nightly(db, sec, FRI, 0.1, [_row(1, 10)])
    _stays(db, sec, got, 0.1, ": an SEC filing calls a split off")


@pytest.mark.parametrize("how", [{"unread": 1}, {"index": False}], ids=["filing", "index"])
def test_stays_when_filing_unread(db, sec, source, sec_side, how):  # noqa: F811
    sec_side(**how)
    _start(db, sec, source)
    got, _ = _nightly(db, sec, FRI, 0.1, [_row(1, 10)])
    _stays(db, sec, got, 0.1, ": an SEC filing that could settle it was not read")


def test_stays_when_massive_lists_two_ratios(db, sec, source):  # noqa: F811
    _start(db, sec, source)
    got, _ = _nightly(db, sec, FRI, 0.1, [_row(1, 10), _row(1, 8, id="E-2")])
    _stays(db, sec, got, 0.1, "")


def _again(db, sec, values, *, action, author):  # noqa: F811
    """A new version of the listed split over its newest."""
    v = _list(db, sec)
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=sec.id,
        key_date=v.key_date,
        values={**v.model_dump(), **values},
        action=action,
        author=author,
    )
    db.commit()


@pytest.mark.parametrize(
    ("action", "author"),
    [
        (split_repo.ACTION_DEMOTE, split_repo.AUTHOR_DETECT),
        (split_repo.ACTION_RESTORE, split_repo.AUTHOR_OPERATOR),
    ],
    ids=["demoted", "a_persons"],
)
def test_stays_when_demoted_or_a_person_decided(db, sec, source, action, author):  # noqa: F811
    _start(db, sec, source)
    _nightly(db, sec, THU, 0.1, [_row(1, 10)])
    _again(db, sec, {}, action=action, author=author)
    got, _ = _nightly(db, sec, FRI, 0.1, [_row(1, 10)])
    _stays(db, sec, got, 0.1, "")


def test_stays_when_traded_early(db, sec, source):  # noqa: F811
    """Listed for Monday, traded on Friday: today's behavior, before and after the listed day."""
    k, rows = 0.1, [_row(1, 10, first=MON)]
    _start(db, sec, source, THU)
    for d in (FRI, MON, TUE):
        got, _ = _nightly(db, sec, d, k, rows)
        assert _list(db, sec).status == "needs_review" and _on(_tape(db, sec), k) == "old"
        assert _held_rows(got, sec) == [
            "both sources show a listed split trading before its listed first session: check its date"
        ]


def test_the_pure_rule():
    d = decide(_row(1, 2), [], asof=FRI)
    seen = RebaseEvidence(FRI, True, THU, 10.0, 5.0)
    ok = {"called_off": False, "unread": False}
    out, why = with_rebase(d, seen, [], **ok)
    assert (out.confirmed_via, why) == (VIA_YAHOO_PRICE, None)
    assert replace(out, status=d.status, confirmed_via=None, note=d.note) == d
    # half way to the ratio, or the first bar on another day
    assert with_rebase(d, replace(seen, close=7.2), [], **ok) == (d, REBASE_NO_STEP)
    assert with_rebase(d, replace(seen, session=MON), [], **ok) == (d, REBASE_NO_PRICE)
    # nearer the ratio than 1, and never past the tape rule's band
    assert steps_by(1.5, 2) and not steps_by(1.3, 2) and not steps_by(3.4, 2)
    assert set(plan._NOTE_WORDS) >= {REBASE_NO_STEP, REBASE_NO_PRICE}


# --- who may write it -----------------------------------------------------------------------------------------


def test_only_the_applying_nightly_confirms(db, sec, source):  # noqa: F811
    k, rows = 0.1, [_row(1, 10)]
    _start(db, sec, source)
    _nightly(db, sec, THU, k, rows)
    n = _versions(db, sec)
    dry = _detector(FRI, rows, apply=False)
    dry.check(db, SimpleNamespace(), sec, tenant_id=DATA_TENANT_ID)
    db.commit()
    unchecked = _detector(FRI, rows)
    for settle in (None, dry.settle, unchecked.settle):  # no detector, a dry run, one with no check
        got = _price(db, sec, FRI, k, moved=True, settle=settle)
        assert _versions(db, sec) == n
        _stays(db, sec, got, k, "")
    assert dry.result.appended == []


def test_steward_acts_between(db, sec, source):  # noqa: F811
    k, rows = 0.1, [_row(1, 10)]
    _start(db, sec, source)
    det = _detector(FRI, rows)
    det.check(db, SimpleNamespace(), sec, tenant_id=DATA_TENANT_ID)
    db.commit()
    split_repo.reject(db, _list(db, sec).id, tenant_id=DATA_TENANT_ID)
    db.commit()
    _price(db, sec, FRI, k, moved=True, settle=det.settle)
    assert (_list(db, sec).status, _versions(db, sec)) == ("rejected", 2)
    # and one decided while the price leg ran: the stale version is refused under the lock
    seen = RebaseEvidence(FRI, True, THU, 10.0, 1.0)
    (stale,) = det._reviewable
    assert det.settle(db, sec, stale, seen) == (False, None)
    db.commit()
    assert _versions(db, sec) == 2


def test_failed_price_leg_confirms_nothing(db, sec, source, monkeypatch):  # noqa: F811
    """The confirm is in the price leg's own transaction, through the nightly's per-company ingest."""
    k, rows = 0.1, [_row(1, 10)]
    _start(db, sec, source)
    _nightly(db, sec, THU, k, rows)
    n = _versions(db, sec)

    def ingest(det):
        return it._ingest_one(
            db,
            SimpleNamespace(),
            _yahoo(FRI, k, moved=True),
            SimpleNamespace(security_id=sec.id, ticker=TK),
            tenant_id=DATA_TENANT_ID,
            allow_live=True,
            force_refresh=True,
            fund_source=None,
            now=_night(FRI),
            split_detector=det,
            gap_source=_gap(tonight=_file(FRI, _traded(FRI, k)[0])),
        )

    for leg in ("_form4_leg", "_form8k_leg", "_schedule13_leg", "_filing_index_leg"):
        monkeypatch.setattr(it, leg, lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("off")))
    with monkeypatch.context() as m:
        m.setattr(isec, "record_vendor_reads", lambda *a, **kw: 1 / 0)
        det = _detector(FRI, rows)
        assert "price" in dict(ingest(det).leg_errors)
    assert (_versions(db, sec), det.result.appended) == (n, [])
    det = _detector(FRI, rows)
    assert "price" not in dict(ingest(det).leg_errors)
    assert _list(db, sec).confirmed_via == VIA_YAHOO_PRICE and len(det.result.appended) == 1


def test_yahoo_first_never_confirms(db, sec, source):  # noqa: F811
    _start(db, sec, source)
    source(Y)
    got, _ = _nightly(db, sec, FRI, 0.1, [_row(1, 10)])
    assert _list(db, sec).status == "needs_review"
    assert got.session.note is None and _held_rows(got, sec) == []


def test_later_revoke(db, sec, source):  # noqa: F811
    """The steward's revoke stands. Yahoo keeps its scale: the prices stay, and are counted every night."""
    k, rows = 0.1, [_row(1, 10)]
    _start(db, sec, source)
    _nightly(db, sec, FRI, k, rows)
    split_repo.revoke(db, _list(db, sec).id, tenant_id=DATA_TENANT_ID)
    db.commit()
    n = _versions(db, sec)
    for d in (MON, TUE):
        got, _ = _nightly(db, sec, d, k, rows)
        assert (_list(db, sec).status, _versions(db, sec)) == ("revoked", n)
        assert got.reversioned == 0 and _on(_tape(db, sec), k) == "new"
        assert got.protected_revised > 0


# --- the public clock -----------------------------------------------------------------------------------------


def _evening(d):
    return datetime(d.year, d.month, d.day, 23, 0, tzinfo=ET)


def _live(db, d, *, known_at, clock):
    return PointInTimeData(db, asof=d, known_at=known_at, workspace=DATA_TENANT_ID, clock=clock)


def _closes(pit, sid):
    return {r["d"]: round(float(r["close"]), 6) for r in pit.price_history(sid)}


def _confirmed_night(db, sec, source, k=0.1):  # noqa: F811
    _start(db, sec, source)
    _nightly(db, sec, THU, k, [_row(1, 10)])
    before = _closes(_live(db, THU, known_at=datetime.now(timezone.utc), clock="record"), sec.id)
    _nightly(db, sec, FRI, k, [_row(1, 10)])
    return before


@pytest.mark.parametrize("engine", ["live", "mirror"])
def test_a_replay_of_that_night_sees_what_the_live_pass_saw(
    db, sec, source, tmp_path, engine  # noqa: F811
):
    _confirmed_night(db, sec, source)
    saw = _live(db, FRI, known_at=datetime.now(timezone.utc) + timedelta(minutes=1), clock="record")
    want, listed = _closes(saw, sec.id), saw.split_events(sec.id)
    with _view(db, engine, tmp_path, FRI) as pit:
        assert _closes(pit, sec.id) == want
        (row,) = pit.split_events(sec.id)
        assert (row["status"], row["confirmed_via"]) == ("confirmed", VIA_YAHOO_PRICE)
        assert tape_scale([row], through=FRI)(THU) == tape_scale(listed, through=FRI)(THU)
        assert tape_scale([row], through=FRI)(THU) == pytest.approx(0.1)


@pytest.mark.parametrize("engine", ["live", "mirror"])
def test_a_replay_of_the_night_before_has_no_split_in_force(
    db, sec, source, tmp_path, engine  # noqa: F811
):
    before = _confirmed_night(db, sec, source)
    with _view(db, engine, tmp_path, THU) as pit:
        assert _closes(pit, sec.id) == pytest.approx(before)
        assert tape_scale(pit.split_events(sec.id), through=THU)(THU - timedelta(days=1)) == 1.0


class _view:
    """The public clock's view at the evening of ``d``: read live, or from an exported mirror."""

    def __init__(self, db, engine, tmp, d):
        self.db, self.engine, self.tmp, self.d, self.con = db, engine, tmp, d, None

    def __enter__(self):
        if self.engine == "live":
            return _live(self.db, self.d, known_at=_evening(self.d), clock="public")
        export_snapshot(self.db, self.tmp, clock="public", workspace=DATA_TENANT_ID)
        self.con = connect_mirror(self.tmp)
        return ReplayPointInTimeData(
            self.con, asof=self.d, known_at=_evening(self.d), workspace=DATA_TENANT_ID
        )

    def __exit__(self, *exc):
        if self.con is not None:
            self.con.close()


def test_it_counts_from_the_same_instant_as_a_tape_confirm(db, sec, source):  # noqa: F811
    """06:00 New York time on the split's own first day, whichever automatic rule confirmed it."""
    other = Security(id=uuid.uuid4(), tenant_id=DATA_TENANT_ID, ticker="ZQTAPE")
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
            (other.id, DATA_TENANT_ID, other.ticker, DAYS[0]),
        )
    db.commit()
    _start(db, sec, source)
    _nightly(db, sec, FRI, 10.0, [_row(10, 1)])
    for d in (
        THU,
        FRI,
    ):  # the other's bars, with no detector: the tape rule finds the step on Monday
        v = _traded(d, 10.0)
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO fact_price_eod (tenant_id, security_id, d, valid_from, open, high, low, close, "
                "volume, recorded_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (DATA_TENANT_ID, other.id, d, d, v[0], v[0], v[0], v[0], v[1], _evening(d)),
            )
    db.commit()
    det = _detector(MON, [_row(10, 1, id="E-9", ticker=other.ticker)])
    det.check(db, SimpleNamespace(), other, tenant_id=DATA_TENANT_ID)
    db.commit()
    rows = split_repo.current_rows(db, tenant_id=DATA_TENANT_ID, security_ids=[sec.id, other.id])
    db.commit()
    (ours,), (tape,) = rows[sec.id], rows[other.id]
    assert (ours["confirmed_via"], tape["confirmed_via"]) == (VIA_YAHOO_PRICE, VIA_POLYGON_TAPE)
    six = datetime(FRI.year, FRI.month, FRI.day, 6, 0, tzinfo=ET)
    assert ours["recorded_at"] == tape["recorded_at"] == six
