"""The nightly's companyfacts PREFETCH (step 1b, ``pipeline.daily._refresh_fundamentals`` ->
``pipeline.ingest_fundamentals._prefetch_companyfacts``): the DUE companyfacts are pulled on a pool before the
serial parse and store, and nothing the step stores, reports or prints changes.

DB-backed (``db``). The network is a stub ``EdgarClient._fetch`` over a tmp cache: every request is logged with the
thread that made it, so each test COUNTS the requests and sees which ones a pool worker made. The documents are
the real EDGAR shapes (the ``filings.recent`` arrays, a companyfacts revenue concept), under fictional 00019901xx
CIKs. Writes are checked by COUNTING THE TABLE.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest

from db.session import DEFAULT_TENANT_ID
from domain.settings import get_settings
from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from pipeline import daily, pass_timings
from pipeline import ingest_fundamentals as IF
from pipeline import ingest_thesis as IT
from pipeline.ingest_fundamentals import PassMemo
from repositories import predecessor_link_repo

T = DEFAULT_TENANT_ID
_ET = ZoneInfo("America/New_York")
_POOL = "fundamentals-prefetch"

# the fixture companies (fictional CIKs)
A = "0001990101"  # due: a 10-Q accepted two hours ago (inside the 24 h grace); two share classes
B = "0001990102"  # NOT due: fetched an hour ago, nothing filed since
C = "0001990103"  # uncached: data.sec.gov answers 404 (a current-CIK 404)
D = "0001990104"  # due, with predecessor P
P = "0001990105"  # D's predecessor, uncached: 404 (adds nothing)
E = "0001990106"  # uncached: the request times out (a transient error)
F = "0001990107"  # uncached, with predecessor Q
Q = "0001990108"  # F's predecessor: a 404 marker that is NOT due (answered from the negative cache)


@pytest.fixture(autouse=True)
def _settings_reset():
    yield
    get_settings.cache_clear()


def _switch(monkeypatch, on: bool, workers: int = 4) -> None:
    monkeypatch.setenv("ALPHADECK_NIGHTLY_FUNDAMENTALS_PREFETCH", "true" if on else "false")
    monkeypatch.setenv("ALPHADECK_INGEST_FETCH_CONCURRENCY", str(workers))
    get_settings.cache_clear()


def _key(cik: str) -> str:
    return f"companyfacts/CIK{int(cik):010d}.json"


def _subs(cik: str, *rows: tuple[str, str, datetime]) -> dict:
    return {
        "cik": cik.lstrip("0"),
        "name": f"CO {cik}",
        "filings": {
            "recent": {
                "accessionNumber": [r[1] for r in rows],
                "filingDate": [r[2].astimezone(_ET).date().isoformat() for r in rows],
                "acceptanceDateTime": [
                    r[2].astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z") for r in rows
                ],
                "form": [r[0] for r in rows],
                "primaryDocument": ["doc.htm" for _ in rows],
                "items": ["" for _ in rows],
            }
        },
    }


def _facts(cik: str, *quarters: tuple[str, str, float, str, str]) -> dict:
    return {
        "cik": int(cik),
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            {"start": s, "end": e, "val": v, "filed": f, "accn": a, "form": "10-Q"}
                            for s, e, v, f, a in quarters
                        ]
                    }
                }
            }
        },
    }


def _write(cache: Path, key: str, text: str, *, written: datetime) -> None:
    p = cache / key
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    os.utime(p, (written.timestamp(),) * 2)


class _Net:
    """The stub network: URL fragment -> a document (served) or an exception (raised). Logs every request
    with the name of the thread that made it."""

    def __init__(self, answers: dict[str, object], delay: float = 0.0) -> None:
        self.answers = answers
        self.delay = delay
        self.log: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def fetch(self, url: str) -> str:
        with self._lock:
            self.log.append((url, threading.current_thread().name))
        if self.delay:
            time.sleep(self.delay)
        for frag, answer in self.answers.items():
            if frag in url:
                if isinstance(answer, Exception):
                    raise answer
                return json.dumps(answer)
        req = httpx.Request("GET", url)
        raise httpx.HTTPStatusError(
            "404 Not Found", request=req, response=httpx.Response(404, request=req)
        )

    def companyfacts(self, cik: str) -> list[str]:
        """The threads that requested ``cik``'s companyfacts, in order."""
        return [t for u, t in self.log if f"/companyfacts/CIK{int(cik):010d}" in u]


