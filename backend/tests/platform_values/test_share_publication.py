"""S13 end to end, from a real filing: a share count the steward approves or fixes counts on history views from its
filing's SEC acceptance when a filing on file states that count on that date, else from the save, and is NEVER
visible on the public clock before that instant (invariant #1).

CEG's Q3 10-Q (``tests/share_publication_cache.py``) tags 351,608,504 as of 2026-10-31 while companyfacts still ends
at the Q2 row, so only the cited filing's own cover can date it (basis B). The extractor reads it through a fake
client serving the same files; the machine writer and the steward read the cache on disk. The acceptance is the end
of the filing date in ET (2026-11-09; the fixtures carry no listed time).

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). Each steward action commits on its own,
so every seed is committed first.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from db.bitemporal import as_of
from domain.config import ExtractorConfig
from domain.extraction import ExtractionResult
from domain.scopes import DATA_TENANT_ID
from ingest.edgar import extract as ex
from ingest.edgar.acceptance import filing_date_bound
from platform_values import steward
from platform_values.machine import record_extraction
from repositories import platform_value_repo as repo
from tests import share_publication_cache as fx

STEWARD = "steward@example.test"
CEG = fx.FILINGS["CEG"]
SHARES, AS_OF = fx.CEG_Q3
ACCEPTED = filing_date_bound(date(2026, 11, 9))
# W1-1's FLAG-only reading (the A1 dial off), so the count waits for the steward as a flagged candidate
FLAG_ONLY = ExtractorConfig(cover_eps_tolerance=None)


class _Client:
    """Serves CEG's real companyfacts, a one-filing submissions index and the cut-down 10-Q."""

    def get_json(self, url: str, cache_key: str, **_: Any) -> dict:
        if cache_key.startswith("companyfacts/"):
            return fx.companyfacts("CEG")
        if cache_key.startswith("submissions/"):
            return {
                "filings": {
                    "recent": {
                        "form": ["10-Q"],
                        "accessionNumber": [CEG.accession],
                        "primaryDocument": [CEG.document],
                        "filingDate": [CEG.filed],
                        "reportDate": [CEG.period],
                        "acceptanceDateTime": [""],
                    }
                }
            }
        raise AssertionError(f"unexpected JSON read {cache_key}")

    def get_text(self, url: str, cache_key: str, **_: Any) -> str:
        assert cache_key == f"forms/{CEG.accession}/{CEG.document}"
        return fx.raw("CEG")


def _company(db) -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, "CEGX", "CEG test", f"{CEG.cik:010d}", date(2026, 1, 1)),
        )
    db.commit()
    return sid


def _extract(db, sid: UUID, cache) -> UUID:
    """The real extractor's CEG candidate, written by the machine writer with the cache on disk."""
    facts = ex.extract_for_security(_Client(), CEG.cik, values_only=True, cfg=FLAG_ONLY)  # type: ignore[arg-type]
    shares = [f for f in facts if f.fact_type == "shares_outstanding"]
    assert [(f.value, f.event_date, f.flags) for f in shares] == [
        (SHARES, AS_OF, ["companyfacts-behind"])
    ]
    out = record_extraction(
        db, sid, ExtractionResult(facts=shares), wait_s=0, cache_dir=cache, cik=CEG.cik
    )
    cid = out["shares_outstanding"].candidate_id
    assert cid is not None
    return cid


def _versions(db, sid: UUID) -> list[dict]:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            "SELECT * FROM fact_shares_outstanding WHERE security_id = %s ORDER BY recorded_at, id",
            (sid,),
        )
        rows = list(cur.fetchall())
    db.rollback()
    return rows


def _public(db, sid: UUID, known_at) -> list[dict]:
    rows = as_of(
        db,
        "fact_shares_outstanding",
        security_id=sid,
        asof=date(2026, 11, 20),
        known_at=known_at,
        tenant_id=DATA_TENANT_ID,
        clock="public",
    )
    db.rollback()
    return rows


def _visible_from(db, sid: UUID, instant) -> None:
    """Not on the public clock one second before ``instant``; read at it, counted from it."""
    assert _public(db, sid, instant - timedelta(seconds=1)) == []
    (row,) = _public(db, sid, instant)
    assert float(row["shares"]) == SHARES and row["recorded_at"] == instant


