"""S31 RELEVANCE — which predecessor-link rows are loud and owed (``pipeline/successor_cik.py``), the steward's
"No link needed" (``repositories/predecessor_ack_repo.py``, migration 0234) and what pages.

The scan runs on the REAL measured UROY shapes (``tests/fixtures/edgar/successor_cik_2026_10.json``: the successor
0002143673 with its 8-K12B 2026-07-28 and accession 0001493152-26-034947, the old row 0001711570 beside it). Its
context is the real one (``succession_context`` of the recorded doc: no earlier periodic report, a complete
window, no exit), except where a test states a DIRECT-INPUT context to pin rule 2 or 3 (a placeholder 10-K or
Form 15 on placeholder accessions). Rule 1 is judged on the pass's ``asof`` around the 1461-day boundary.
"""

from __future__ import annotations

import time
import uuid
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest

from db.session import DEFAULT_TENANT_ID, connect
from ingest.edgar.submissions import edgar_tickers
from ingest.edgar.succession import (
    FilingRef,
    SuccessionContext,
    succession_context,
    succession_filings,
)
from pipeline.cron_run_log import list_run_logs, write_cron_run_log
from pipeline.daily import ThesisRunResult
from pipeline.ingest_thesis import NameResult
from pipeline.successor_cik import (
    carried_successors,
    keys_of,
    previous_successor_keys,
    report_lines,
    run_successor_scan,
)
from repositories import predecessor_ack_repo
from repositories.price_feed_repo import RepairConflict
from tests import successor_cik_fixtures as fx

T = DEFAULT_TENANT_ID
OLD = "0001711570"
NEW = "0002143673"
ACCN = "0001493152-26-034947"  # UROY successor's 8-K12B (the recorded doc)
FILED = date(2026, 7, 28)
DAYS = 1461
EDGE = FILED + timedelta(days=DAYS)  # the last asof on which the report is still inside the window
_AT = datetime(2026, 12, 2, 2, 30, tzinfo=timezone.utc)

# direct-input evidence (placeholders) for rules 2 and 3
_TEN_K = FilingRef("10-K", date(2026, 3, 1), "0000000001-26-000001")
_FORM_15 = FilingRef("15-12B", date(2026, 8, 3), "0000000001-26-000002")


def _row(db, ticker: str, cik: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, T, ticker, cik, "Uranium Royalty Corp.", "2026-01-01"),
        )
    db.commit()
    return sid


def _context(**over) -> SuccessionContext:
    """The real context of the recorded doc, with any field replaced by a direct input."""
    real = succession_context(fx.successor_doc("UROY"))
    assert real is not None
    return SuccessionContext(**{**real.__dict__, **over})


def _results(sid: uuid.UUID, ctx: SuccessionContext | None = None) -> list[ThesisRunResult]:
    doc = fx.successor_doc("UROY")
    return [
        ThesisRunResult(
            thesis_id=uuid.UUID(int=7),
            name="T1",
            recorded=False,
            ingested=[
                NameResult(
                    "UROY",
                    sid,
                    0,
                    0,
                    edgar_tickers=edgar_tickers(doc),
                    succession_filings=succession_filings(doc),
                    succession_context=ctx if ctx is not None else succession_context(doc),
                )
            ],
        )
    ]


def _scan(results, *, asof: date | None = EDGE, previous=lambda: None, days: int | None = DAYS):
    return run_successor_scan(
        results=results,
        allow_live=True,
        connect=connect,
        previous=previous,
        clock=time.perf_counter,
        live_client=fx.FixtureEdgar(fx.network_docs("UROY")),
        cache_client=fx.FixtureEdgar(fx.cache_docs("UROY")),
        asof=asof,
        relevance_days=days,
    )


def _write(results, scan, base_dir, *, asof: date, at: datetime = _AT) -> None:
    write_cron_run_log(
        results,
        asof=asof,
        allow_live=True,
        started_at=at,
        finished_at=at + timedelta(minutes=40),
        base_dir=base_dir,
        successor=scan,
    )