def _client(cache: Path, net: _Net) -> EdgarClient:
    class _Stub(EdgarClient):
        def _fetch(self, url: str) -> str:
            return net.fetch(url)

    return _Stub(
        cache_dir=cache, allow_live=True, user_agent="test ua", cache_ttl_s=RECURRING_CACHE_TTL_S
    )


def _sec(db, ticker: str, cik: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from, instrument_kind) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, T, ticker, cik, "2026-01-01", "equity"),
        )
    db.commit()
    return sid


def _link(db, sid: uuid.UUID, pred: str, current: str) -> None:
    predecessor_link_repo.link(
        db, sid, predecessor_cik=pred, expected_successor=current, basis="test: steward confirmed"
    )
    db.commit()


def _fact_rows(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_fundamentals")
        return cur.fetchone()["n"]


def _seed(cache: Path, now: datetime) -> dict[str, object]:
    """The cache every scenario starts from, and the network's answers."""
    recent = now - timedelta(hours=2)
    old = datetime(2026, 5, 1, 16, 30, tzinfo=_ET)
    q1 = ("2026-01-01", "2026-03-31", 100.0, "2026-05-01", "0001990101-26-000001")
    q2 = ("2026-04-01", "2026-06-30", 130.0, recent.astimezone(_ET).date().isoformat(), "x")
    two_days = now - timedelta(days=2)
    an_hour = now - timedelta(hours=1)
    # A and D: last pass's copy holds Q1; tonight's index lists a 10-Q accepted two hours ago -> DUE
    for cik in (A, D):
        _write(cache, _key(cik), json.dumps(_facts(cik, q1)), written=two_days)
        subs = _subs(cik, ("10-Q", f"{cik}-26-2", recent), ("10-Q", f"{cik}-26-1", old))
        _write(cache, f"submissions/CIK{cik}.json", json.dumps(subs), written=an_hour)
    # C and P: never pulled (no copy, no 404 marker) -> DUE; tonight's index is on disk with nothing new, so a
    # 404 marker written NOW would read as not due (a second read would meet the negative cache, not data.sec.gov)
    for cik in (C, P):
        subs = _subs(cik, ("10-Q", f"{cik}-26-1", old))
        _write(cache, f"submissions/CIK{cik}.json", json.dumps(subs), written=an_hour)
    # B: fetched an hour ago, nothing filed since -> NOT due
    _write(cache, _key(B), json.dumps(_facts(B, q1)), written=an_hour)
    _write(
        cache,
        f"submissions/CIK{B}.json",
        json.dumps(_subs(B, ("10-Q", "b1", old))),
        written=an_hour,
    )
    # Q: a 404 marker written an hour ago, nothing filed since -> NOT due (the negative cache answers)
    _write(cache, _key(Q) + ".404", "x", written=an_hour)
    _write(
        cache,
        f"submissions/CIK{Q}.json",
        json.dumps(_subs(Q, ("10-Q", "q1", old))),
        written=an_hour,
    )
    return {
        f"/companyfacts/CIK{A}": _facts(A, q1, (*q2[:4], "0001990101-26-000002")),
        f"/companyfacts/CIK{B}": _facts(B, q1, (*q2[:4], "0001990102-26-000002")),
        f"/companyfacts/CIK{D}": _facts(D, q1, (*q2[:4], "0001990104-26-000002")),
        f"/companyfacts/CIK{E}": httpx.ConnectTimeout("timed out"),
        f"/companyfacts/CIK{F}": _facts(F, (*q2[:4], "0001990107-26-000002")),
        # C, P and Q: anything else answers 404
    }


def _scenario(db, cache: Path, monkeypatch, capsys, *, on: bool) -> dict:
    """One fundamentals step over the fixture companies with the switch ``on`` or off: what it stored (the
    table counted), returned, printed and requested."""
    _switch(monkeypatch, on)
    net = _Net(_seed(cache, datetime.now(timezone.utc)))
    names = []
    for ticker, cik in (
        ("AA", A),
        ("AB", A),
        ("BB", B),
        ("CC", C),
        ("DD", D),
        ("EE", E),
        ("FF", F),
    ):
        sid = _sec(db, ticker, cik)
        if cik == D:
            _link(db, sid, P, D)
        if cik == F:
            _link(db, sid, Q, F)
        names.append(IT.NameResult(ticker, sid, 0, 0))
    client = _client(cache, net)
    before = _fact_rows(db)
    capsys.readouterr()
    out = daily._refresh_fundamentals(db, SimpleNamespace(tenant_id=T), names, client, PassMemo())
    rows = _fact_rows(db) - before
    daily._print_fundamentals(
        [daily.ThesisRunResult(thesis_id=uuid.uuid4(), name="T", fundamentals=tuple(out))],
        asof=date(2026, 1, 1),
    )
    return {
        "rows": rows,
        "results": [
            (r.ticker, r.appended, r.skipped, r.error, r.known_absent, r.screened, r.held_out)
            for r in out
        ],
        "printed": capsys.readouterr().out,
        "requests": sorted(u for u, _t in net.log),
        "counts": (client.live_fetches, client.live_completed),
        "net": net,
    }


def test_switch_on_and_off_store_return_print_and_request_the_same(
    db, tmp_path, monkeypatch, capsys
):
    """Over the same fixtures — a due company with two share classes, a not-due one, a current-CIK 404, a
    predecessor 404, a transient error and a predecessor answered from the negative cache — the step with the
    prefetch stores the same rows, returns the same per-name results, prints the same lines, makes the same
    requests and counts the same fetches as the step without it. Only WHO made the requests differs.
    """
    off = _scenario(db, tmp_path / "off", monkeypatch, capsys, on=False)
    on = _scenario(db, tmp_path / "on", monkeypatch, capsys, on=True)

    assert on["rows"] == off["rows"] > 0
    assert on["results"] == off["results"]
    assert on["printed"] == off["printed"]
    assert on["requests"] == off["requests"]
    assert on["counts"] == off["counts"]
    # and those results are the serial step's own answers, read case by case
    by = {r[0]: r for r in on["results"]}
    assert by["AA"][1] == 2 and by["AB"][1] == 2 and by["AA"][3] is None  # both classes stored
    assert by["BB"][3] is None and by["BB"][1] == 1  # not due: the cached copy, parsed as before
    assert "404 Not Found" in by["CC"][3] and by["CC"][4] is False  # a FRESH 404: loud, not "known"
    assert (
        by["DD"][3] is None and by["DD"][1] == 2
    )  # the predecessor's 404 adds nothing, fails nothing
    assert by["EE"][3] == "timed out" and by["EE"][4] is False
    assert by["FF"][3] is None and by["FF"][1] == 1  # a not-due predecessor 404 still adds nothing
    assert "fundamentals refresh ERROR: timed out" in on["printed"]
    # who asked: every current-CIK pull ran on a pool worker (a predecessor is read by the writer, after its
    # successor's read succeeded, as before); without the prefetch, all ran on the writer
    pred_url = f"/companyfacts/CIK{int(P):010d}"
    assert all(t.startswith(_POOL) for u, t in on["net"].log if pred_url not in u)
    assert [t for u, t in on["net"].log if pred_url in u] == ["MainThread"]
    assert not any(t.startswith(_POOL) for _u, t in off["net"].log)


def test_a_due_company_inside_the_grace_is_requested_ONCE_and_a_not_due_one_never(
    db, tmp_path, monkeypatch, capsys
):
    """A's newest 10-Q is two hours old, so its copy pulled a minute ago still reads as DUE to the gate: without
    the seeding the serial read would pull it again. Each due company is requested exactly once, by a worker;
    the not-due ones (B, and Q's negative-cache marker) are neither requested nor read by a worker.
    """
    reads: list[tuple[str, str]] = []
    real = EdgarClient.get_text

    def _spy(self, url, cache_key, **kw):
        reads.append((cache_key, threading.current_thread().name))
        return real(self, url, cache_key, **kw)

    monkeypatch.setattr(EdgarClient, "get_text", _spy)
    on = _scenario(db, tmp_path, monkeypatch, capsys, on=True)
    net = on["net"]

    assert net.companyfacts(A) == [net.companyfacts(A)[0]] and net.companyfacts(A)[0].startswith(
        _POOL
    )
    for cik in (C, D, P, E, F):
        assert len(net.companyfacts(cik)) == 1, cik
    assert net.companyfacts(B) == [] and net.companyfacts(Q) == []
    worker_keys = {k for k, t in reads if t.startswith(_POOL)}
    assert worker_keys == {_key(c) for c in (A, C, D, E, F)}  # P: the writer, as before
    assert on["counts"] == (
        6,
        3,
    )  # six attempts, three bodies (A, D, F); 404s and the timeout complete none


def test_two_share_classes_of_a_company_cost_one_pull_with_the_prefetch(db, tmp_path, monkeypatch):
    _switch(monkeypatch, True)
    now = datetime.now(timezone.utc)
    answers = _seed(tmp_path, now)
    net = _Net(answers)
    a1, a2 = _sec(db, "AA", A), _sec(db, "AB", A)
    out = daily._refresh_fundamentals(
        db,
        SimpleNamespace(tenant_id=T),
        [IT.NameResult("AA", a1, 0, 0), IT.NameResult("AB", a2, 0, 0)],
        _client(tmp_path, net),
        PassMemo(),
    )
    assert len(net.companyfacts(A)) == 1
    assert [(r.ticker, r.appended, r.error) for r in out] == [("AA", 2, None), ("AB", 2, None)]


class _RecordingPool(ThreadPoolExecutor):
    made: list[_RecordingPool] = []

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.shut = False
        _RecordingPool.made.append(self)

    def shutdown(self, *a, **k):
        self.shut = True
        return super().shutdown(*a, **k)


@pytest.fixture
def pools(monkeypatch):
    _RecordingPool.made = []
    monkeypatch.setattr(IF, "ThreadPoolExecutor", _RecordingPool)
    return _RecordingPool.made


def _no_workers_left() -> bool:
    return not any(t.name.startswith(_POOL) for t in threading.enumerate())


def test_the_pool_is_shut_down_when_a_fetch_raises(db, tmp_path, monkeypatch, pools):
    _switch(monkeypatch, True)
    _seed(tmp_path, datetime.now(timezone.utc))
    net = _Net({f"/companyfacts/CIK{E}": RuntimeError("connection reset")})
    sid = _sec(db, "EE", E)
    out = daily._refresh_fundamentals(
        db,
        SimpleNamespace(tenant_id=T),
        [IT.NameResult("EE", sid, 0, 0)],
        _client(tmp_path, net),
        PassMemo(),
    )
    assert [r.error for r in out] == ["connection reset"]
    assert len(net.companyfacts(E)) == 1  # handed to the name's read, never asked twice
    assert [p.shut for p in pools] == [True] and _no_workers_left()


def test_the_pool_is_shut_down_when_taking_a_result_raises(db, tmp_path, monkeypatch, pools):
    _switch(monkeypatch, True)
    net = _Net(_seed(tmp_path, datetime.now(timezone.utc)))
    sid = _sec(db, "AA", A)

    def _boom(child):
        raise RuntimeError("absorb failed")

    monkeypatch.setattr(pass_timings, "absorb", _boom)
    with pytest.raises(RuntimeError, match="absorb failed"):
        IF.ingest_fundamentals_for_securities(
            db,
            [IF.master.get(db, sid, tenant_id=T)],
            client=_client(tmp_path, net),
            tenant_id=T,
            memo=PassMemo(),
            prefetch_workers=4,
        )
    assert [p.shut for p in pools] == [True] and _no_workers_left()


def test_the_pool_is_shut_down_when_the_serial_step_raises(db, tmp_path, monkeypatch, pools):
    """The pool is finished and shut down before the serial loop runs; a fault escaping the loop (here its
    lineage read) propagates to ``run_daily``'s ``fundamentals_error`` as before, with no worker left behind.
    """
    _switch(monkeypatch, True)
    net = _Net(_seed(tmp_path, datetime.now(timezone.utc)))
    sid = _sec(db, "AA", A)
    real = IF.cik_lineage.predecessor_ciks
    calls = {"n": 0}

    def _second_raises(conn, ids):
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("lineage read failed")
        return real(conn, ids)

    monkeypatch.setattr(IF.cik_lineage, "predecessor_ciks", _second_raises)
    with pytest.raises(RuntimeError, match="lineage read failed"):
        daily._refresh_fundamentals(
            db,
            SimpleNamespace(tenant_id=T),
            [IT.NameResult("AA", sid, 0, 0)],
            _client(tmp_path, net),
            PassMemo(),
        )
    db.rollback()
    assert len(net.companyfacts(A)) == 1
    assert [p.shut for p in pools] == [True] and _no_workers_left()


def test_off_or_one_worker_builds_no_pool_and_calls_the_step_as_before(
    db, tmp_path, monkeypatch, pools
):
    """The kill switch, both ways: ``ALPHADECK_NIGHTLY_FUNDAMENTALS_PREFETCH=false`` or
    ``ALPHADECK_INGEST_FETCH_CONCURRENCY=1`` — no pool, and the step's call carries no prefetch argument.
    """
    seen: list[dict] = []
    real = IF.ingest_fundamentals_for_securities

    def _spy(conn, secs, **kw):
        seen.append(dict(kw))
        return real(conn, secs, **kw)

    monkeypatch.setattr(IF, "ingest_fundamentals_for_securities", _spy)
    sid = _sec(db, "AA", A)
    for on, workers in ((False, 4), (True, 1)):
        _switch(monkeypatch, on, workers)
        _seed(tmp_path, datetime.now(timezone.utc))
        net = _Net({})
        daily._refresh_fundamentals(
            db,
            SimpleNamespace(tenant_id=T),
            [IT.NameResult("AA", sid, 0, 0)],
            _client(tmp_path, net),
            PassMemo(),
        )
        assert not any(t.startswith(_POOL) for _u, t in net.log)
    assert pools == [] and all("prefetch_workers" not in kw for kw in seen)


def test_the_pooled_pulls_land_in_concurrent_s_and_the_legs_still_sum_to_the_total(
    db, tmp_path, monkeypatch
):
    """X5: each worker's seconds go to the thesis's ``concurrent_s`` under ``fundamentals`` and its request counts
    under the ``fundamentals`` leg (each request once); the writer's wait stays in the leg's own time, and the
    thesis's exclusive legs still sum to its total."""
    _switch(monkeypatch, True)
    answers = _seed(tmp_path, datetime.now(timezone.utc))
    net = _Net(answers, delay=0.05)
    a1, a2, d = _sec(db, "AA", A), _sec(db, "AB", A), _sec(db, "DD", D)
    names = [
        IT.NameResult("AA", a1, 0, 0),
        IT.NameResult("AB", a2, 0, 0),
        IT.NameResult("DD", d, 0, 0),
    ]
    client = _client(tmp_path, net)
    timer = pass_timings.start()
    token = pass_timings.activate(timer)
    try:
        for _t in pass_timings.per_thesis([SimpleNamespace(id="t1", name="T1")]):
            daily._refresh_fundamentals(db, SimpleNamespace(tenant_id=T), names, client, PassMemo())
    finally:
        pass_timings.deactivate(token)
    snap = timer.snapshot()
    (t,) = snap["theses"]
    assert t["concurrent_s"]["fundamentals"] >= 0.1  # two pooled pulls (A, D) of >= 0.05 s each
    assert (
        t["counts"]["fundamentals"]["sec_live"] == 2
    )  # each request counted once, on its usual leg
    assert (
        t["counts"]["fundamentals"]["sec_cached"] >= 3
    )  # the writer read the fresh copies from disk
    assert "fundamentals" in t["legs"]
    assert abs(sum(t["legs"].values()) - t["total_s"]) < 0.01  # rounded per leg
    assert snap["errors"] == []
    assert len(net.companyfacts(A)) == 1 and len(net.companyfacts(D)) == 1


# --- the review's cases: each run with the switch OFF and ON over the same fixtures, then compared ------------

G = "0001990111"  # uncached, 404 (a current-CIK failure), with predecessor R
R = "0001990112"  # G's predecessor, uncached: the serial step never reads it
S = "0001990113"  # a predecessor of a company the memo already holds as pulled
X = "0001990114"  # its company already FAILED this pass (an error in the memo)
Y = "0001990115"  # uncached, due, whose predecessor Z already failed this pass
Z = "0001990116"


def _index(cache: Path, cik: str, now: datetime) -> None:
    """Tonight's submissions index on disk, nothing filed since May: a 404 marker written NOW reads as not due."""
    old = datetime(2026, 5, 1, 16, 30, tzinfo=_ET)
    subs = _subs(cik, ("10-Q", f"{cik}-26-1", old))
    _write(cache, f"submissions/CIK{cik}.json", json.dumps(subs), written=now - timedelta(hours=1))


def _markers(cache: Path, since: datetime) -> list[tuple[str, bool]]:
    """Every 404 marker on disk, and whether it was written during the run."""
    return sorted(
        (p.name, p.stat().st_mtime >= since.timestamp() - 1)
        for p in (cache / "companyfacts").glob("*.404")
    )


def _stable(error: str | None) -> str | None:
    """An error with the busy lock's holder details (its pid and connect time differ per run) cut off."""
    if error and error.startswith("not refreshed:"):
        return "not refreshed:"
    return error


def _compare(db, tmp_path, monkeypatch, *, seed, run) -> dict[bool, dict]:
    """Run ``run(db, make_client)`` with the switch off, then on, each over a fresh copy of ``seed``'s cache and
    its own master rows; return per mode the results (ticker, appended, error, known_absent per call), the
    requests, the 404 markers and the memo's companies."""
    out: dict[bool, dict] = {}
    for on in (False, True):
        _switch(monkeypatch, on)
        cache = tmp_path / ("on" if on else "off")
        now = datetime.now(timezone.utc)
        net = _Net(seed(cache, now))
        calls, memo = run(db, lambda: _client(cache, net))
        out[on] = {
            "results": [
                [(r.ticker, r.appended, _stable(r.error), r.known_absent) for r in call]
                for call in calls
            ],
            "requests": sorted(u for u, _t in net.log),
            "markers": _markers(cache, now),
            "memo": sorted((k, v) for k, v in memo.companies.items()),
        }
    return out


def _refresh(db, client, names, memo):
    return daily._refresh_fundamentals(db, SimpleNamespace(tenant_id=T), names, client, memo)


def test_a_failed_pull_whose_company_lock_is_busy_consumes_nothing(db, tmp_path, monkeypatch):
    """The pooled pull 404s, but another writer holds the company: the name reports the busy lock and a LATER
    thesis retries it. That retry must report what the serial step reports there — a FRESH 404 (not the quiet
    cached one the marker the pull wrote would give) — so the unread pull's marker is put back as it was and the
    later thesis asks again, exactly when the serial step first asks."""
    from db.session import connect, name_session
    from db.write_lock import acquire_company_lock

    monkeypatch.setenv("ALPHADECK_INGEST_LOCK_WAIT_S", "0.3")

    def seed(cache, now):
        _index(cache, C, now)
        return {}  # everything 404s

    def run(db, make_client):
        sid = _sec(db, "CC", C)
        names = [IT.NameResult("CC", sid, 0, 0)]
        memo = PassMemo()
        other = connect()
        try:
            name_session(other, "alphadeck-writer:workbench-ingest")
            acquire_company_lock(other, sid, wait_s=0)
            first = _refresh(db, make_client(), names, memo)  # thesis 1: the company is held
        finally:
            other.close()
        later = _refresh(db, make_client(), names, memo)  # thesis 2: free again
        return [first, later], memo

    got = _compare(db, tmp_path, monkeypatch, seed=seed, run=run)
    off, on = got[False], got[True]
    assert on["results"] == off["results"]
    assert off["results"][0] == [("CC", 0, "not refreshed:", False)]
    assert off["results"][1] == [("CC", 0, "404 Not Found", False)]
    assert on["markers"] == off["markers"] == [(f"CIK{C}.json.404", True)]
    assert on["memo"] == off["memo"]
    # the one difference: the pull made for thesis 1 that the busy lock left unread
    assert on["requests"] == off["requests"] * 2


def test_a_current_cik_failure_never_pulls_its_predecessor(db, tmp_path, monkeypatch):
    """The serial step raises on the current CIK's read and never reads the predecessor: the prefetch pulls only
    current CIKs, so no request and no 404 marker is made for it."""

    def seed(cache, now):
        _index(cache, G, now)
        _index(cache, R, now)
        return {}

    def run(db, make_client):
        sid = _sec(db, "GG", G)
        _link(db, sid, R, G)
        memo = PassMemo()
        return [_refresh(db, make_client(), [IT.NameResult("GG", sid, 0, 0)], memo)], memo

    got = _compare(db, tmp_path, monkeypatch, seed=seed, run=run)
    assert got[True] == got[False]
    assert got[True]["markers"] == [(f"CIK{G}.json.404", True)]  # R: none
    assert not any(f"CIK{R}" in u for u in got[True]["requests"])


def test_a_company_the_memo_holds_as_pulled_has_nothing_prefetched_for_its_predecessor(
    db, tmp_path, monkeypatch
):
    """A sibling share class was handled earlier in the pass: the serial step reads this security's company AND
    its predecessor through the cache-only reader (an uncached predecessor fails the name: pre-existing, kept as
    is). The prefetch plans nothing for it, so the result is the serial one."""

    def seed(cache, now):
        _write(cache, _key(A), json.dumps(_facts(A)), written=now - timedelta(minutes=5))
        _index(cache, S, now)
        return {f"/companyfacts/CIK{S}": _facts(S)}

    def run(db, make_client):
        sid = _sec(db, "AH", A)
        _link(db, sid, S, A)
        memo = PassMemo()
        memo.companies[int(A)] = None  # pulled earlier this pass
        return [_refresh(db, make_client(), [IT.NameResult("AH", sid, 0, 0)], memo)], memo

    got = _compare(db, tmp_path, monkeypatch, seed=seed, run=run)
    assert got[True] == got[False]
    assert (
        got[True]["requests"] == [] and got[True]["results"][0][0][2]
    )  # the cache-only miss, as before


def test_a_security_skipped_for_a_memo_error_is_never_planned(db, tmp_path, monkeypatch):
    """Its own company, or a predecessor, already failed this pass: the serial step reports the error without a
    read. Nothing is pulled for it, and its company is never marked pulled in the memo."""

    def seed(cache, now):
        _index(cache, Y, now)
        return {f"/companyfacts/CIK{Y}": _facts(Y), f"/companyfacts/CIK{X}": _facts(X)}

    def run(db, make_client):
        x, y = _sec(db, "XX", X), _sec(db, "YY", Y)
        _link(db, y, Z, Y)
        memo = PassMemo()
        memo.companies[int(X)] = ("boom", False)
        memo.companies[int(Z)] = ("pboom", False)
        names = [IT.NameResult("XX", x, 0, 0), IT.NameResult("YY", y, 0, 0)]
        return [_refresh(db, make_client(), names, memo)], memo

    got = _compare(db, tmp_path, monkeypatch, seed=seed, run=run)
    assert got[True] == got[False]
    assert got[True]["requests"] == [] and got[True]["markers"] == []
    assert int(Y) not in dict(got[True]["memo"])
