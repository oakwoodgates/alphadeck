"""A share count with NO basis, from a filing accepted while a split was already listed: both writers hold it.

The reader (``domain.ads.count_scale``) withholds a no-basis count's cap only when its filing was accepted after a
split's first session. A filing accepted after the split was LISTED but before that session may state the count
post-split, and nothing stored tells it from a pre-split one. The rule (``platform_values.basis.
split_listed_at_acceptance``) is shared: the machine stores no fact and records a flagged candidate
(``count-basis-open``); the steward's write is refused until the basis is named. The same cases are fed to both
writers here, and they must agree.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). The machine reads a count's acceptance from
the EDGAR cache on disk; the test stands in for that read (a direct-input contract: the filing and its acceptance) so
the acceptance can sit on either side of the split's first listing, read back from the split table.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from domain.extraction import ExtractedFact, ExtractionResult, Tier
from domain.scopes import DATA_TENANT_ID
from platform_values import machine, steward
from platform_values.steward import PlatformValueInvalid
from repositories import platform_value_repo as repo

STEWARD = "steward@example.test"
REF = "https://www.sec.gov/Archives/edgar/data/7/000000000726000002/q3.htm"
ACCESSION = "0000000007-26-000002"
SHARES = 30_000_000.0


def _day(today: date, name: str | None) -> date | None:
    """The test's dates, read from the PINNED market day (``pinned_today``), never at import: the count, a split in
    force, a split not yet in force."""
    offsets = {"counted": -120, "in_force": -30, "ahead": 20}
    return None if name is None else today + timedelta(days=offsets[name])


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


def _list_split(db, sid: UUID, day: date, today: date) -> datetime:
    """List a 1-for-10 split with its first session on ``day`` (announced while ahead); returns when the list first
    carried it (the version's own ``recorded_at``, the database clock)."""
    from repositories import split_repo

    status = "announced" if day > today else "confirmed"
    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=sid,
        key_date=day,
        values={
            "effective_date": day,
            "ratio_from": 10,
            "ratio_to": 1,
            "status": status,
            "confirmed_via": "auto:sec+polygon" if status == "confirmed" else None,
            "value_source": "sec",
            "valid_from": day,
        },
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()
    with db.cursor() as cur:
        cur.execute(
            "SELECT min(recorded_at) AS at FROM security_split WHERE security_id = %s", (sid,)
        )
        at = cur.fetchone()["at"]
    db.rollback()
    return at


def _count(db, table: str, sid: UUID) -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            f"SELECT count(*) AS n FROM {table} WHERE security_id = %s",  # noqa: S608 — fixed names
            (sid,),
        )
        n = cur.fetchone()["n"]
    db.rollback()
    return n


# (id, split (a ``_day`` name) or None, acceptance vs the split's first listing (days; 0 = at it), basis, own ADS change, held)
CASES = [
    ("split-ahead-listed-at-acceptance", "ahead", 0, None, False, True),
    ("split-in-force-listed-at-acceptance", "in_force", 0, None, False, True),
    ("split-in-force-listed-only-after-acceptance", "in_force", -1, None, False, False),
    # a split not yet in force holds a count with no basis whatever its listing: the steward's rule since round 3
    # (``basis.split_ahead``), and the machine's now
    ("split-ahead-listed-only-after-acceptance", "ahead", -1, None, False, True),
    ("no-split", None, 0, None, False, False),
    ("basis-stated", "in_force", 0, "in_force", False, False),
    ("own-ads-change-on-the-split-day", "in_force", 0, None, True, False),
]


def _setup(
    db, ticker: str, split_day: date | None, offset_days: int, today: date
) -> tuple[UUID, datetime]:
    sid = _company(db, ticker)
    listed = _list_split(db, sid, split_day, today) if split_day is not None else None
    base = listed if listed is not None else datetime.now(timezone.utc) - timedelta(days=1)
    return sid, base + timedelta(days=offset_days)


def _values(split_day: date | None, basis_day: date | None, own_ads: bool) -> dict:
    out: dict = {"count_basis_date": basis_day}
    if own_ads:
        out.update(ads_ratio=2, ads_ratio_status="known", ads_ratio_changes_on=split_day)
    return out


def _machine_held(db, monkeypatch, case, today: date) -> bool:
    _, split, offset, basis, own_ads, _ = case
    split_day, basis_day, counted = _day(today, split), _day(today, basis), _day(today, "counted")
    sid, accepted = _setup(db, "MAGR", split_day, offset, today)
    monkeypatch.setattr(machine, "shares_publication", lambda *a, **k: (ACCESSION, accepted))
    fact = ExtractedFact(
        fact_type="shares_outstanding",
        tier=Tier.AUTO,
        source="10-q-cover",
        source_ref=REF,
        event_date=counted,
        value=SHARES,
        note="Cover-page shares outstanding (single class).",
        **_values(split_day, basis_day, own_ads),
    )
    result = ExtractionResult(facts=[fact])
    out = machine.record_extraction(db, sid, result, wait_s=0, today=today)["shares_outstanding"]
    if out.applied:
        assert _count(db, "fact_shares_outstanding", sid) == 1
        return False
    assert out.reason == "flagged"
    assert _count(db, "fact_shares_outstanding", sid) == 0
    db.rollback()
    (cand,) = repo.candidates_for(db, sid, "shares_outstanding")
    db.rollback()
    assert "count-basis-open" in cand["flags"]
    assert split_day is not None and split_day.isoformat() in cand["note"]
    assert cand["filing_accepted"] == accepted
    # a re-run appends nothing: the TABLE's rows, not the read
    before = _count(db, "extraction_candidate", sid)
    again = machine.record_extraction(db, sid, result, wait_s=0, today=today)
    assert again["shares_outstanding"].written is False
    assert _count(db, "extraction_candidate", sid) == before
    assert _count(db, "fact_shares_outstanding", sid) == 0
    return True