def test_a_flag_candidate_carries_its_filing_and_approve_writes_it(db, tmp_path):
    """M7 at the source: the FLAG candidate stores the cited filing's accession and acceptance, as an AUTO value
    does; approve copies them, and the value is never visible before that acceptance."""
    cache = fx.build(tmp_path, "CEG")
    sid = _company(db)
    cid = _extract(db, sid, cache)
    cand = repo.candidate(db, cid)
    db.rollback()
    assert (cand["filing_accession"], cand["filing_accepted"]) == (CEG.accession, ACCEPTED)

    out = steward.approve(
        db,
        cid,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    (v,) = _versions(db, sid)
    assert v["id"] == out.fact_id
    assert (v["filing_accession"], v["filing_accepted"]) == (CEG.accession, ACCEPTED)
    assert (
        v["recorded_at"] > ACCEPTED
    )  # approved after the filing: it counts from the filing, not the click
    _visible_from(db, sid, ACCEPTED)


def test_approve_looks_up_the_filing_for_a_candidate_stored_without_one(db, tmp_path):
    """A candidate queued before S13 (no filing stored, as the old writer left it): approve finds the filing then."""
    cache = fx.build(tmp_path, "CEG")
    sid = _company(db)
    cid = repo.append_candidate(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        outcome="flag",
        flags=["companyfacts-behind"],
        source="10-q-cover",
        source_ref=CEG.url,
        event_date=AS_OF,
        shares=SHARES,
    )
    db.commit()
    steward.approve(
        db,
        cid,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    (v,) = _versions(db, sid)
    assert (v["filing_accession"], v["filing_accepted"]) == (CEG.accession, ACCEPTED)
    _visible_from(db, sid, ACCEPTED)


def test_a_fix_keeping_the_candidates_count_and_date_inherits_its_filing(db, tmp_path):
    """The candidate's stored filing carries the statement; with an empty cache nothing could be looked up, so the
    acceptance on the fact can only be the candidate's."""
    cache = fx.build(tmp_path / "full", "CEG")
    sid = _company(db)
    cid = _extract(db, sid, cache)
    empty = tmp_path / "empty"
    empty.mkdir()
    steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": SHARES},
        source_ref=CEG.url,
        event_date=AS_OF,
        by=STEWARD,
        candidate_id=cid,
        cache_dir=empty,
        note="test: the filing cover states this count; vendor agrees",
    )
    (v,) = _versions(db, sid)
    assert (v["filing_accession"], v["filing_accepted"]) == (CEG.accession, ACCEPTED)
    _visible_from(db, sid, ACCEPTED)


def test_a_fix_changing_the_ads_reading_never_inherits_the_candidates_filing(db, tmp_path):
    """W4: the same count on the same date with another ADS reading is another statement than the one the candidate's
    filing was found to carry. With an empty cache nothing else could date it, so it counts from the save.
    """
    cache = fx.build(tmp_path / "full", "CEG")
    sid = _company(db)
    cid = _extract(db, sid, cache)
    empty = tmp_path / "empty"
    empty.mkdir()
    steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": SHARES, "ads_ratio": 0.1, "ads_ratio_status": "known"},
        source_ref=CEG.url,
        event_date=AS_OF,
        by=STEWARD,
        candidate_id=cid,
        cache_dir=empty,
        note="test: the filing cover states this count; vendor agrees",
    )
    (v,) = _versions(db, sid)
    assert (v["filing_accession"], v["filing_accepted"]) == (None, None)


def _basis_rows(db, sid: UUID, known_at) -> list:
    return [r["count_basis_date"] for r in _public(db, sid, known_at)]


