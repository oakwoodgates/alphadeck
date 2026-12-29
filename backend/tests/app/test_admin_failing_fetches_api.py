"""The Issues tab's Failing fetches card (``GET /admin/failing-fetches``), over records the REAL artifact writer
wrote into the conftest-redirected run home. DB-backed for the company list."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from db.session import DEFAULT_TENANT_ID
from pipeline.cron_run_log import write_cron_run_log
from pipeline.daily import ThesisRunResult
from pipeline.ingest_thesis import NameResult

_LEAK = "Client error '404 Not Found' for url 'https://vendor.example/OLD?token=hush'"
_CARD = "Generic private card"


def _security(db, ticker: str, cik: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, "2020-01-01"),
        )
    db.commit()
    return sid


def _write(run_dir, day: int, sid, *legs: str) -> None:
    at = datetime(2099, 1, day, 3, 30, tzinfo=timezone.utc)
    card = ThesisRunResult(thesis_id=uuid.UUID(int=1), name=_CARD)
    card.ingested = [
        NameResult(
            "OLD",
            sid,
            0,
            0,
            error="; ".join(f"{g}: {_LEAK}" for g in legs) or None,
            leg_errors=tuple((g, _LEAK) for g in legs),
        )
    ]
    write_cron_run_log(
        [card],
        asof=date(2099, 1, day),
        allow_live=True,
        started_at=at,
        finished_at=at.replace(minute=59),
        base_dir=run_dir,
    )


def test_no_run_yet_is_empty(client):
    body = client.get("/admin/failing-fetches").json()
    assert body["rows"] == [] and body["asof"] is None
    assert (body["passes_read"], body["records_read"], body["unreadable_runs"]) == (0, 0, 0)


def test_the_rows_carry_the_company_the_plain_fetch_and_no_raw_error_or_card(
    client, db, cron_runs_dir
):
    sid = _security(db, "AAA", "0000000101")
    _write(cron_runs_dir, 7, sid)
    _write(cron_runs_dir, 8, sid, "form4", "price")
    _write(cron_runs_dir, 9, sid, "form4")
    r = client.get("/admin/failing-fetches")
    assert r.status_code == 200, r.text
    assert "hush" not in r.text and "vendor.example" not in r.text and _CARD not in r.text
    assert r.json()["rows"] == [
        {
            "security_id": str(sid),
            "ticker": "AAA",
            "cik": "0000000101",
            "leg": "form4",
            "fetch": "insider filings",
            "passes": 2,
            "at_least": False,
            "since": "2099-01-08",
            "last_failed": "2099-01-09",
            "reason": "404 Not Found",
        }
    ]


def test_a_count_never_passes_the_twenty_records_read(client, db, cron_runs_dir):
    sid = _security(db, "AAA", "0000000101")
    for day in range(1, 23):
        _write(cron_runs_dir, day, sid, "price")
    body = client.get("/admin/failing-fetches").json()
    (row,) = body["rows"]
    assert (row["passes"], row["at_least"], body["records_read"]) == (20, True, 20)


def test_unreadable_records_are_counted_and_the_newest_ones_apart(client, db, cron_runs_dir):
    sid = _security(db, "AAA", "0000000101")
    _write(cron_runs_dir, 7, sid, "price")
    _write(cron_runs_dir, 9, sid, "price")
    (cron_runs_dir / "20990108T033000Z.json").write_text("{", encoding="utf-8")
    (cron_runs_dir / "20990110T033000Z.json").write_text("{", encoding="utf-8")
    body = client.get("/admin/failing-fetches").json()
    assert (body["unreadable_runs"], body["newer_unreadable"]) == (2, 1)
    assert (body["asof"], body["rows"][0]["passes"]) == ("2099-01-09", 2)


def test_only_unreadable_records_is_not_an_empty_answer(client, cron_runs_dir):
    cron_runs_dir.mkdir(parents=True, exist_ok=True)
    (cron_runs_dir / "20990108T033000Z.json").write_text("{", encoding="utf-8")
    body = client.get("/admin/failing-fetches").json()
    assert (body["passes_read"], body["unreadable_runs"], body["rows"]) == (0, 1, [])
