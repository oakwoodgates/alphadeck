"""A first night that leaves a company PARTLY rescaled (prod, the night of 2026-11-30), DB-backed, COUNT THE TABLE.

THE CASE, real values. A confirmed 1-for-20 reverse split, first session 2026-11-30. The store held the history raw
through 11-27. That night the vendor re-based its history itself (x20) but served NULL closes for the five sessions
11-19 .. 11-25 (``parse_yahoo_chart`` drops a null close). The price leg named a first night, rescaled nothing
itself (every served bar already read "carries the split"), and the vendor's re-base landed through T6/T5 on
every date it served. The five stored bars it did not serve stayed raw: an island x20 inside a tape the view now
reads as carrying the split (T4 flagged "island x26", the ``splits_applied`` audit failed). The next night left it
as it was: the store now holds post-split bars, so it is no longer a first night, and the vendor still serves the
five dates null.

PROVENANCE. The stored values (close, volume of the raw versions; dates 2026-10-15 .. 11-27) are prod's Admin
``/admin/splits/{version}/tape`` readings. The vendor's bars are its pull of the 12-01 night (prod's price cache,
mtime 2026-12-01 22:45 ET), standing in for the 11-30 night's pull, which that pull overwrote: on every date the
vendor served, the version prod wrote on the 11-30 night equals this pull's value (e.g. 11-18 2.474, 11-27 1.926),
and the 11-30 night's ``split_reads`` counted zero rescaled bars, so the five sessions were not served that night
either. The stored rows carry no open / high / low: the tape readings hold only close and volume, and neither
``split_normalize`` nor the restatement compare reads them. The company is named by a neutral ticker.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from db.session import DEFAULT_TENANT_ID
from domain.security import Security
from domain.splits import STATUS_CONFIRMED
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


def _payload(through: date) -> dict:
    """The vendor's chart payload up to ``through`` (09:30 ET stamps, as Yahoo serves them)."""
    rows = [r for r in VENDOR if date.fromisoformat(r[0]) <= through]
    ts = [
        int(datetime.fromisoformat(f"{r[0]}T14:30:00+00:00").timestamp())
        for r in rows  # 09:30 ET in November = 14:30 UTC
    ]
    cols = list(zip(*(r[1:] for r in rows), strict=True))
    quote = dict(zip(("open", "high", "low", "close", "volume"), map(list, cols), strict=True))
    return {"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [quote]}}]}}


class _Vendor:
    def __init__(self, through: date):
        self.bars = parse_yahoo_chart(_payload(through))

    def get_bars(self, ticker, *, allow_live=False, force_refresh=False):
        return [dict(b) for b in self.bars]


def _seed(db):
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
            "close": Decimal(c),
            "volume": Decimal(v),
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


def test_the_vendor_nulls_the_five_sessions_and_the_leg_names_a_first_night_it_did_not_apply(db):
    """What main does tonight, stated as MEASURED on prod: the five null sessions never reach the leg, the leg
    rescales nothing itself, the vendor's re-base lands on the 26 dates it served, the five stay raw, and the
    next night changes nothing."""
    sid = _seed(db)
    vendor = _Vendor(FIRST)
    assert not {b["d"] for b in vendor.bars} & set(GAP)  # the null closes are dropped at the parse
    n0 = _rows(db, sid)
    first = _night(db, sid, vendor, NIGHT_1)
    assert first.split_first_night == ("1-for-20 reverse split 2026-11-30",)
    assert first.split_normalized == {}  # nothing rescaled by the leg (prod's ``reasons: {}``)
    assert (first.appended, first.reversioned, first.held) == (1, 26, 0)
    assert _rows(db, sid) == n0 + 27
    scales = _scales(db, sid)
    assert {d for d, s in scales.items() if abs(s - 1) < 1e-9} == set(GAP)
    assert all(abs(s / K - 1) < 0.03 for d, s in scales.items() if d not in GAP)
    n1 = _rows(db, sid)
    second = _night(db, sid, _Vendor(date(2026, 12, 1)), NIGHT_2)
    assert second.split_first_night == ()
    assert (second.appended, second.reversioned, second.held) == (1, 0, 0)  # 12-01 only
    assert _rows(db, sid) == n1 + 1
    assert {d for d, s in _scales(db, sid).items() if abs(s - 1) < 1e-9} == set(GAP)


@pytest.mark.xfail(
    strict=True,
    reason="the first night is not all-or-nothing: five raw bars stay beside a re-based tape (fix pending)",
)
def test_a_first_night_leaves_every_pre_split_bar_on_one_scale(db):
    """RULE ZERO for the first night: after the pass, every stored pre-split bar is on ONE scale (all on the new
    one, or all left raw and the company flagged). Fails on main: 26 bars at ~x20, five at x1."""
    sid = _seed(db)
    _night(db, sid, _Vendor(FIRST), NIGHT_1)
    scales = _scales(db, sid)
    on_new = {d for d, s in scales.items() if abs(s / K - 1) < 0.03}
    on_raw = {d for d, s in scales.items() if abs(s - 1) < 0.03}
    assert on_new == set(scales) or on_raw == set(scales), (sorted(on_new), sorted(on_raw))