def test_a_basis_only_fix_on_a_count_on_file_counts_from_its_own_save(db, tmp_path):
    """Invariant #1, 0229: the approved count counts from its filing. A later Fix that keeps the count and date and
    sets only the share basis states something that filing never did: even with the filing in the cache (whose
    cover still matches the count and date), it takes no acceptance and counts from its own save. A view before
    that save still reads the approved version, basis unset; at it, the Fix."""
    cache = fx.build(tmp_path, "CEG")
    sid = _company(db)
    cid = _extract(db, sid, cache)
    steward.approve(
        db,
        cid,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": SHARES, "count_basis_date": AS_OF},
        source_ref=CEG.url,
        event_date=AS_OF,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    first, fix = _versions(db, sid)
    assert (first["filing_accession"], first["filing_accepted"]) == (CEG.accession, ACCEPTED)
    assert (fix["filing_accession"], fix["filing_accepted"]) == (None, None)
    assert fix["count_basis_date"] == AS_OF
    assert _basis_rows(db, sid, ACCEPTED) == [None]
    assert _basis_rows(db, sid, fix["recorded_at"] - timedelta(seconds=1)) == [None]
    assert _basis_rows(db, sid, fix["recorded_at"]) == [AS_OF]


def test_a_ratio_only_fix_on_a_count_on_file_counts_from_its_own_save(db, tmp_path):
    """The same rule for the ADS fields (the hole predates 0229): the cache's filing matches the count and date,
    but not the new ratio, so the Fix counts from its save."""
    cache = fx.build(tmp_path, "CEG")
    sid = _company(db)
    cid = _extract(db, sid, cache)
    steward.approve(
        db,
        cid,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    steward.correct(
        db,
        sid,
        "shares_outstanding",
        {
            "shares": SHARES,
            "ads_ratio": 2,
            "ads_ratio_status": "known",
            "ads_ratio_read_on": date(2026, 11, 9),
        },
        source_ref=CEG.url,
        event_date=AS_OF,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    _first, fix = _versions(db, sid)
    assert (fix["filing_accession"], fix["filing_accepted"]) == (None, None)
    rows = _public(db, sid, fix["recorded_at"] - timedelta(seconds=1))
    assert [r["ads_ratio"] for r in rows] == [None]
    assert [r["ads_ratio"] for r in _public(db, sid, fix["recorded_at"])] == [2]


def test_a_first_write_with_a_basis_keeps_the_filings_acceptance(db, tmp_path):
    """No version of this count and date is on file: the Fix is the first statement of it, and the cited filing's
    cover states the count on the date, so it counts from that filing as before."""
    cache = fx.build(tmp_path, "CEG")
    sid = _company(db)
    steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": SHARES, "count_basis_date": AS_OF},
        source_ref=CEG.url,
        event_date=AS_OF,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    (v,) = _versions(db, sid)
    assert (v["filing_accession"], v["filing_accepted"]) == (CEG.accession, ACCEPTED)
    _visible_from(db, sid, ACCEPTED)


@pytest.mark.parametrize(
    ("values", "kept"),
    [
        (
            {"ads_ratio": 2, "ads_ratio_status": "known", "ads_ratio_read_on": date(2026, 11, 9)},
            True,
        ),
        (
            {"ads_ratio": 2, "ads_ratio_status": "known", "ads_ratio_read_on": date(2026, 11, 20)},
            False,
        ),
        # no read day: read from the filing it cites, which IS the one found (round 2)
        ({"ads_ratio": 2, "ads_ratio_status": "known"}, True),
        ({"count_basis_date": date(2026, 11, 10)}, False),
        (
            {
                "ads_ratio": 2,
                "ads_ratio_status": "known",
                "ads_ratio_read_on": date(2026, 11, 9),
                "ads_ratio_changes_on": date(2026, 11, 16),
            },
            True,  # a filing states a change ahead: the read is what counts (round 2)
        ),
    ],
    ids=["read-on-filing-day", "read-later", "known-no-read-day", "basis-later", "future-change"],
)
def test_a_first_write_keeps_the_found_acceptance_only_when_its_dates_are_on_or_before_it(
    db, tmp_path, values, kept
):
    """Invariant #1 on a FIRST write: the cache's filing (accepted at the end of 2026-11-09, the bound stored when
    only the filing date is known) states the count on its date, so it is found by count and date. A version read
    after that filing (the ratio read on a later filing, a later basis) cannot be shown to be that filing's
    statement: it takes no acceptance and counts from its save, so a history view before the save never reads a
    ratio that was not public yet. A stated future ratio change, and a known ratio with no read day citing the very
    filing found, keep it. The ADS values here are test values on CEG's real count (a direct-input
    contract: no real instance of this shape is on file)."""
    cache = fx.build(tmp_path, "CEG")
    sid = _company(db)
    steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": SHARES, **values},
        source_ref=CEG.url,
        event_date=AS_OF,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    (v,) = _versions(db, sid)
    if kept:
        assert (v["filing_accession"], v["filing_accepted"]) == (CEG.accession, ACCEPTED)
        _visible_from(db, sid, ACCEPTED)
    else:
        assert (v["filing_accession"], v["filing_accepted"]) == (None, None)
        assert _public(db, sid, v["recorded_at"] - timedelta(seconds=1)) == []


def test_approve_after_an_undone_fix_keeps_the_candidates_acceptance(db, tmp_path):
    """WB#1: a Fix that closed the candidate with another ADS reading, then undone (set aside, invisible to every
    read): approving the reopened candidate states exactly what its filing carries and keeps that acceptance.
    """
    cache = fx.build(tmp_path, "CEG")
    sid = _company(db)
    cid = _extract(db, sid, cache)
    fixed = steward.correct(
        db,
        sid,
        "shares_outstanding",
        {
            "shares": SHARES,
            "ads_ratio": 2,
            "ads_ratio_status": "known",
            "ads_ratio_read_on": date(2026, 11, 9),
        },
        source_ref=CEG.url,
        event_date=AS_OF,
        by=STEWARD,
        candidate_id=cid,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    steward.undo(db, fixed.decision_id, by=STEWARD)
    out = steward.approve(
        db,
        cid,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    v = next(r for r in _versions(db, sid) if r["id"] == out.fact_id)
    assert (v["filing_accession"], v["filing_accepted"]) == (CEG.accession, ACCEPTED)


def test_a_fix_with_another_count_counts_from_the_save(db, tmp_path):
    """A derived count no filing states (here the cover less 8,504 shares) never inherits the candidate's filing and
    finds none on file: it counts from when it was saved, never earlier."""
    cache = fx.build(tmp_path, "CEG")
    sid = _company(db)
    cid = _extract(db, sid, cache)
    steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": SHARES - 8_504},
        source_ref=CEG.url,
        event_date=AS_OF,
        by=STEWARD,
        candidate_id=cid,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    (v,) = _versions(db, sid)
    assert (v["filing_accession"], v["filing_accepted"]) == (None, None)
    assert _public(db, sid, v["recorded_at"] - timedelta(seconds=1)) == []
    (row,) = _public(db, sid, v["recorded_at"])
    assert float(row["shares"]) == SHARES - 8_504


def test_a_fix_citing_a_filing_whose_cover_states_it_counts_from_that_filing(db, tmp_path):
    """No candidate: the steward's own Fix, citing the 10-Q. Its cover states the count on the date, so the fix
    counts from that filing; the same fix dated a day off finds nothing and counts from the save."""
    cache = fx.build(tmp_path, "CEG")
    sid = _company(db)
    steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": SHARES},
        source_ref=CEG.url,
        event_date=AS_OF,
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    (v,) = _versions(db, sid)
    assert (v["filing_accession"], v["filing_accepted"]) == (CEG.accession, ACCEPTED)
    _visible_from(db, sid, ACCEPTED)

    other = _company(db)
    steward.correct(
        db,
        other,
        "shares_outstanding",
        {"shares": SHARES},
        source_ref=CEG.url,
        event_date=AS_OF - timedelta(days=1),
        by=STEWARD,
        cache_dir=cache,
        note="test: the filing cover states this count; vendor agrees",
    )
    (w,) = _versions(db, other)
    assert (w["filing_accession"], w["filing_accepted"]) == (None, None)


def _count(db) -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_shares_outstanding")
        n = cur.fetchone()["n"]
    db.rollback()
    return n


def test_the_report_lists_the_steward_counts_a_filing_now_dates_and_writes_nothing(db, tmp_path):
    """``pipeline.share_publication_report``: a fix saved while the cache could not date it is listed with the
    cited filing; a derived fix is listed ``none``; an undone fix is not listed; nothing is written.
    """
    from pipeline import share_publication_report as rpt

    cache = fx.build(tmp_path / "full", "CEG")
    empty = tmp_path / "empty"
    empty.mkdir()

    def fix(sid: UUID, shares: float, cache_dir) -> UUID:
        out = steward.correct(
            db,
            sid,
            "shares_outstanding",
            {"shares": shares},
            source_ref=CEG.url,
            event_date=AS_OF,
            by=STEWARD,
            cache_dir=cache_dir,
            note="test: the filing cover states this count; vendor agrees",
        )
        return out.decision_id

    dated, derived, undone = _company(db), _company(db), _company(db)
    fix(dated, SHARES, empty)  # saved before the cache could date it
    fix(derived, SHARES - 8_504, cache)
    steward.undo(db, fix(undone, SHARES, empty), by=STEWARD)

    before = _count(db)
    rows = {r.security_id: r for r in rpt.scan(db, cache)}
    db.rollback()
    assert _count(db) == before

    assert str(undone) not in rows
    d = rows[str(dated)]
    assert (d.basis, d.accession, d.accepted, d.action) == (
        "cited-cover",
        CEG.accession,
        ACCEPTED,
        "correct",
    )
    assert d.days_earlier is not None and d.days_earlier >= 0
    assert (rows[str(derived)].basis, rows[str(derived)].accession) == ("none", None)
