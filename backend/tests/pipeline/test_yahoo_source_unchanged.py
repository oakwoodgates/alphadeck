"""With Yahoo as the session source (the default), a run of nights stores, flags and says exactly what it did before
the session source could be chosen, as ``golden/yahoo_source_nights.json`` records, but for a bar whose close is
outside its range (the two split companies'): its open, high and low are blank and it is a skip row.

Real settings, price legs, monitors and writers on the test database; every company and price is made up. Ids are
written as tickers and stamps as version numbers. Regenerate only for an intended change to the default path:
``ALPHADECK_WRITE_YAHOO_NIGHTS=1``.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from db.session import DEFAULT_TENANT_ID, connect
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.trading_days import is_scheduled_day
from ingest.massive_bars import parse_grouped
from ingest.prices import gap_fill as gf
from ingest.prices import ingest_security as isec
from ingest.prices.eod_loader import parse_yahoo_chart
from pipeline import daily
from pipeline import ingest_thesis as IT
from pipeline import massive_reread as mr
from pipeline import missing_closes as mc
from pipeline import tape_crosscheck as tc
from pipeline.ingest_benchmarks import ingest_benchmarks
from repositories import split_repo
from tests.pipeline.test_ingest_thesis import _FakeClient, _FakePriceSource, _subs

FIXTURE = Path(__file__).parent / "golden" / "yahoo_source_nights.json"
DAYS = [
    d for d in (date(2026, 11, 30) + timedelta(days=i) for i in range(23)) if is_scheduled_day(d)
]
NIGHTS = [d for d in DAYS if d >= date(2026, 12, 14)]
SPLIT = date(2026, 12, 17)
# agrees; 12% apart; blank, checked by last price; blank, no last price; no Massive.com trade; a listed 10-for-1
# reverse split; the same split listed by no one; a close of zero; a volume Yahoo revises
AGREE, APART, QUOTE, BLANK, NOTRADE, LISTED, UNLISTED, ZERO, REVISED = COS = tuple(
    f"ZQ{c}" for c in "ABCDEFGHI"
)
EST = timezone(timedelta(hours=-5))


def _night(d: date) -> datetime:
    return datetime.combine(d, time(22, 30), tzinfo=EST)


def _failed(status: int) -> Exception:
    req = httpx.Request("GET", "https://example.invalid/chart")
    return httpx.HTTPStatusError(
        f"{status}", request=req, response=httpx.Response(status, request=req)
    )


# one night Yahoo's pull fails: a server error, no such symbol, and a benchmark's timeout
FAILED_NIGHT = date(2026, 12, 18)
FAULTS = {AGREE: _failed(500), APART: _failed(404), "SPY": httpx.ReadTimeout("timed out")}


def _yahoo(session: date, faults: dict[str, Exception] | None = None):
    def chart(tk: str):
        if faults and tk in faults:
            raise faults[tk]
        days = [d for d in DAYS if d <= session]
        closes, vols = {d: 10.0 for d in days}, {d: 1000 for d in days}
        if tk in (QUOTE, BLANK):
            closes[session] = None
        if tk == ZERO and session >= SPLIT:
            closes[SPLIT] = 0
        if tk == REVISED:
            vols[session] = 900
        if tk in (LISTED, UNLISTED):
            for d in days:
                closes[d], vols[d] = (11.8, 100) if session >= SPLIT else (1.18, 1000)
        meta = {}
        if tk == QUOTE:
            at = datetime.combine(session, time(16, 0, 2), tzinfo=EST)
            meta = {"regularMarketPrice": 10.0, "regularMarketTime": int(at.timestamp())}
        ts = [int(datetime.combine(d, time(14, 30), tzinfo=timezone.utc).timestamp()) for d in days]
        q = {k: [10.0] * len(days) for k in ("open", "high", "low")}
        q |= {"close": [closes[d] for d in days], "volume": [vols[d] for d in days]}
        return parse_yahoo_chart(
            {"chart": {"result": [{"meta": meta, "timestamp": ts, "indicators": {"quote": [q]}}]}}
        )

    return chart


class _Massive:
    """Both whole-market files. The first read of the split's own night still has the old scale; every later
    read of a session has a lower volume."""

    def _file(self, session: date, again: bool):
        rows = []
        for t in (*COS, "SPY", "IWM"):
            c = {APART: 11.2}.get(t, 10.0)
            if t in (LISTED, UNLISTED):
                c = 1.18 if session < SPLIT or (session == SPLIT and not again) else 11.8
            if t != NOTRADE:
                rows.append({"T": t, "o": c, "h": c, "l": c, "c": c, "v": 4000 if again else 5000})
        return parse_grouped(json.dumps({"status": "DELAYED", "results": rows}), session=session)

    def day(self, session, *, allow_live):
        return self._file(session, False)

    def reread(self, session, *, allow_live):
        return self._file(session, True)

    def bars(self, *a, **k):
        return {}


def _seed(db) -> uuid.UUID:
    tid, ids = uuid.uuid4(), {uuid.uuid4(): t for t in COS}
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, 'T', 'n')",
            (tid, DEFAULT_TENANT_ID),
        )
        for i, (sid, tk) in enumerate(ids.items()):
            cur.execute(
                "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
                "VALUES (%s, %s, %s, %s, '2025-01-01')",
                (sid, DATA_TENANT_ID, tk, f"{9_900_000 + i:010d}"),
            )
            cur.execute(
                "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
                "VALUES (%s, %s, %s, %s, %s, '—', %s)",
                (uuid.uuid4(), DEFAULT_TENANT_ID, tid, i, tk, sid),
            )
    db.commit()
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=next(s for s, t in ids.items() if t == LISTED),
        key_date=SPLIT,
        values={
            "effective_date": SPLIT,
            "ratio_from": Decimal(10),
            "ratio_to": Decimal(1),
            "status": "confirmed",
            "confirmed_via": "operator",
            "value_source": "both",
            "valid_from": SPLIT,
        },
        action="confirm",
        author="test",
    )
    db.commit()
    return tid


def _pass(db, monkeypatch, tid, session, docs, faults=None) -> dict:
    """One night: the file and its re-read, the benchmark leg, the walk, the two monitors. What it said."""
    src = _Massive()
    grouped = tc.fetch_grouped(asof=session, allow_live=True, source=src, clock=lambda: 0.0)
    reread = tc.fetch_reread(asof=session, allow_live=True, source=src, clock=lambda: 0.0)
    monkeypatch.setattr(gf, "default_bar_source", lambda: src)
    gap = daily.build_gap_source(grouped, allow_live=True, reread=reread)
    prices = _FakePriceSource(_yahoo(session, faults))
    bench = ingest_benchmarks(
        db, force_refresh=True, source=prices, now=_night(session), gap_source=gap
    )
    walked = IT.ingest_thesis(
        db,
        tid,
        allow_live=True,
        force_refresh=True,
        edgar_client=_FakeClient(),
        price_source=prices,
        now=_night(session),
        gap_source=gap,
    )
    db.commit()
    results = [daily.ThesisRunResult(thesis_id=tid, name="T", ingested=walked)]
    common = {
        "results": results,
        "asof": session,
        "allow_live": True,
        "tenant_id": DATA_TENANT_ID,
        "connect": connect,
        "payloads": lambda: list(docs),
        "clock": lambda: 0.0,
    }
    missing = mc.run_missing_closes(started_at=_night(session), **common)
    s = get_settings()
    cross = tc.run_tape_crosscheck(
        grouped=grouped,
        tolerance=s.tape_crosscheck_tolerance,
        enabled=s.tape_crosscheck,
        protecting=s.price_protect_massive,
        reread=reread.day,
        **common,
    )
    again = mr.reread_run(reread, walked and results, bench, cross)
    blocks = {**missing.payload(), **cross.payload(), **again.payload()}
    # newer than the golden file: the findings whose company left every card, none here
    assert blocks["tape_crosscheck"].pop("left") == []
    docs.insert(0, {"status": "finished", "mode": "live", **blocks})
    keep = ("price_bars", "price_fill", "price_split", "price_reread", "leg_errors", "error")
    names = {
        r.ticker: {k: v for k, v in vars(r).items() if k.startswith(keep)}
        | {"skips": [(k.kind, k.accession, k.reason) for k in r.ingest_skips]}
        for r in walked
    }
    lines = [
        *mc.report_lines(missing),
        mc.filled_line(missing),
        mc.filled_night_line(missing),
        *tc.report_lines(cross),
        mr.reread_line(again.payload()[mr.KEY]),
        *IT.fill_lines(walked),
    ]
    return {
        "night": session,
        "names": names,
        "benchmarks": [
            {k: v for k, v in vars(b).items() if not k.startswith("session")} for b in bench
        ],
        "lines": lines,
        "blocks": blocks,
    }


def _tables(db) -> tuple[dict, dict]:
    """The four price tables, whole: each stamp as its place among the bar's versions."""
    out = {}
    with db.cursor() as cur:
        cur.execute("SELECT id, ticker FROM security_master")
        name = {r["id"]: r["ticker"] for r in cur.fetchall()}
        cur.execute("SELECT * FROM fact_price_eod ORDER BY security_id, d, recorded_at")
        bars, at = cur.fetchall(), {}
        rows = []
        for r in bars:
            key = (r["security_id"], r["d"])
            n = at.setdefault(key, {}).setdefault(r["recorded_at"], len(at.get(key, {})) + 1)
            vals = [r[f] for f in ("open", "high", "low", "close", "volume", "valid_from")]
            rows.append([name[r["security_id"]], r["d"], n, *vals])
        out["bars"] = sorted(rows, key=lambda x: (x[0], x[1], x[2]))
        cur.execute("SELECT * FROM price_bar_fill")
        out["fills"] = sorted(
            [
                name[r["security_id"]],
                r["d"],
                at[(r["security_id"], r["d"])][r["bar_recorded_at"]],
                *(r[f] for f in ("source", "vendor_symbol", "raw_close", "raw_volume", "factor")),
                r["reason"],
            ]
            for r in cur.fetchall()
        )
        cur.execute("SELECT * FROM price_bar_vendor_read ORDER BY recorded_at")
        out["reads"] = sorted(
            (
                [name[r["security_id"]], r["d"], r["close"], r["volume"], r["massive_close"]]
                for r in cur.fetchall()
            ),
            key=lambda x: (x[0], x[1]),
        )
        cur.execute("SELECT security_id, pull_date, bars FROM price_restatement_hold")
        out["holds"] = sorted(
            ([name[r["security_id"]], r["pull_date"], r["bars"]] for r in cur.fetchall()),
            key=lambda x: x[0],
        )
    db.commit()
    return out, name