def _acks(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM predecessor_link_ack")
        return cur.fetchone()["n"]


# --- rule 1: the time limit, at and around its boundary ---------------------------------------------------


def test_rule1_the_boundary_day_stays_LOUD_and_the_day_after_is_quiet(db):
    sid = _row(db, "UROY", NEW)
    results = _results(sid)

    at_edge = _scan(results, asof=EDGE)
    (row,) = at_edge.links
    assert row.relevant and row.quiet_reason is None and row.owed
    assert at_edge.new_links == at_edge.links

    after = _scan(results, asof=EDGE + timedelta(days=1))
    (row,) = after.links
    assert not row.relevant and row.quiet_reason == "stale_report" and not row.owed
    assert row.to_json()["relevance_days"] == DAYS
    assert after.new_links == () and after.new_labels == ()  # a quiet row never pages
    assert report_lines(after) == [
        "1 successor issuer(s) need no predecessor link now (1 report older than the relevance window): "
        "quiet on the Admin page"
    ]


def test_rule1_is_judged_on_the_PASSs_asof_and_zero_days_or_no_asof_keeps_every_row_loud(db):
    sid = _row(db, "UROY", NEW)
    results = _results(sid)
    assert _scan(results, asof=date(2035, 1, 1), days=0).links[0].owed
    assert _scan(results, asof=None).links[0].owed


def test_rule1_reads_the_setting_by_default(db, monkeypatch):
    from domain.settings import get_settings

    sid = _row(db, "UROY", NEW)
    monkeypatch.setenv("ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS", "10")
    get_settings.cache_clear()
    try:
        (row,) = _scan(_results(sid), asof=FILED + timedelta(days=11), days=None).links
    finally:
        monkeypatch.delenv("ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS")
        get_settings.cache_clear()
    assert row.quiet_reason == "stale_report" and row.relevance_days == 10


# --- rule 2: history already on the member's own CIK ------------------------------------------------------


def test_rule2_a_periodic_report_before_the_succession_quiets_the_row_with_its_evidence(db):
    sid = _row(db, "UROY", NEW)
    scan = _scan(_results(sid, _context(own_history=_TEN_K)))
    (row,) = scan.links
    assert row.quiet_reason == "own_history" and not row.owed and scan.new_links == ()
    assert row.to_json()["own_history"] == _TEN_K.to_json()
    assert "1 history already on the company's own SEC number" in report_lines(scan)[0]


def test_rule2_the_real_doc_has_no_earlier_report_so_the_row_stays_loud(db):
    sid = _row(db, "UROY", NEW)
    (row,) = _scan(_results(sid)).links
    assert row.own_history is None and not row.history_window_short and row.owed


def test_rule2_a_window_too_short_to_tell_stays_LOUD_and_says_so(db):
    sid = _row(db, "UROY", NEW)
    (row,) = _scan(_results(sid, _context(window_reaches=False))).links
    assert row.history_window_short and row.quiet_reason is None and row.owed
    assert row.to_json()["history_window_short"] is True


def test_a_member_with_no_context_read_stays_loud(db):
    """An older ingest (or a failed read) carries no context: never quiet by rule 2."""
    sid = _row(db, "UROY", NEW)
    results = _results(sid)
    object.__setattr__(results[0].ingested[0], "succession_context", None)
    (row,) = _scan(results).links
    assert row.context is None and row.owed and not row.history_window_short


# --- rule 3: the wrong direction ----------------------------------------------------------------------------


def test_rule3_a_Form_15_after_the_report_is_LOUD_with_its_own_label_and_no_recommendation(db):
    sid = _row(db, "UROY", NEW)
    _row(db, "UROY", OLD)  # a qualifying sibling: it would be recommended in the right direction
    scan = _scan(_results(sid, _context(exit_filing=_FORM_15, own_history=_TEN_K)))
    (row,) = scan.links
    assert row.wrong_direction and row.recommended is None
    assert row.quiet_reason is None and row.owed  # rule 2 never quiets a wrong-direction row
    assert row.label == (
        "UROY: its own CIK filed 15-12B 2026-08-03 after its succession report (8-K12B 2026-07-28), so it "
        "looks like the predecessor; move it to its successor"
    )
    assert scan.new_labels == (row.label,)
    assert row.to_json()["exit_filing"] == _FORM_15.to_json()


def test_rule3_overrides_rule1_an_old_wrong_direction_row_stays_loud(db):
    sid = _row(db, "UROY", NEW)
    (row,) = _scan(
        _results(sid, _context(exit_filing=_FORM_15)), asof=EDGE + timedelta(days=400)
    ).links
    assert not row.relevant and row.wrong_direction and row.owed


# --- rule 3's stand-down: the CIK kept reporting after its newest exit form (operator decision 2026-12-09) ----
#
# Direct-input contexts: the exit form above plus a placeholder 10-Q filed after it (``reporting_after_exit`` is
# what ``succession_context`` sets when the doc also lists a ticker; its own tests are in
# ``tests/ingest/test_succession_context.py``).

_LATER_10Q = FilingRef("10-Q", date(2026, 8, 14), "0000000001-26-000003")


def _carried_on(**over) -> SuccessionContext:
    return _context(
        exit_filing=_FORM_15, latest_exit=_FORM_15, reporting_after_exit=_LATER_10Q, **over
    )


def test_rule3_stood_down_with_own_history_is_quiet_by_rule2_and_keeps_its_exit_evidence(db):
    sid = _row(db, "UROY", NEW)
    _row(db, "UROY", OLD)
    scan = _scan(_results(sid, _carried_on(own_history=_TEN_K)))
    (row,) = scan.links
    assert not row.wrong_direction and row.quiet_reason == "own_history" and not row.owed
    assert scan.new_links == ()
    j = row.to_json()
    assert j["wrong_direction"] is False
    assert j["exit_filing"] == _FORM_15.to_json() and j["latest_exit_filing"] == _FORM_15.to_json()
    assert j["reporting_after_exit"] == _LATER_10Q.to_json()
    assert row.recommended == OLD  # still linkable from the quiet fold, as any quiet row


def test_rule3_stood_down_with_no_history_is_OWED_with_the_link_recommendation_inside_the_limit(db):
    sid = _row(db, "UROY", NEW)
    _row(db, "UROY", OLD)
    scan = _scan(_results(sid, _carried_on()))
    (row,) = scan.links
    assert not row.wrong_direction and row.quiet_reason is None and row.owed
    assert row.recommended == OLD
    assert row.label == "UROY: successor issuer (8-K12B 2026-07-28), link predecessor CIK " + OLD


def test_rule3_stood_down_past_the_time_limit_is_quiet_by_rule1(db):
    sid = _row(db, "UROY", NEW)
    (row,) = _scan(_results(sid, _carried_on()), asof=EDGE + timedelta(days=1)).links
    assert not row.wrong_direction and row.quiet_reason == "stale_report" and not row.owed


def test_rule3_an_exit_form_with_no_report_after_it_still_overrides_rule1(db):
    sid = _row(db, "UROY", NEW)
    (row,) = _scan(
        _results(sid, _context(exit_filing=_FORM_15, latest_exit=_FORM_15)),
        asof=EDGE + timedelta(days=400),
    ).links
    assert row.wrong_direction and row.owed and row.recommended is None
    assert row.to_json()["reporting_after_exit"] is None


# --- the steward's "No link needed" ------------------------------------------------------------------------


def test_ack_quiets_the_row_revoke_makes_it_loud_and_the_table_only_grows(db):
    sid = _row(db, "UROY", NEW)
    results = _results(sid)
    ack, created = predecessor_ack_repo.acknowledge(
        db, sid, member_cik=NEW, accession=ACCN, reason="kept its CIK", actor="s@test.invalid"
    )
    db.commit()
    assert created and _acks(db) == 1

    again, created = predecessor_ack_repo.acknowledge(
        db, sid, member_cik=NEW, accession=ACCN, reason="a second click", actor="s@test.invalid"
    )
    db.commit()
    assert not created and again.id == ack.id and _acks(db) == 1  # idempotent: counted on the table

    quiet = _scan(results)
    (row,) = quiet.links
    assert row.acknowledged and row.quiet_reason is None and not row.owed and quiet.new_links == ()
    assert "1 marked no link needed" in report_lines(quiet)[0]

    predecessor_ack_repo.revoke(db, ack.id, actor="s@test.invalid")
    db.commit()
    assert _acks(db) == 2  # the revoke appends; nothing is deleted
    with pytest.raises(RepairConflict):
        predecessor_ack_repo.revoke(db, ack.id, actor="s@test.invalid")
    db.rollback()
    loud = _scan(results)
    assert loud.links[0].owed and loud.new_links == loud.links


def test_a_NEW_succession_accession_reopens_an_acknowledged_row(db):
    sid = _row(db, "UROY", NEW)
    predecessor_ack_repo.acknowledge(
        db,
        sid,
        member_cik=NEW,
        accession="0000000001-25-000009",
        reason="old report",
        actor="s@x.invalid",
    )
    db.commit()
    (row,) = _scan(_results(sid)).links
    assert not row.acknowledged and row.owed  # the ack names another accession


def test_an_ack_refuses_when_the_master_moved_since_the_pass(db):
    sid = _row(db, "UROY", NEW)
    with pytest.raises(RepairConflict):
        predecessor_ack_repo.acknowledge(
            db, sid, member_cik=OLD, accession=ACCN, reason="r", actor="s@test.invalid"
        )
    db.rollback()
    with pytest.raises(ValueError):
        predecessor_ack_repo.acknowledge(
            db, sid, member_cik=NEW, accession=ACCN, reason="  ", actor="s@test.invalid"
        )
    db.rollback()
    assert _acks(db) == 0


# --- paging: a quiet row never pages, and turning quiet never re-pages -----------------------------------


def test_a_row_that_turns_QUIET_does_not_page_and_one_written_quiet_pages_when_it_turns_loud(
    db, tmp_path
):
    sid = _row(db, "UROY", NEW)
    results = _results(sid)

    def _previous():
        return previous_successor_keys(base_dir=tmp_path)

    first = _scan(results, asof=EDGE, previous=_previous)
    assert [r.security_id for r in first.new_links] == [sid]
    _write(results, first, tmp_path, asof=EDGE)

    quiet = _scan(results, asof=EDGE + timedelta(days=1), previous=_previous)
    assert (
        quiet.new_links == () and quiet.links[0].key == first.links[0].key
    )  # the key never changes
    _write(results, quiet, tmp_path, asof=EDGE + timedelta(days=1), at=_AT + timedelta(days=1))
    newest = list_run_logs(base_dir=tmp_path)[0]
    assert keys_of(newest) == set()  # written quiet: not "already told"
    inv = carried_successors(list_run_logs(base_dir=tmp_path))
    assert inv is not None and inv.link_source_of(sid) is not None  # still listed for the panel

    # the same row loud again (a wider window): it is news, and pages once
    back = _scan(results, asof=EDGE + timedelta(days=1), previous=_previous, days=DAYS + 5)
    assert [r.security_id for r in back.new_links] == [sid]


def test_an_artifact_before_the_relevance_rules_counts_its_rows_as_told(db, tmp_path):
    """Deploy night: yesterday's rows carry no ``owed``; today's loud rows must not re-page."""
    sid = _row(db, "UROY", NEW)
    results = _results(sid)
    first = _scan(results)
    _write(results, first, tmp_path, asof=EDGE)
    import json

    (path,) = [p for p in tmp_path.rglob("*.json")]
    doc = json.loads(path.read_text(encoding="utf-8"))
    for r in doc["successor_cik"]["links"]:
        for k in ("owed", "quiet_reason", "relevant", "acknowledged"):
            r.pop(k, None)
    path.write_text(json.dumps(doc), encoding="utf-8")

    second = _scan(results, previous=lambda: previous_successor_keys(base_dir=tmp_path))
    assert second.new_links == () and second.known_links == 1


# --- the migration: append-only, one revoke per acknowledgment -------------------------------------------


def _insert(db, sid, **over):
    row = {
        "tenant_id": T,
        "security_id": sid,
        "action": "acknowledge",
        "member_cik": NEW,
        "succession_accession": ACCN,
        "reason": "r",
        "basis": "steward:no-predecessor",
        "actor": "s@test.invalid",
        "revokes": None,
        **over,
    }
    with db.cursor() as cur:
        cur.execute(
            f"INSERT INTO predecessor_link_ack ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))}) "
            "RETURNING id",  # noqa: S608 — fixed column names
            tuple(row.values()),
        )
        return cur.fetchone()["id"]


def test_the_table_refuses_an_update_a_second_revoke_and_a_revoke_of_another_row(db):
    sid = _row(db, "UROY", NEW)
    ack = _insert(db, sid)
    db.commit()
    with pytest.raises(psycopg.Error):
        with db.cursor() as cur:
            cur.execute("UPDATE predecessor_link_ack SET reason = 'x' WHERE id = %s", (ack,))
    db.rollback()
    rev = _insert(db, sid, action="revoke", revokes=ack)
    db.commit()
    with pytest.raises(psycopg.Error):
        _insert(db, sid, action="revoke", revokes=ack)  # one revoke per acknowledgment
    db.rollback()
    with pytest.raises(psycopg.Error):
        _insert(db, sid, action="revoke", revokes=rev)  # never a revoke of a revoke
    db.rollback()
    other = _insert(db, sid, succession_accession="0000000001-26-000003")
    db.commit()
    with pytest.raises(psycopg.Error):
        _insert(db, sid, action="revoke", revokes=other)  # a revoke must name the same row
    db.rollback()
    with pytest.raises(psycopg.Error):
        _insert(db, sid, reason="x" * 501)
    db.rollback()
    assert _acks(db) == 3