def _steward_held(db, tmp_path, case, today: date) -> bool:
    _, split, offset, basis, own_ads, _ = case
    split_day, basis_day, counted = _day(today, split), _day(today, basis), _day(today, "counted")
    sid, accepted = _setup(db, "STGR", split_day, offset, today)
    cid = repo.append_candidate(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        outcome="flag",
        flags=["dual-class"],  # a flag that holds nothing for its basis
        source="10-q-cover",
        source_ref=REF,
        event_date=counted,
        shares=SHARES,
        filing_accession=ACCESSION,
        filing_accepted=accepted,
        **_values(split_day, basis_day, own_ads),
    )
    db.commit()
    try:
        out = steward.approve(
            db,
            cid,
            by=STEWARD,
            cache_dir=tmp_path,
            note="test: the filing cover states this count; vendor agrees",
        )
    except PlatformValueInvalid as exc:
        assert exc.kind == "bad_values"
        assert split_day is not None and split_day.isoformat() in str(exc)
        assert "count basis" in str(exc)
        assert _count(db, "fact_shares_outstanding", sid) == 0
        return True
    assert out.fact_id is not None
    assert _count(db, "fact_shares_outstanding", sid) == 1
    return False


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_both_writers_hold_a_no_basis_count_filed_once_its_split_was_listed(
    db, tmp_path, monkeypatch, pinned_today, case
):
    held = case[-1]
    machine_held = _machine_held(db, monkeypatch, case, pinned_today)
    assert (machine_held, _steward_held(db, tmp_path, case, pinned_today)) == (
        held,
        held,
    )


def test_a_split_whose_first_listing_is_unknown_holds_the_count():
    """The broad guard: when the first-listed time cannot be established, the split counts as listed."""
    from domain.splits import ListedSplit
    from platform_values.basis import split_listed_at_acceptance

    counted, in_force = date(2026, 3, 31), date(
        2026, 5, 4
    )  # test dates: the rule reads only the order
    s = ListedSplit(in_force, in_force, 10, 1, "confirmed")  # no first_listed_at
    at = datetime(2000, 1, 3, tzinfo=timezone.utc)
    assert split_listed_at_acceptance({}, counted, [s], at) == s
    assert (
        split_listed_at_acceptance({}, counted, [s], None) is None
    )  # no acceptance: open_basis_split's
    assert split_listed_at_acceptance({"count_basis_date": counted}, counted, [s], at) is None


def test_both_writers_hold_a_no_acceptance_count_while_its_split_is_ahead(
    db, tmp_path, monkeypatch, pinned_today
):
    """A count with NO filing acceptance and no basis, while a live split NOT YET IN FORCE falls after its date
    (``basis.split_ahead``): nothing on the read side will tell a post-split count from a pre-split one once the split
    is in force, so both writers hold it. The machine reads no acceptance (the filing is not in the cache: a
    direct-input contract) and records a flagged candidate; the steward's approve is refused until the basis is
    named."""
    split_day, counted = _day(pinned_today, "ahead"), _day(pinned_today, "counted")
    # the machine
    sid = _company(db, "NAMH")
    _list_split(db, sid, split_day, pinned_today)
    monkeypatch.setattr(machine, "shares_publication", lambda *a, **k: (None, None))
    fact = ExtractedFact(
        fact_type="shares_outstanding",
        tier=Tier.AUTO,
        source="10-q-cover",
        source_ref=REF,
        event_date=counted,
        value=SHARES,
        note="Cover-page shares outstanding (single class).",
    )
    out = machine.record_extraction(
        db, sid, ExtractionResult(facts=[fact]), wait_s=0, today=pinned_today
    )["shares_outstanding"]
    assert (out.applied, out.reason, out.written) == (False, "flagged", True)
    assert _count(db, "fact_shares_outstanding", sid) == 0
    (cand,) = repo.candidates_for(db, sid, "shares_outstanding")
    db.rollback()
    assert "count-basis-open" in cand["flags"] and cand["filing_accepted"] is None
    assert split_day.isoformat() in cand["note"]
    # the steward
    sid = _company(db, "NAST")
    _list_split(db, sid, split_day, pinned_today)
    cid = repo.append_candidate(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        outcome="flag",
        flags=["dual-class"],  # a flag that holds nothing for its basis
        source="10-q-cover",
        source_ref=REF,
        event_date=counted,
        shares=SHARES,
    )
    db.commit()
    with pytest.raises(PlatformValueInvalid) as refused:
        steward.approve(
            db,
            cid,
            by=STEWARD,
            cache_dir=tmp_path,
            note="test: the filing cover states this count; vendor agrees",
        )
    assert refused.value.kind == "bad_values"
    assert split_day.isoformat() in str(refused.value) and "count basis" in str(refused.value)
    assert _count(db, "fact_shares_outstanding", sid) == 0