def _plain(v, name):
    if isinstance(v, dict):
        return {str(_plain(k, name)): _plain(x, name) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x, name) for x in v]
    if isinstance(v, uuid.UUID):
        return name.get(v, "?")
    if isinstance(v, Decimal):
        return format(v.normalize(), "f")
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, str):
        for sid, tk in name.items():
            v = v.replace(str(sid), tk or "?")
        return v
    if v is None or isinstance(v, (bool, int, float)):
        return v
    return repr(v)


@pytest.mark.parametrize("failed", [False, True], ids=["every_pull", "a_failed_night"])
@pytest.mark.parametrize("protect", [False, True], ids=["protect_off", "protect_on"])
def test_yahoo_as_the_source_changes_nothing(db, monkeypatch, tmp_path, protect, failed):
    monkeypatch.setattr(isec, "PROVENANCE_DIR", tmp_path)
    monkeypatch.setattr(IT, "fetch_submissions", lambda client, cik: _subs([]))
    monkeypatch.setenv("ALPHADECK_PRICE_PROTECT_MASSIVE", str(protect).lower())
    monkeypatch.delenv("ALPHADECK_PRICE_SESSION_SOURCE", raising=False)
    get_settings.cache_clear()
    try:
        tid = _seed(db)
        docs: list[dict] = []
        said = [
            _pass(db, monkeypatch, tid, n, docs, FAULTS if failed and n == FAILED_NIGHT else None)
            for n in [*NIGHTS, NIGHTS[-1]]
        ]
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    tables, name = _tables(db)
    got = json.loads(json.dumps(_plain({"nights": said, "tables": tables}, name)))
    # a stamp in a message or a file's name is the run's own clock
    text = json.dumps(got).replace(json.dumps(str(tmp_path) + os.sep)[1:-1], "TMP/")
    text = re.sub(r"20\d{6}T\d{6}Z", "STAMP", text)
    # how long a late close took runs to the real clock too
    text = re.sub(r'("lag_h": |\(median )[\d.]+', r"\g<1>0", text)
    got = json.loads(re.sub(r"20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d[^\"\s]*", "STAMP", text))
    key = ("protect_on" if protect else "protect_off") + ("_failed_night" if failed else "")
    if os.environ.get("ALPHADECK_WRITE_YAHOO_NIGHTS"):
        FIXTURE.parent.mkdir(exist_ok=True)
        doc = json.loads(FIXTURE.read_text("utf-8")) if FIXTURE.exists() else {}
        doc[key] = got
        FIXTURE.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    want = json.loads(FIXTURE.read_text("utf-8"))[key]
    assert got["tables"] == want["tables"]
    assert got["nights"] == want["nights"]
