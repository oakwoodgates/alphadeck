"""Rule zero for a split's first night (``ingest.prices.split_guard``), DB-backed, COUNT THE TABLE.

THE CASE, real values (prod, the night of 2026-11-30). A confirmed 1-for-20 reverse split, first session 2026-11-30.
The store held the history raw through 11-27. That night the vendor re-based its history itself (x20) but served
NULL closes for the five sessions 11-19 .. 11-25 (``parse_yahoo_chart`` drops a null close). Before the fix the
price leg named a first night, rescaled nothing itself, the vendor's re-base landed on every date it served, and the
five stored bars it did not serve stayed raw: an island x20 every view read (T4 "island x26", the
``splits_applied`` audit failed), which the next night could not heal. Now the first night moves the WHOLE company
(the five from the store) at one stamp with a revocable provenance file, or — when the tape cannot be put on one
scale — writes nothing before the split and names the company.

PROVENANCE. The stored values (close, volume of the raw versions; dates 2026-10-15 .. 11-27) are prod's Admin
``/admin/splits/{version}/tape`` readings. The vendor's bars are its pull of the 12-01 night (prod's price cache,
mtime 2026-12-01 22:45 ET), standing in for the 11-30 night's pull, which that pull overwrote: on every date the
vendor served, the version prod wrote on the 11-30 night equals this pull's value (e.g. 11-18 2.474, 11-27 1.926),
and the 11-30 night's ``split_reads`` counted zero rescaled bars, so the five sessions were not served that night
either. The stored rows carry no open / high / low: the tape readings hold only close and volume, and neither
``split_normalize`` nor the restatement compare reads them. The company is named by a neutral ticker.

Two cases are CONTRACTS on these real inputs with one stated edit each, named where used: "a store that kept a
vendor island" stores 10-15 at the vendor's own adjusted value (4.07, volume 34,124 — the store a past vendor
island leaves; the first night's clean-run proof then refuses); "the vendor served the five" serves 11-19 .. 11-25
at the stored raw close x20 and volume / 20 (the re-base without the nulls).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from db.session import DEFAULT_TENANT_ID
from domain.security import Security
from domain.splits import STATUS_CONFIRMED
from ingest.prices import ingest_security
from ingest.prices.eod_loader import ingest_prices, parse_yahoo_chart
from ingest.prices.ingest_security import ingest_bars_for_security
from repositories import split_repo

TK = "RSPL"  # neutral
SID = "6d3f1f0e-5b1a-4c1e-9a55-2f1f5e0b7c11"
FIRST = date(2026, 11, 30)
K = 20
NIGHT_1 = datetime(2026, 12, 1, 3, 30, tzinfo=timezone.utc)  # the 11-30 pass
NIGHT_2 = datetime(2026, 12, 2, 3, 30, tzinfo=timezone.utc)  # the 12-01 pass
GAP = [date(2026, 11, d) for d in (19, 20, 23, 24, 25)]  # the sessions the vendor served null

# the stored raw versions before the 11-30 night: d, close, volume (Admin tape readings)
STORED = [
    ("2026-10-15", "0.203999996185303", "672500"),
    ("2026-10-16", "0.19200000166893", "434800"),
    ("2026-10-19", "0.193000003695488", "257600"),
    ("2026-10-20", "0.197999998927116", "123300"),
    ("2026-10-21", "0.200000002980232", "252100"),
    ("2026-10-22", "0.202000007033348", "205200"),
    ("2026-10-23", "0.194999992847443", "253500"),
    ("2026-10-26", "0.185000002384186", "989500"),
    ("2026-10-27", "0.156000003218651", "2848500"),
    ("2026-10-28", "0.144999995827675", "784300"),
    ("2026-10-29", "0.148000001907349", "3508900"),
    ("2026-10-30", "0.146999999880791", "483500"),
    ("2026-11-02", "0.156000003218651", "368300"),
    ("2026-11-03", "0.158999994397163", "466700"),
    ("2026-11-04", "0.159999996423721", "848800"),
    ("2026-11-05", "0.141000002622604", "991700"),
    ("2026-11-06", "0.130999997258186", "674500"),
    ("2026-11-09", "0.130999997258186", "706200"),
    ("2026-11-10", "0.131999999284744", "581400"),
    ("2026-11-11", "0.142000004649162", "633600"),
    ("2026-11-12", "0.142000004649162", "250100"),
    ("2026-11-13", "0.135000005364418", "247100"),
    ("2026-11-16", "0.127000004053116", "578600"),
    ("2026-11-17", "0.122000001370907", "112400"),
    ("2026-11-18", "0.123999997973442", "244400"),
    ("2026-11-19", "0.10700000077486", "781300"),
    ("2026-11-20", "0.096000000834465", "475900"),
    ("2026-11-23", "0.0939999967813492", "1123400"),
    ("2026-11-24", "0.101999998092651", "539500"),
    ("2026-11-25", "0.0820000022649765", "2323900"),
    ("2026-11-27", "0.096000000834465", "2229000"),
]

# the vendor's pull: d, open, high, low, close, volume (None = a null bar, as served)
VENDOR = [
    (
        "2026-10-15",
        3.742000102996826,
        4.190000057220459,
        3.497999906539917,
        4.070000171661377,
        34124,
    ),
    (
        "2026-10-16",
        4.131999969482422,
        4.260000228881836,
        3.805000066757202,
        3.8440001010894775,
        21737,
    ),
    (
        "2026-10-19",
        4.046000003814697,
        4.050000190734863,
        3.8459999561309814,
        3.8499999046325684,
        12902,
    ),
    (
        "2026-10-20",
        3.799999952316284,
        4.099999904632568,
        3.799999952316284,
        3.9600000381469727,
        6220,
    ),
    (
        "2026-10-21",
        4.001999855041504,
        4.138000011444092,
        3.9600000381469727,
        4.007999897003174,
        12604,
    ),
    (
        "2026-10-22",
        4.139999866485596,
        4.159999847412109,
        3.9619998931884766,
        4.0320000648498535,
        10264,
    ),
    (
        "2026-10-23",
        3.98799991607666,
        4.111999988555908,
        3.700000047683716,
        3.9000000953674316,
        12675,
    ),
    (
        "2026-10-26",
        3.799999952316284,
        3.799999952316284,
        3.552000045776367,
        3.691999912261963,
        50025,
    ),
    (
        "2026-10-27",
        3.799999952316284,
        3.9800000190734863,
        2.940000057220459,
        3.119999885559082,
        142664,
    ),
    (
        "2026-10-28",
        3.196000099182129,
        3.197999954223633,
        2.8410000801086426,
        2.890000104904175,
        39284,
    ),
    (
        "2026-10-29",
        2.930000066757202,
        3.5980000495910645,
        2.9040000438690186,
        2.9600000381469727,
        179305,
    ),
    (
        "2026-10-30",
        2.9800000190734863,
        3.118000030517578,
        2.828000068664551,
        2.936000108718872,
        24705,
    ),
    ("2026-11-02", 3.0, 3.3399999141693115, 3.0, 3.115999937057495, 18440),
    (
        "2026-11-03",
        3.1600000858306885,
        3.2119998931884766,
        3.0179998874664307,
        3.180000066757202,
        23412,
    ),
    (
        "2026-11-04",
        3.2320001125335693,
        3.447999954223633,
        3.200000047683716,
        3.200000047683716,
        43219,
    ),
    (
        "2026-11-05",
        3.200000047683716,
        3.2060000896453857,
        2.815999984741211,
        2.815999984741211,
        52699,
    ),
    (
        "2026-11-06",
        2.99399995803833,
        2.99399995803833,
        2.5999999046325684,
        2.611999988555908,
        33819,
    ),
    (
        "2026-11-09",
        2.6640000343322754,
        2.7179999351501465,
        2.4200000762939453,
        2.624000072479248,
        35390,
    ),
    (
        "2026-11-10",
        2.9000000953674316,
        2.9000000953674316,
        2.5999999046325684,
        2.630000114440918,
        29087,
    ),
    (
        "2026-11-11",
        2.630000114440918,
        3.00600004196167,
        2.611999988555908,
        2.8359999656677246,
        31892,
    ),
    (
        "2026-11-12",
        2.7920000553131104,
        2.8940000534057617,
        2.740000009536743,
        2.8299999237060547,
        12508,
    ),
    ("2026-11-13", 3.0, 3.0, 2.5999999046325684, 2.7019999027252197, 12353),
    (
        "2026-11-16",
        2.5999999046325684,
        2.7090001106262207,
        2.440000057220459,
        2.5320000648498535,
        29365,
    ),
    (
        "2026-11-17",
        2.680000066757202,
        2.696000099182129,
        2.440000057220459,
        2.441999912261963,
        5746,
    ),
    ("2026-11-18", 2.5, 2.5999999046325684, 2.440000057220459, 2.4739999771118164, 12234),
    ("2026-11-19", None, None, None, None, None),
    ("2026-11-20", None, None, None, None, None),
    ("2026-11-23", None, None, None, None, None),
    ("2026-11-24", None, None, None, None, None),
    ("2026-11-25", None, None, None, None, None),
    ("2026-11-27", 1.6619999408721924, 2.0, 1.6619999408721924, 1.9259999990463257, 111450),
    ("2026-11-30", 1.6699999570846558, 2.0, 1.5, 1.7000000476837158, 39709),
    (
        "2026-12-01",
        1.7000000476837158,
        1.7050000429153442,
        1.4600000381469727,
        1.559999942779541,
        54446,
    ),
]


def _payload(through: date, edit: dict | None = None) -> dict:
    """The vendor's chart payload up to ``through`` (09:30 ET stamps, as Yahoo serves them); ``edit`` replaces
    the named dates' rows (a stated edit)."""
    rows = [(edit or {}).get(r[0], r) for r in VENDOR if date.fromisoformat(r[0]) <= through]
    ts = [
        int(datetime.fromisoformat(f"{r[0]}T14:30:00+00:00").timestamp())
        for r in rows  # 09:30 ET in November = 14:30 UTC
    ]
    cols = list(zip(*(r[1:] for r in rows), strict=True))
    quote = dict(zip(("open", "high", "low", "close", "volume"), map(list, cols), strict=True))
    return {"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [quote]}}]}}


class _Vendor:
    def __init__(self, through: date, edit: dict | None = None):
        self.bars = parse_yahoo_chart(_payload(through, edit))

    def get_bars(self, ticker, *, allow_live=False, force_refresh=False):
        return [dict(b) for b in self.bars]


def _seed(db, edit: dict | None = None):
    """The company, its confirmed split and the stored raw tape; ``edit`` replaces named dates' (close,
    volume) (a stated edit)."""
    import uuid

    sid = uuid.UUID(SID)
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, TK, "Reverse Split Co", "2020-01-01"),
        )
    split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=sid,
        key_date=FIRST,
        values={
            "effective_date": FIRST,
            "ratio_from": Decimal(K),
            "ratio_to": Decimal(1),
            "status": STATUS_CONFIRMED,
            "confirmed_via": "auto:sec+polygon",
            "value_source": "both",
            "sec_accession": "0001493152-26-054112",
            "sec_effective_date": FIRST,
            "sec_ratio_from": Decimal(K),
            "sec_ratio_to": Decimal(1),
            "polygon_execution_date": FIRST,
            "polygon_split_from": Decimal(K),
            "polygon_split_to": Decimal(1),
            "valid_from": date(2026, 11, 25),
        },
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    rows = [
        {
            "d": date.fromisoformat(d),
            "open": None,
            "high": None,
            "low": None,
            "close": Decimal((edit or {}).get(d, (c, v))[0]),
            "volume": Decimal((edit or {}).get(d, (c, v))[1]),
        }
        for d, c, v in STORED
    ]
    ingest_prices(db, sid, rows, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    return sid


def _night(db, sid, vendor, now):
    sec = Security(id=sid, tenant_id=DEFAULT_TENANT_ID, ticker=TK)
    res = ingest_bars_for_security(
        db,
        sec,
        tenant_id=DEFAULT_TENANT_ID,
        allow_live=True,
        force_refresh=True,
        source=vendor,
        now=now,
    )
    db.commit()
    return res


def _rows(db, sid) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_price_eod WHERE security_id = %s", (sid,))
        return cur.fetchone()["n"]


def _newest(db, sid) -> dict[date, float]:
    with db.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (d) d, close FROM fact_price_eod WHERE security_id = %s "
            "ORDER BY d, recorded_at DESC",
            (sid,),
        )
        return {r["d"]: float(r["close"]) for r in cur.fetchall()}


