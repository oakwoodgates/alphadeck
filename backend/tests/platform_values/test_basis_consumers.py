"""Every consumer of a planned share-count reading sees the basis the machine would store (``machine.settle``), and
the audit's steward check reads the 0229 fields it compares (round 2 of the share-basis review).

Shapes from real filings, with test counts (the rules read only the dates): a filing that says the split "effected on
August 17, 2026" (a Monday) with the split listed 2026-08-20 (a Thursday). The fake extractor is a direct-input
contract: no real 20-F of this shape is in the fixtures.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from db.session import connect
from domain.extraction import ExtractedFact, ExtractionResult, Tier
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from domain.splits import ListedSplit
from platform_values import audit as au
from platform_values import machine, steward
from platform_values import verify as v
from platform_values.steward import _read_by

STEWARD = "steward@example.test"
TODAY = date(2026, 11, 27)
COUNTED = date(2026, 6, 30)
LEGAL, LISTED = date(2026, 8, 17), date(2026, 8, 20)
CIK = 9100001
ACC = "0009100001-26-000001"
REF = f"{get_settings().sec_archives_base}/{CIK}/{ACC.replace('-', '')}/x-20f.htm"


def _fact(**kw) -> ExtractedFact:
    cols = dict(
        fact_type="shares_outstanding",
        tier=Tier.FLAG,
        source="annual-cover",
        source_ref=REF,
        event_date=COUNTED,
        value=30_000_000.0,
        note="Annual cover count.",
        flags=["annual-cover", "statements-agree"],
    )
    cols.update(kw)
    return ExtractedFact(**cols)


def _split(day: date, status: str = "confirmed") -> ListedSplit:
    return ListedSplit(
        key_date=day,
        effective_date=day,
        ratio_from=Decimal(10),
        ratio_to=Decimal(1),
        status=status,
    )


def _plan(fact: ExtractedFact, splits=None) -> machine._Planned:
    return machine.plan(
        ExtractionResult(facts=[fact]), "shares_outstanding", today=TODAY, splits=splits
    )


# --- 1. the audit's reading carries the basis and the read day ---------------------------------------------------


def _steward_row(**cols) -> dict:
    return {"shares": 30_000_000, "valid_from": COUNTED, "source_ref": REF, **cols}


KNOWN = {"ads_ratio": 20, "ads_shares_per_ads": Decimal(20), "ads_ratio_status": "known"}


@pytest.mark.parametrize(
    ("reading", "stored", "cls"),
    [
        ({"count_basis_date": LISTED}, {"count_basis_date": LISTED}, au.CONFIRMED),
        ({}, {}, au.CONFIRMED),
        ({"count_basis_date": LISTED}, {}, au.DIFFERS),
        ({}, {"count_basis_date": LISTED}, au.DIFFERS),
        (
            {**KNOWN, "ads_ratio_read_on": date(2026, 9, 30)},
            {**KNOWN, "ads_ratio_read_on": date(2026, 9, 30)},
            au.CONFIRMED,
        ),
        ({**KNOWN}, {**KNOWN}, au.CONFIRMED),
        (
            {**KNOWN, "ads_ratio_read_on": date(2026, 9, 30)},
            {**KNOWN},
            au.CONFIRMED,
        ),  # a value saved with no read day is not judged on it
        ({**KNOWN}, {**KNOWN, "ads_ratio_read_on": date(2026, 9, 30)}, au.DIFFERS),
        (
            {**KNOWN, "ads_ratio_read_on": date(2026, 4, 30)},
            {**KNOWN, "ads_ratio_read_on": date(2026, 9, 30)},
            au.DIFFERS,
        ),
    ],
    ids=[
        "basis-equal",
        "basis-absent-both",
        "basis-reading-only",
        "basis-steward-only",
        "read-day-equal",
        "read-day-absent-both",
        "read-day-reading-only",
        "read-day-steward-only",
        "read-day-differs",
    ],
)
def test_the_steward_check_agrees_when_the_basis_and_read_day_agree(reading, stored, cls):
    fact = _fact(tier=Tier.AUTO, flags=[], **reading)
    summary = au.reading_summary(_plan(fact))
    got, finding, _ = au.steward_check(_steward_row(**stored), summary)
    assert got == cls, finding.detail


# --- 2. one settled plan for every consumer ----------------------------------------------------------------------


def test_plan_settles_the_legal_date_to_the_listed_session_when_given_the_list():
    fact = _fact(count_basis_date=LEGAL)
    assert _plan(fact).fact.count_basis_date == LEGAL  # the writer settles under its lock
    settled = _plan(fact, [_split(LISTED)])
    assert settled.kind == "auto" and settled.fact.count_basis_date == LISTED
    assert settled.held is None
    # the verify kit's answer key compares the stored (listed) date
    answer = v.Answer(
        decision_id="d",
        action="correct",
        decided_by=STEWARD,
        decided_at="2026-11-01T00:00:00+00:00",
        fact_id="f",
        source_ref=REF,
        accession=ACC,
        event_date=COUNTED.isoformat(),
        values={"shares": 30_000_000, "count_basis_date": LISTED.isoformat()},
        shown=True,
    )
    dumped = v._dump_fact(settled.fact)
    assert v.answer_equals("shares_outstanding", dumped, answer)
    assert not v.answer_equals("shares_outstanding", v._dump_fact(fact), answer)


def _company(db, ticker: str) -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp", str(CIK), date(2026, 1, 1)),
        )
    db.commit()
    return sid


def _list_split(db, sid: UUID, day: date) -> None:
    from repositories import split_repo

    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=sid,
        key_date=day,
        values={
            "effective_date": day,
            "ratio_from": 10,
            "ratio_to": 1,
            "status": "confirmed",
            "confirmed_via": "auto:sec+polygon",
            "value_source": "sec",
            "valid_from": day,
        },
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()


def _fake_extract(client, cik, *, values_only=True, today=None):
    return ExtractionResult(facts=[_fact(count_basis_date=LEGAL)])


def test_the_audit_and_the_snapshot_read_the_settled_basis(db, tmp_path):
    """The steward stored the listed date (the machine's own answer); today's reader still names the legal date. The
    audit confirms the steward's value and the snapshot shows the listed date: neither reports a difference for the
    very names the basis rule fixes."""
    ticker = f"B{uuid4().hex[:5].upper()}"
    sid = _company(db, ticker)
    _list_split(db, sid, LISTED)
    steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": 30_000_000, "count_basis_date": LISTED},
        source_ref=REF,
        event_date=COUNTED,
        by=STEWARD,
        wait_s=0,
        cache_dir=tmp_path,
        note="test: the filing cover states this count; vendor agrees",
    )
    conn = connect()
    conn.read_only = True
    try:
        rep = au.audit(
            conn, today=TODAY, cache_dir=tmp_path, tickers=[ticker], extract=_fake_extract
        )
        snap = v.snapshot(
            conn,
            label="t",
            today=TODAY,
            cache_dir=tmp_path,
            tickers=[ticker],
            extract=_fake_extract,
        )
    finally:
        conn.close()
    (row,) = rep.rows
    assert row.steward_check == au.CONFIRMED
    (entry,) = snap["companies"]
    value = entry["values"]["shares_outstanding"]
    assert value["fact"]["count_basis_date"] == LISTED.isoformat()


# --- 4. the first-write acceptance: the read, not the effective dates ----------------------------------------------


AFTER_HOURS = datetime(
    2026, 11, 9, 22, 45, tzinfo=timezone.utc
)  # 17:45 ET on Monday 2026-11-09: filed 11-10
FRIDAY_LATE = datetime(
    2026, 11, 13, 23, 0, tzinfo=timezone.utc
)  # 18:00 ET on a Friday: filed Monday 11-16
NOON = datetime(2026, 11, 9, 17, 0, tzinfo=timezone.utc)  # 12:00 ET


@pytest.mark.parametrize(
    ("values", "accepted", "kept"),
    [
        ({"count_basis_date": date(2026, 11, 10)}, AFTER_HOURS, True),
        ({"count_basis_date": date(2026, 11, 10)}, NOON, False),
        ({**KNOWN, "ads_ratio_read_on": date(2026, 11, 10)}, AFTER_HOURS, True),
        # round 3: the roll is strict, the next weekday and no later (no holiday slack for a read): a Wednesday
        # read never rides a Monday-evening acceptance
        ({**KNOWN, "ads_ratio_read_on": date(2026, 11, 11)}, AFTER_HOURS, False),
        ({**KNOWN, "ads_ratio_read_on": date(2026, 11, 12)}, AFTER_HOURS, False),
        ({**KNOWN, "ads_ratio_read_on": date(2026, 11, 16)}, FRIDAY_LATE, True),
        ({"count_basis_date": date(2026, 11, 17)}, FRIDAY_LATE, False),
        ({**KNOWN, "ads_ratio_read_on": date(2026, 11, 9)}, NOON, True),
        (
            {
                **KNOWN,
                "ads_ratio_read_on": date(2026, 11, 9),
                "ads_ratio_changes_on": date(2027, 1, 4),
            },
            NOON,
            True,
        ),  # a filing states a future change: the read is what counts
    ],
    ids=[
        "basis-rolled-day",
        "basis-day-after-a-noon-filing",
        "read-rolled-day",
        "read-one-day-past-the-roll",
        "read-two-days-after",
        "read-friday-evening-to-monday",
        "basis-friday-evening-to-tuesday",
        "read-same-day",
        "future-change",
    ],
)
def test_read_by_judges_the_read_against_the_filings_own_day(values, accepted, kept):
    assert _read_by(values, accepted, found=ACC, source_ref=REF) is kept


def test_a_known_ratio_with_no_read_day_is_the_cited_filings_only():
    """A candidate queued before 0229 carries no read day: its ratio was read from the filing it cites. Kept when the
    filing found by count and date IS that filing; another filing cannot be shown to state it (late, never early).
    """
    assert _read_by(dict(KNOWN), NOON, found=ACC, source_ref=REF) is True
    assert _read_by(dict(KNOWN), NOON, found="0009100001-26-000777", source_ref=REF) is False


# --- round 3: a held plan reads as held to every consumer ---------------------------------------------------------


def test_a_held_plan_reads_as_flagged_to_the_audit_and_the_snapshot():
    """The reader names 2026-11-25 for a split announced for 2026-12-01, after today: the machine holds the count
    (``count-basis-unread``). The plan itself says so, so the audit never reads it as a quiet CONFIRMED and the
    snapshot shows a flagged reading with the hold's flag."""
    from types import SimpleNamespace

    fact = _fact(tier=Tier.AUTO, flags=[], count_basis_date=date(2026, 11, 25))
    held = _plan(fact, [_split(date(2026, 12, 1), status="announced")])
    assert held.kind == "flag"
    assert "count-basis-unread" in held.fact.flags and held.fact.count_basis_date is None
    summary = au.reading_summary(held)
    assert summary["kind"] == "flag" and "count-basis-unread" in summary["fact"]["flags"]
    got, finding, _ = au.steward_check(_steward_row(), summary)
    assert got == au.CONFIRMED_FLAGGED, finding.detail
    st = SimpleNamespace(value=None, pinned=False)
    row = v._value_row(held, st, set(), TODAY)
    assert row["machine_kind"] == "flag"
    assert row["would_now"] == {"action": "candidate", "reason": "flagged"}
    # a count the machine would skip anyway raises nothing: the snapshot says skip, as the writer does
    assert v._would_now(held, st, {REF}, TODAY) == {"action": "skip", "reason": "already_on_file"}
