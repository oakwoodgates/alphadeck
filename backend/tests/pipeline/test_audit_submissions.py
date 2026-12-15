"""The audit's missing filings (``pipeline/audit_submissions.py``): the late nightly step that caches the complete
submission of a filing a steward cited when the share-count audit cannot read it from the cache.

- Only a share count a steward set (an email in ``ratified_by``) and shown today is considered (the audit reads
  share counts only, so a cash value is never a reason); one fetch per accession; a filing the audit can already read (its submission, or the cited document under
  its own key) is never fetched.
- Idempotent: a second run makes no request (counted through the fake client).
- Bounded by ``max_fetches``, by the pass's time bound and by failed fetches in a row: the rest is ``left`` for the
  next night and the stop recorded. A filing that failed on the previous pass goes last; one too large for the audit
  is not cached and not asked for again.
- A ``source_ref`` with no EDGAR accession is counted ``unparsed``, never guessed.
- A failed fetch, or a body that is not a whole submission, is counted ``failed`` with its text and nothing is
  cached; a ``--no-live`` run reads nothing and fetches nothing.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). The client is a real ``EdgarClient``
whose network call is replaced (no request leaves the box).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

from db.session import connect
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest.cash_burn import ingest_cash_burn
from ingest.edgar.client import EdgarClient
from ingest.shares import ingest_shares_outstanding
from pipeline import audit_submissions as leg

STEWARD = "steward@example.test"
ACC_A = "0000000007-26-000001"
ACC_B = "0000000007-26-000002"
ACC_C = "0000000007-26-000003"
REF_A = "https://www.sec.gov/Archives/edgar/data/7/000000000726000001/a-10q.htm"
REF_B = "https://www.sec.gov/Archives/edgar/data/7/000000000726000002/b-10q.htm"
REF_C = "https://www.sec.gov/Archives/edgar/data/7/000000000726000003/c-10q.htm"
D = date(2026, 6, 30)
WHOLE = "<SEC-DOCUMENT>\n<DOCUMENT>\n<TYPE>10-Q\n<FILENAME>a-10q.htm\n<TEXT>x</TEXT>\n</DOCUMENT>\n</SEC-DOCUMENT>\n"


class _Budget:
    def acquire(self) -> None:
        pass

    def penalize(self, seconds: float) -> None:
        pass


class _Client(EdgarClient):
    """A live recurring client whose network call is replaced: every request is counted, and answered with
    ``bodies[url]`` (an exception is raised)."""

    def __init__(self, cache_dir: Path, bodies: dict[str, object] | None = None):
        super().__init__(cache_dir=cache_dir, allow_live=True, budget=_Budget(), user_agent="test")
        self.requests: list[str] = []
        self.bodies = bodies or {}

    def _fetch(self, url: str) -> str:
        self.requests.append(url)
        body = self.bodies.get(url, WHOLE)
        if isinstance(body, BaseException):
            raise body
        return str(body)


def _company(db, ticker: str) -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp", "0000000007", date(2026, 1, 1)),
        )
    db.commit()
    return sid


def _shares(db, ref: str, by: str | None = STEWARD, ticker: str | None = None) -> UUID:
    sid = _company(db, ticker or f"S{uuid4().hex[:5].upper()}")
    ingest_shares_outstanding(
        db,
        sid,
        shares=10_000_000,
        source="ratified",
        source_ref=ref,
        event_date=D,
        ratified_by=by,
        tenant_id=DATA_TENANT_ID,
    )
    db.commit()
    return sid


def _cash(db, sid: UUID, ref: str) -> None:
    ingest_cash_burn(
        db,
        sid,
        cash_usd=5_000_000,
        quarterly_burn_usd=1_000_000,
        source="ratified",
        source_ref=ref,
        event_date=D,
        ratified_by=STEWARD,
        tenant_id=DATA_TENANT_ID,
    )
    db.commit()


def _url(acc: str) -> str:
    return f"{get_settings().sec_archives_base}/7/{acc.replace('-', '')}/{acc}.txt"


def test_a_steward_set_value_citing_an_uncached_filing_is_fetched_once_and_never_again(
    db, tmp_path
):
    sid = _shares(db, REF_A)
    _cash(db, sid, REF_A)  # the same filing for cash and burn: still one fetch
    _cash(
        db, _shares(db, REF_B, by="auto"), REF_C
    )  # a machine count, a steward's cash value: neither is read
    client = _Client(tmp_path)
    block = leg.run(live=True, connect=connect, client=client)
    assert client.requests == [_url(ACC_A)]
    assert (block["status"], block["wanted"], block["fetched"], block["failed"], block["left"]) == (
        "ok",
        1,
        1,
        0,
        0,
    )
    assert (tmp_path / leg.submission_key(ACC_A)).read_text(encoding="utf-8") == WHOLE
    # idempotent: a second run asks for nothing
    again = _Client(tmp_path)
    block = leg.run(live=True, connect=connect, client=again)
    assert again.requests == []
    assert (block["wanted"], block["fetched"]) == (0, 0)


def test_a_filing_the_audit_can_already_read_is_not_fetched(db, tmp_path):
    _shares(db, REF_A)
    _shares(db, REF_B)
    # A's cited document is cached under its own key; B's complete submission is cached
    (tmp_path / "forms" / ACC_A).mkdir(parents=True)
    (tmp_path / "forms" / ACC_A / "a-10q.htm").write_text("doc", encoding="utf-8")
    (tmp_path / "forms" / ACC_B).mkdir(parents=True)
    (tmp_path / leg.submission_key(ACC_B)).write_text(WHOLE, encoding="utf-8")
    client = _Client(tmp_path)
    block = leg.run(live=True, connect=connect, client=client)
    assert client.requests == []
    assert block["wanted"] == 0


def test_a_folder_citation_needs_the_submission(tmp_path):
    folder = "https://www.sec.gov/Archives/edgar/data/7/000000000726000001/"
    (tmp_path / "forms" / ACC_A).mkdir(parents=True)
    (tmp_path / "forms" / ACC_A / "000000000726000001").write_text("x", encoding="utf-8")
    assert leg.readable(tmp_path, folder) is False
    p = leg.plan(
        [{"ratified_by": STEWARD, "source_ref": folder}],
        cache_dir=tmp_path,
        archives_base="https://www.sec.gov/Archives/edgar/data",
    )
    assert [w.url for w in p.wanted] == [
        f"https://www.sec.gov/Archives/edgar/data/7/000000000726000001/{ACC_A}.txt"
    ]


def test_the_night_is_bounded_and_the_rest_is_left_for_tomorrow(db, tmp_path):
    for ref in (REF_A, REF_B, REF_C):
        _shares(db, ref)
    client = _Client(tmp_path)
    block = leg.run(live=True, connect=connect, client=client, max_fetches=2)
    assert len(client.requests) == 2
    assert (block["wanted"], block["fetched"], block["left"], block["max_per_night"]) == (
        3,
        2,
        1,
        2,
    )
    # the next night fetches the one left, and only it
    nxt = _Client(tmp_path)
    block = leg.run(live=True, connect=connect, client=nxt, max_fetches=2)
    assert len(nxt.requests) == 1
    assert (block["wanted"], block["fetched"], block["left"]) == (1, 1, 0)


def test_a_reference_with_no_accession_is_counted_never_guessed(db, tmp_path):
    _shares(db, "https://investors.example.com/q2-report.pdf")
    _shares(db, "10-Q cover, June 2026")
    client = _Client(tmp_path)
    block = leg.run(live=True, connect=connect, client=client)
    assert client.requests == []
    assert (block["unparsed"], block["wanted"]) == (2, 0)


def test_a_failed_fetch_or_a_cut_off_body_is_counted_and_nothing_is_cached(db, tmp_path):
    _shares(db, REF_A)
    _shares(db, REF_B)
    client = _Client(
        tmp_path,
        {_url(ACC_A): RuntimeError("SEC is down"), _url(ACC_B): "<SEC-DOCUMENT>\n<DOCUMENT>\ncut"},
    )
    block = leg.run(live=True, connect=connect, client=client)
    assert (block["status"], block["fetched"], block["failed"]) == ("ok", 0, 2)
    assert any("SEC is down" in e for e in block["errors"])
    assert any(ACC_B in e and "SEC-DOCUMENT" in e for e in block["errors"])
    assert not (tmp_path / leg.submission_key(ACC_A)).exists()
    assert not (tmp_path / leg.submission_key(ACC_B)).exists()
    # both are asked for again the next night
    nxt = _Client(tmp_path)
    assert leg.run(live=True, connect=connect, client=nxt)["fetched"] == 2


def test_a_no_live_pass_reads_and_fetches_nothing(tmp_path):
    def _no_connection():
        raise AssertionError("a --no-live run opens no connection")

    block = leg.run(live=False, connect=_no_connection, client=_Client(tmp_path))
    assert block["status"] == leg.STATUS_NO_LIVE
    assert block["fetched"] == 0


def test_a_fault_is_an_error_block_never_a_raise(tmp_path):
    def _down():
        raise RuntimeError("database down")

    block = leg.run(live=True, connect=_down, client=_Client(tmp_path))
    assert block["status"] == leg.STATUS_ERROR
    assert "database down" in block["error"]


def _need(n: int) -> list[dict]:
    """``n`` steward-set share counts, each citing its own uncached filing (accessions 1..n)."""
    return [
        {
            "ratified_by": STEWARD,
            "source_ref": f"https://www.sec.gov/Archives/edgar/data/7/00000000072600{i:04d}/x.htm",
        }
        for i in range(1, n + 1)
    ]


def _acc(i: int) -> str:
    return f"0000000007-26-00{i:04d}"


def _no_db(monkeypatch, values: list[dict]) -> None:
    monkeypatch.setattr(leg, "shown_values", lambda conn, **k: values)


class _Conn:
    read_only = False

    def rollback(self):
        pass

    def close(self):
        pass


def test_a_clock_past_the_reserve_makes_no_request_and_records_the_stop(monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone

    from pipeline.vendor_share_evidence import RESERVE_S, STOP_NO_TIME

    _no_db(monkeypatch, _need(4))
    now = datetime(2026, 12, 15, 4, tzinfo=timezone.utc)
    monkeypatch.setattr(leg, "_now", lambda: now)
    started = now - timedelta(seconds=float(get_settings().cron_run_timeout_s) - RESERVE_S + 1)
    client = _Client(tmp_path)
    block = leg.run(live=True, connect=_Conn, client=client, pass_started_at=started)
    assert client.requests == []
    assert (block["stopped"], block["left"], block["fetched"]) == (STOP_NO_TIME, 4, 0)
    assert "stopped" in block["admin_line"]
    # with time left, the same night fetches all four
    fresh = _Client(tmp_path)
    leg.run(live=True, connect=_Conn, client=fresh, pass_started_at=now - timedelta(seconds=60))
    assert len(fresh.requests) == 4


def test_three_failed_fetches_in_a_row_stop_the_night(monkeypatch, tmp_path):
    _no_db(monkeypatch, _need(5))
    base = get_settings().sec_archives_base
    bodies = {
        f"{base}/7/{_acc(i).replace('-', '')}/{_acc(i)}.txt": RuntimeError("SEC is silent")
        for i in range(1, 6)
    }
    client = _Client(tmp_path, bodies)
    block = leg.run(live=True, connect=_Conn, client=client)
    assert len(client.requests) == 3
    assert (block["failed"], block["left"]) == (3, 2)
    assert block["stopped"] == "3 failed fetches in a row"
    assert block["failed_accessions"] == [_acc(1), _acc(2), _acc(3)]


def test_filings_that_failed_last_night_go_last(monkeypatch, tmp_path):
    """30 needs, the first 25 (by accession) failed on the previous pass: tonight fetches the other 5 first."""
    _no_db(monkeypatch, _need(30))
    client = _Client(tmp_path)
    prev = {"failed_accessions": [_acc(i) for i in range(1, 26)]}
    block = leg.run(live=True, connect=_Conn, client=client, previous_block=prev)
    first = [u.rsplit("/", 1)[-1].removesuffix(".txt") for u in client.requests[:5]]
    assert first == [_acc(i) for i in range(26, 31)]
    assert (block["fetched"], block["left"]) == (25, 5)


def test_a_body_too_large_for_the_audit_is_not_cached_nor_asked_again(monkeypatch, tmp_path):
    _no_db(monkeypatch, _need(1))
    monkeypatch.setattr(leg, "max_bytes", lambda: 10)
    client = _Client(tmp_path)
    block = leg.run(live=True, connect=_Conn, client=client)
    assert (block["too_large"], block["failed"], block["fetched"]) == (1, 0, 0)
    assert block["too_large_accessions"] == [_acc(1)]
    assert not (tmp_path / leg.submission_key(_acc(1))).exists()
    nxt = _Client(tmp_path)
    again = leg.run(live=True, connect=_Conn, client=nxt, previous_block=block)
    assert nxt.requests == []
    assert (again["too_large"], again["too_large_accessions"]) == (1, [_acc(1)])  # carried forward