def _scales(db, sid) -> dict[date, float]:
    """Per pre-split date, the newest stored close over the raw one stored before the night: 1 = still raw, ~K =
    on the new scale."""
    raw = {date.fromisoformat(d): float(c) for d, c, _ in STORED}
    newest = _newest(db, sid)
    return {d: newest[d] / raw[d] for d in raw if d < FIRST}


def _on_one_scale(db, sid) -> str | None:
    """``"new"`` / ``"raw"`` when every stored pre-split bar is on one scale, else None (two scales)."""
    scales = _scales(db, sid)
    if all(abs(s / K - 1) < 0.03 for s in scales.values()):
        return "new"
    if all(abs(s - 1) < 0.03 for s in scales.values()):
        return "raw"
    return None


def _provenance(stamp: str) -> dict:
    from pipeline import repair_split_basis as rsb

    path, blob = rsb.find_provenance(stamp, ingest_security.PROVENANCE_DIR)
    assert path.name.endswith(f"-{TK}-first-night-split-basis.json")
    return blob


def test_a_first_night_with_five_null_sessions_moves_the_whole_company(db):
    """The 2026-11-30 night, fixed. The vendor re-based 26 sessions and served five null; the five are rescaled
    from the store (x20 exactly, volume / 20), so every pre-split bar is on one scale. ONE stamp names the 31
    pre-split bars, the provenance file (the repair tool's format, no raw prints) lists them, the summary reads
    a first night (five moved) AND a vendor re-base. The next night writes only its new bar."""
    sid = _seed(db)
    vendor = _Vendor(FIRST)
    assert not {b["d"] for b in vendor.bars} & set(GAP)  # the null closes are dropped at the parse
    n0 = _rows(db, sid)
    first = _night(db, sid, vendor, NIGHT_1)
    assert first.split_refused == ()
    assert first.split_first_night == ("1-for-20 reverse split 2026-11-30",)
    assert first.split_vendor_rebased == ("1-for-20 reverse split 2026-11-30",)
    assert first.split_normalized == {"first_night": 5}
    assert (first.appended, first.reversioned, first.held) == (1, 31, 0)
    assert first.split_stamped == 31
    assert _rows(db, sid) == n0 + 32
    assert _on_one_scale(db, sid) == "new"
    raw = {date.fromisoformat(d): float(c) for d, c, _ in STORED}
    newest = _newest(db, sid)
    for d in GAP:
        assert newest[d] == pytest.approx(raw[d] * K, rel=1e-9)
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM fact_price_eod WHERE security_id = %s AND recorded_at = %s",
            (sid, datetime.fromisoformat(first.split_stamp)),
        )
        assert cur.fetchone()["n"] == 31
    blob = _provenance(first.split_stamp)
    assert blob["kind"] == "split_basis_first_night" and "no raw prints" in blob["raw_prints"]
    (comp,) = blob["companies"]
    assert len(comp["bars"]) == 31 and comp["added"] == []
    assert {b["d"] for b in comp["bars"] if b["label"] == "first_night"} == {
        d.isoformat() for d in GAP
    }
    n1 = _rows(db, sid)
    second = _night(db, sid, _Vendor(date(2026, 12, 1)), NIGHT_2)
    assert (second.split_first_night, second.split_vendor_rebased, second.split_refused) == (
        (),
        (),
        (),
    )
    assert (second.appended, second.reversioned, second.held) == (1, 0, 0)  # 12-01 only
    assert _rows(db, sid) == n1 + 1 and _on_one_scale(db, sid) == "new"


def test_the_first_night_is_revocable_by_its_stamp(db):
    """``--revoke STAMP`` reads the first night's provenance and appends every prior value back (nothing
    deleted): the tape is raw again, on one scale."""
    from pipeline import repair_split_basis as rsb

    sid = _seed(db)
    first = _night(db, sid, _Vendor(FIRST), NIGHT_1)
    n1 = _rows(db, sid)
    res = rsb.revoke(db, _provenance(first.split_stamp))
    assert res.appended == 31 and _rows(db, sid) == n1 + 31
    assert _on_one_scale(db, sid) == "raw"


def test_a_first_night_that_cannot_reach_one_scale_writes_nothing_before_the_split(db):
    """CONTRACT, "a store that kept a vendor island": 10-15 stored on the new scale already, so the first
    night's clean-run proof refuses to rescale (a split-sized step inside the run) and the five null sessions
    cannot move. The vendor's re-base of the other 25 would leave two scales: NONE of it lands, the post-split
    11-30 bar does, and the company is named with the reason. The next night (no longer a first night, the
    store reads RAW) refuses the re-base again."""
    sid = _seed(db, edit={"2026-10-15": ("4.070000171661377", "34124")})
    n0 = _rows(db, sid)
    first = _night(db, sid, _Vendor(FIRST), NIGHT_1)
    assert first.split_refused and first.split_first_night == ()
    assert first.split_vendor_rebased == () and first.split_stamp is None
    assert "first_night" not in first.split_normalized
    assert (first.appended, first.reversioned) == (1, 0)
    assert _rows(db, sid) == n0 + 1
    scales = _scales(db, sid)
    assert all(abs(s - 1) < 1e-9 for d, s in scales.items() if d.isoformat() != "2026-10-15")
    second = _night(db, sid, _Vendor(date(2026, 12, 1)), NIGHT_2)
    assert second.split_refused and (second.appended, second.reversioned) == (1, 0)
    assert _rows(db, sid) == n0 + 2


def test_a_vendor_re_base_with_nothing_missing_is_named_a_vendor_re_base_not_a_first_night(db):
    """CONTRACT, "the vendor served the five": the vendor re-based every pre-split session itself. Nothing is
    rescaled here, so no first night is named; the re-base is named for what it is, and it still lands at one
    stamp with its provenance (revocable)."""
    raw = {d: (float(c), float(v)) for d, c, v in STORED}
    edit = {
        d.isoformat(): (
            d.isoformat(),
            None,
            None,
            None,
            raw[d.isoformat()][0] * K,
            raw[d.isoformat()][1] / K,
        )
        for d in GAP
    }
    sid = _seed(db)
    first = _night(db, sid, _Vendor(FIRST, edit), NIGHT_1)
    assert first.split_first_night == () and first.split_normalized == {}
    assert first.split_vendor_rebased == ("1-for-20 reverse split 2026-11-30",)
    assert first.split_refused == () and first.split_stamped == 31
    assert _on_one_scale(db, sid) == "new"
    bars = _provenance(first.split_stamp)["companies"][0]["bars"]
    assert all(b["label"] == "vendor" for b in bars)


def test_the_pass_summary_names_a_refusal_a_vendor_re_base_and_the_undo(capsys, caplog):
    import logging
    import uuid

    from pipeline.ingest_thesis import NameResult, print_split_lines, split_reads_of

    a, b = uuid.uuid4(), uuid.uuid4()
    rows = [
        NameResult(
            "RSPL",
            a,
            0,
            0,
            price_bars_split_normalized={"first_night": 5},
            price_split_first_night=("1-for-20 reverse split 2026-11-30",),
            price_split_vendor_rebased=("1-for-20 reverse split 2026-11-30",),
            price_split_stamp="2026-12-01T03:31:00+00:00",
            price_split_stamped=31,
            price_split_provenance="/data/repairs/x-RSPL-first-night-split-basis.json",
        ),
        NameResult(
            "XSPL",
            b,
            0,
            0,
            price_split_refused=("T4 would flag the tape: island x20.00 (2026-11-19..2026-11-25)",),
        ),
    ]
    reads = split_reads_of(rows)
    assert reads[str(a)]["stamped"]["bars"] == 31 and "refused" not in reads[str(a)]
    assert reads[str(b)]["refused"] and reads[str(b)]["reasons"] == {}
    with caplog.at_level(logging.WARNING, logger="pipeline.ingest_thesis"):
        print_split_lines(rows, previous=None)
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("split list: 5 price bar(s) of 2 name(s)")
    first = next(x for x in out if x.startswith("RSPL: split applied"))
    assert "31 bar(s) at 2026-12-01T03:31:00+00:00" in first
    assert "--revoke 2026-12-01T03:31:00+00:00" in first
    assert any(x.startswith("RSPL: the vendor re-based its own history") for x in out)
    refused = next(x for x in out if x.startswith("XSPL: split NOT applied"))
    assert "pipeline.repair_split_basis --ticker XSPL" in refused
    assert sum(1 for r in caplog.records if r.levelno == logging.WARNING) == 3
