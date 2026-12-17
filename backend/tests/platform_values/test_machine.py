"""V2 W2b: the MACHINE WRITER (``platform_values.machine.record_extraction``), from real rows.

One function turns an extraction result into platform values: a clean AUTO value becomes a fact stamped ``auto``
in the data tenant; a flagged value and a "nothing found" become CANDIDATES (never facts, never read by a meter);
everything runs under the company write lock and re-reads what is on file under it. Each test COUNTS THE TABLES
(the as-of read de-duplicates, so a duplicate append would hide behind a correct read).

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). No network: results are built here.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from db.session import connect
from db.write_lock import CompanyLockBusy, acquire_company_lock
from domain.extraction import ExtractedFact, ExtractionResult, LocatedPassage, Tier
from domain.market_time import market_today
from domain.platform_values import ValueState
from domain.scopes import DATA_TENANT_ID
from ingest.edgar.annual_shares import extract_annual_shares
from ingest.shares import ingest_shares_outstanding
from platform_values import machine, state
from repositories import platform_value_repo as repo

STEWARD = "steward@example.test"
Q1_REF = "https://www.sec.gov/Archives/edgar/data/7/0001-q1.htm"
Q2_REF = "https://www.sec.gov/Archives/edgar/data/7/0002-q2.htm"
D1, D2 = date(2026, 3, 31), date(2026, 6, 30)
TABLES = ("fact_shares_outstanding", "fact_cash_burn", "extraction_candidate")


def _company(db, ticker: str = "MACH") -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp", "0000000007", date(2026, 1, 1)),
        )
    db.commit()
    return sid


def _shares(
    ref: str = Q2_REF, d: date = D2, value: float | None = 30_000_000.0, tier=Tier.AUTO, **kw
):
    return ExtractedFact(
        fact_type="shares_outstanding",
        tier=tier,
        source="10-q-cover",
        source_ref=ref,
        event_date=d,
        value=value,
        note="Cover-page shares outstanding (single class).",
        **kw,
    )


def _cash(ref: str = Q2_REF, d: date = D2, tier=Tier.AUTO, **kw):
    values = {"cash_usd": 30_000_000.0, "quarterly_burn_usd": 3_000_000.0, **kw}
    return ExtractedFact(
        fact_type="cash_burn",
        tier=tier,
        source="10-q",
        source_ref=ref,
        event_date=d,
        note="Cash and equivalents; operating cash flow for the quarter.",
        **values,
    )


def _record(db, sid: UUID, result: ExtractionResult, **kw):
    kw.setdefault("wait_s", 0)
    return machine.record_extraction(db, sid, result, **kw)


def _counts(db, sid: UUID) -> dict[str, int]:
    db.rollback()
    out = {}
    with db.cursor() as cur:
        for table in TABLES:
            cur.execute(
                f"SELECT count(*) AS n FROM {table} WHERE security_id = %s",  # noqa: S608 — fixed names
                (sid,),
            )
            out[table] = cur.fetchone()["n"]
    db.rollback()
    return out


def _facts(db, table: str, sid: UUID) -> list[dict]:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            f"SELECT * FROM {table} WHERE security_id = %s ORDER BY recorded_at, id",  # noqa: S608
            (sid,),
        )
        rows = [dict(r) for r in cur.fetchall()]
    db.rollback()
    return rows


def _candidates(db, sid: UUID, fact_type: str) -> list[dict]:
    db.rollback()
    rows = list(reversed(repo.candidates_for(db, sid, fact_type)))  # oldest first
    db.rollback()
    return rows


def _stamps(db, sid: UUID) -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM security_change WHERE security_id = %s", (sid,))
        n = cur.fetchone()["n"]
    db.rollback()
    return n


# --- AUTO -> a fact stamped auto ---------------------------------------------------------------------------------


def test_auto_shares_with_nothing_on_file_is_applied_in_the_data_tenant_with_a_stamp(db):
    sid = _company(db)
    out = _record(db, sid, ExtractionResult(facts=[_shares(), _cash()]))
    assert out["shares_outstanding"].applied and out["shares_outstanding"].reason == "applied"
    (row,) = _facts(db, "fact_shares_outstanding", sid)
    assert (row["tenant_id"], row["ratified_by"], float(row["shares"]), row["valid_from"]) == (
        DATA_TENANT_ID,
        "auto",
        30_000_000.0,
        D2,
    )
    assert (row["id"], row["source"], row["vouched"]) == (
        out["shares_outstanding"].fact_id,
        "10-q-cover",
        None,
    )
    assert _stamps(db, sid) >= 1  # the company is stamped changed (committed with the write)


def test_auto_cash_is_applied_as_one_auto_row(db):
    sid = _company(db)
    out = _record(db, sid, ExtractionResult(facts=[_shares(), _cash()]))
    assert out["cash_burn"].applied and out["cash_burn"].reason == "applied"
    (row,) = _facts(db, "fact_cash_burn", sid)
    assert (row["tenant_id"], row["ratified_by"], row["source_ref"], row["valid_from"]) == (
        DATA_TENANT_ID,
        "auto",
        Q2_REF,
        D2,
    )
    assert (float(row["cash_usd"]), float(row["quarterly_burn_usd"])) == (30e6, 3e6)
    assert _counts(db, sid)["extraction_candidate"] == 0


def test_the_same_filing_again_writes_nothing(db):
    sid = _company(db)
    result = ExtractionResult(facts=[_shares(), _cash()])
    _record(db, sid, result)
    before = _counts(db, sid)
    out = _record(db, sid, result)
    assert _counts(db, sid) == before  # ZERO new rows in any of the three tables
    assert {ft: (o.applied, o.reason, o.written) for ft, o in out.items()} == {
        "shares_outstanding": (False, "already_on_file", False),
        "cash_burn": (False, "already_on_file", False),
    }


FILING_URL = "https://www.sec.gov/Archives/edgar/data/7/000000000726000002/q2.htm"
FIX_URL = "https://www.sec.gov/Archives/edgar/data/0000000007/0000000007-26-000002/"


@pytest.mark.parametrize(
    ("stored", "read"),
    [(FIX_URL, FILING_URL), (FILING_URL, FIX_URL)],
    ids=["fix-first", "machine-first"],
)
def test_a_filing_on_file_under_another_url_form_is_not_applied_again(db, stored, read):
    """The steward's Fix cites the filing by its index URL; the machine reads the same filing's document URL (or the
    reverse). The same accession is the same filing: nothing is written, and the steward's value stays shown.
    """
    sid = _company(db)
    fid = ingest_shares_outstanding(
        db,
        sid,
        shares=10_000_000,
        source="ratified",
        source_ref=stored,
        event_date=D1,
        ratified_by=STEWARD,
        tenant_id=DATA_TENANT_ID,
    )
    db.commit()
    before = _counts(db, sid)
    result = ExtractionResult(facts=[_shares(ref=read)])
    out = _record(db, sid, result, fact_types=("shares_outstanding",))["shares_outstanding"]
    assert (out.applied, out.reason, out.written) == (False, "already_on_file", False)
    assert _counts(db, sid) == before
    assert state.read_state(db, sid, "shares_outstanding").value["id"] == fid
    db.rollback()


@pytest.mark.parametrize("d", [D1, D2], ids=["older", "equal"])
def test_an_older_or_equal_filing_is_not_applied(db, d):
    sid = _company(db)
    _record(db, sid, ExtractionResult(facts=[_shares()]))
    before = _counts(db, sid)
    out = _record(db, sid, ExtractionResult(facts=[_shares(ref=Q1_REF, d=d, value=1.0)]))
    assert (out["shares_outstanding"].applied, out["shares_outstanding"].reason) == (
        False,
        "older_than_on_file",
    )
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"]


def test_a_newer_filing_is_applied_over_a_stewards_value(db):
    """D3 (a): a strictly newer filing replaces a verified value when the company is not pinned."""
    sid = _company(db)
    ingest_shares_outstanding(
        db,
        sid,
        shares=10_000_000,
        source="ratified",
        source_ref=Q1_REF,
        event_date=D1,
        ratified_by=STEWARD,
        tenant_id=DATA_TENANT_ID,
    )
    db.commit()
    out = _record(db, sid, ExtractionResult(facts=[_shares()]))
    assert out["shares_outstanding"].applied
    assert _counts(db, sid)["fact_shares_outstanding"] == 2
    st = state.read_state(db, sid, "shares_outstanding")
    assert (st.state, st.value["source_ref"], st.ratifier) == (
        ValueState.FROM_FILING,
        Q2_REF,
        "machine",
    )


def test_a_pinned_company_gets_a_flagged_candidate_never_a_fact(db):
    sid = _company(db)
    repo.append_pin(
        db, security_id=sid, fact_type="shares_outstanding", action="pin", decided_by=STEWARD
    )
    db.commit()
    out = _record(db, sid, ExtractionResult(facts=[_shares(flags=["cover-after-filing"])]))
    o = out["shares_outstanding"]
    assert (o.applied, o.reason, o.fact_id) == (False, "pinned", None)
    assert _counts(db, sid)["fact_shares_outstanding"] == 0
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert (cand["id"], cand["outcome"], cand["flags"], float(cand["shares"])) == (
        o.candidate_id,
        "flag",
        ["cover-after-filing", "pinned"],
        30_000_000.0,
    )
    assert out["cash_burn"].reason == "nothing_found"  # cash is not pinned: its own outcome


def test_a_value_dated_after_today_is_never_written(db):
    """D1: a value dated after today could never be shown, so the machine never writes it."""
    sid = _company(db)
    later = market_today() + timedelta(days=3)
    out = _record(db, sid, ExtractionResult(facts=[_shares(d=later), _cash(d=later)]))
    assert {o.reason for o in out.values()} == {"after_today"}
    assert _counts(db, sid) == dict.fromkeys(TABLES, 0)


def test_an_undone_approves_filing_is_not_re_applied(db):
    """The machine reads EVERY stored version: a filing whose approve the steward undid stays undone."""
    sid = _company(db)
    cid = repo.append_candidate(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        outcome="flag",
        flags=["dual-class"],
        source="10-q-cover",
        source_ref=Q2_REF,
        event_date=D2,
        shares=30_000_000,
    )
    fid = ingest_shares_outstanding(
        db,
        sid,
        shares=30_000_000,
        source="10-q-cover",
        source_ref=Q2_REF,
        event_date=D2,
        ratified_by=STEWARD,
        tenant_id=DATA_TENANT_ID,
    )
    did = repo.append_decision(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        action="approve",
        candidate_id=cid,
        fact_id=fid,
        decided_by=STEWARD,
    )
    db.commit()
    repo.append_decision(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        action="undo",
        revokes=did,
        decided_by=STEWARD,
    )
    db.commit()
    before = _counts(db, sid)
    out = _record(db, sid, ExtractionResult(facts=[_shares()]))
    assert out["shares_outstanding"].reason == "already_on_file"
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"]


# --- FLAG and "nothing" -> candidates, never facts ---------------------------------------------------------------


def test_a_flag_becomes_a_candidate_with_its_values_flags_and_passages(db):
    sid = _company(db)
    passage = LocatedPassage(
        kind="cover", source_ref=Q2_REF, anchor="outstanding", excerpt="Class A 10; Class B 20"
    )
    flagged = _shares(
        tier=Tier.FLAG,
        value=19_672_794.0,
        flags=["dual-class"],
        located_passages=[passage],
        ads_ratio=2,
        ads_ratio_status="known",
    )
    out = _record(db, sid, ExtractionResult(facts=[flagged]))
    o = out["shares_outstanding"]
    assert (o.applied, o.reason, o.fact_id, o.written) == (False, "flagged", None, True)
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert cand["id"] == o.candidate_id
    assert (cand["tenant_id"], cand["outcome"], cand["flags"]) == (
        DATA_TENANT_ID,
        "flag",
        ["dual-class"],
    )
    assert (cand["source_ref"], cand["event_date"], float(cand["shares"])) == (
        Q2_REF,
        D2,
        19_672_794.0,
    )
    assert (cand["ads_ratio"], cand["ads_ratio_status"], cand["source"]) == (
        2,
        "known",
        "10-q-cover",
    )
    assert cand["located_passages"][0]["excerpt"] == "Class A 10; Class B 20"


def test_candidate_normalizes_ads_ratio_columns_symmetrically_and_deduplicates(db):
    """``_candidate_columns`` stores ``(ads_ratio, ads_shares_per_ads)`` symmetrically via
    ``ads.storage`` so equivalent facts specifying either or both fields write both columns and
    deduplicate cleanly."""
    sid1 = _company(db, "TST1")
    only_int = _shares(
        tier=Tier.FLAG,
        flags=["dual-class"],
        ads_ratio=5,
        ads_shares_per_ads=None,
        ads_ratio_status="known",
    )
    first = _record(db, sid1, ExtractionResult(facts=[only_int]))["shares_outstanding"]
    assert first.written is True
    (cand1,) = _candidates(db, sid1, "shares_outstanding")
    assert (cand1["ads_ratio"], cand1["ads_shares_per_ads"], cand1["ads_ratio_status"]) == (
        5,
        Decimal("5"),
        "known",
    )

    # Equivalent facts setting both fields or only ads_shares_per_ads deduplicate cleanly
    both = _shares(
        tier=Tier.FLAG,
        flags=["dual-class"],
        ads_ratio=5,
        ads_shares_per_ads=5.0,
        ads_ratio_status="known",
    )
    second = _record(db, sid1, ExtractionResult(facts=[both]))["shares_outstanding"]
    assert (second.written, second.candidate_id) == (False, first.candidate_id)

    only_exact = _shares(
        tier=Tier.FLAG,
        flags=["dual-class"],
        ads_ratio=None,
        ads_shares_per_ads=5.0,
        ads_ratio_status="known",
    )
    third = _record(db, sid1, ExtractionResult(facts=[only_exact]))["shares_outstanding"]
    assert (third.written, third.candidate_id) == (False, first.candidate_id)
    assert len(_candidates(db, sid1, "shares_outstanding")) == 1

    # Reverse starting order: only ads_shares_per_ads=5.0 -> populates integer ads_ratio=5 too
    sid2 = _company(db, "TST2")
    fourth = _record(db, sid2, ExtractionResult(facts=[only_exact]))["shares_outstanding"]
    assert fourth.written is True
    (cand2,) = _candidates(db, sid2, "shares_outstanding")
    assert (cand2["ads_ratio"], cand2["ads_shares_per_ads"]) == (5, Decimal("5"))
    fifth = _record(db, sid2, ExtractionResult(facts=[only_int]))["shares_outstanding"]
    assert (fifth.written, fifth.candidate_id) == (False, fourth.candidate_id)
    assert len(_candidates(db, sid2, "shares_outstanding")) == 1

    # Fractional ratio: integer ads_ratio stays None, exact ads_shares_per_ads keeps Decimal("0.1")
    sid3 = _company(db, "TST3")
    frac = _shares(
        tier=Tier.FLAG,
        flags=["dual-class"],
        ads_ratio=None,
        ads_shares_per_ads=0.1,
        ads_ratio_status="known",
    )
    _record(db, sid3, ExtractionResult(facts=[frac]))
    (cand3,) = _candidates(db, sid3, "shares_outstanding")
    assert (cand3["ads_ratio"], cand3["ads_shares_per_ads"]) == (None, Decimal("0.1"))


@pytest.mark.parametrize("fact_type", ["shares_outstanding", "cash_burn"])
def test_a_candidate_never_reaches_a_meter_or_an_as_of_read(db, fact_type):
    """A flagged value with a number in it is still not a value: the meters' own accessor returns nothing, the
    state's meter value is None, and no fact row exists."""
    sid = _company(db)
    fact = (
        _shares(tier=Tier.FLAG, flags=["dual-class"])
        if fact_type == "shares_outstanding"
        else _cash(tier=Tier.FLAG, flags=["ytd-raw"])
    )
    _record(db, sid, ExtractionResult(facts=[fact]))
    assert _counts(db, sid)["extraction_candidate"] == 2  # the flag + the other type's "nothing"
    assert state.winners(db, sid, fact_type) == []  # the meters' per-filing read
    st = state.read_state(db, sid, fact_type)
    assert (st.state, st.meter_value) == (ValueState.AWAITING_STEWARD, None)
    assert _counts(db, sid)["fact_shares_outstanding"] + _counts(db, sid)["fact_cash_burn"] == 0


def test_a_flagged_cash_value_with_missing_parts_is_a_candidate(db):
    sid = _company(db)
    fact = _cash(tier=Tier.FLAG, flags=["no-cashflow-column"], quarterly_burn_usd=None)
    out = _record(db, sid, ExtractionResult(facts=[fact]))
    assert out["cash_burn"].reason == "flagged"
    (cand,) = _candidates(db, sid, "cash_burn")
    assert (float(cand["cash_usd"]), cand["quarterly_burn_usd"], cand["flags"]) == (
        30e6,
        None,
        ["no-cashflow-column"],
    )


def test_an_auto_value_with_no_number_is_a_candidate_never_a_fact(db):
    """Defensive: an AUTO tier carrying no parsed number cannot be applied; the steward sees it."""
    sid = _company(db)
    out = _record(db, sid, ExtractionResult(facts=[_shares(value=None)]))
    assert out["shares_outstanding"].reason == "flagged"
    assert _counts(db, sid)["fact_shares_outstanding"] == 0


def test_no_annual_filing_is_a_nothing_candidate_for_both_types(db):
    sid = _company(db)
    out = _record(db, sid, ExtractionResult(facts=[], empty_reason="no-annual-filing"))
    assert {ft: (o.reason, o.written) for ft, o in out.items()} == {
        "shares_outstanding": ("nothing_found", True),
        "cash_burn": ("nothing_found", True),
    }
    for ft in ("shares_outstanding", "cash_burn"):
        (cand,) = _candidates(db, sid, ft)
        assert (cand["outcome"], cand["reason"], cand["source_ref"]) == (
            "nothing",
            "no-annual-filing",
            None,
        )
    assert state.read_state(db, sid, "cash_burn").reason == "no-annual-filing"


def test_cover_not_located_names_the_cover_for_shares_and_the_runway_reason_for_cash(db):
    sid = _company(db)
    result = ExtractionResult(
        facts=[], empty_reason="cover-not-located", runway_empty_reason="statements-not-located"
    )
    _record(db, sid, result)
    assert _candidates(db, sid, "shares_outstanding")[0]["reason"] == "cover-not-located"
    assert _candidates(db, sid, "cash_burn")[0]["reason"] == "statements-not-located"


def test_cash_generative_is_a_cash_nothing_candidate_and_shares_go_their_own_way(db):
    sid = _company(db)
    flagged = _shares(tier=Tier.FLAG, flags=["stale-cover"])
    out = _record(db, sid, ExtractionResult(facts=[flagged], runway_empty_reason="cash-generative"))
    assert (out["cash_burn"].reason, out["shares_outstanding"].reason) == (
        "nothing_found",
        "flagged",
    )
    (cash,) = _candidates(db, sid, "cash_burn")
    assert (cash["outcome"], cash["reason"]) == ("nothing", "cash-generative")
    (shares,) = _candidates(db, sid, "shares_outstanding")
    assert shares["outcome"] == "flag"


def test_no_candidate_and_no_reason_is_a_nothing_candidate_no_candidate(db):
    sid = _company(db)
    _record(
        db, sid, ExtractionResult(facts=[_shares()])
    )  # a 10-Q filer whose cash read gave nothing
    (cash,) = _candidates(db, sid, "cash_burn")
    assert (cash["outcome"], cash["reason"]) == ("nothing", "no-candidate")


def test_the_identical_result_twice_records_one_candidate(db):
    sid = _company(db)
    result = ExtractionResult(
        facts=[_shares(tier=Tier.FLAG, flags=["dual-class"])],
        runway_empty_reason="cash-generative",
    )
    first = _record(db, sid, result)
    before = _counts(db, sid)
    second = _record(db, sid, result)
    assert _counts(db, sid) == before
    for ft in ("shares_outstanding", "cash_burn"):
        assert (second[ft].written, second[ft].candidate_id) == (False, first[ft].candidate_id)


def test_a_changed_result_records_a_new_candidate(db):
    sid = _company(db)
    _record(db, sid, ExtractionResult(facts=[_shares(tier=Tier.FLAG, flags=["dual-class"])]))
    _record(db, sid, ExtractionResult(facts=[_shares(tier=Tier.FLAG, flags=["stale-cover"])]))
    assert [c["flags"] for c in _candidates(db, sid, "shares_outstanding")] == [
        ["dual-class"],
        ["stale-cover"],
    ]


# --- the machine never sources a number from a model -------------------------------------------------------------


def test_a_model_estimate_is_never_applied_or_recorded(db):
    """Only the deterministic extractor's own parse is written: a fact carrying an ``estimate_source`` (a model's
    proposal) is ignored, as if the extractor had found nothing."""
    sid = _company(db)
    out = _record(db, sid, ExtractionResult(facts=[_shares(estimate_source="llm_proposed")]))
    assert out["shares_outstanding"].reason == "nothing_found"
    assert _counts(db, sid)["fact_shares_outstanding"] == 0
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert (cand["outcome"], cand["shares"]) == ("nothing", None)


def test_the_writer_imports_no_model_code():
    src = (Path(machine.__file__)).read_text(encoding="utf-8")
    assert "llm" not in {
        line.split()[1].split(".")[0]
        for line in src.splitlines()
        if line.startswith(("import ", "from "))
    }


# --- the lock -----------------------------------------------------------------------------------------------------


def test_a_held_company_lock_is_busy_and_nothing_is_written(db):
    sid = _company(db)
    other = connect()
    try:
        hold = acquire_company_lock(other, sid, wait_s=0)
        with pytest.raises(CompanyLockBusy):
            _record(db, sid, ExtractionResult(facts=[_shares(), _cash()]), wait_s=0.2)
        assert _counts(db, sid) == dict.fromkeys(TABLES, 0)
        hold.release()
        assert _record(db, sid, ExtractionResult(facts=[_shares()]))["shares_outstanding"].applied
    finally:
        other.close()


def test_the_writes_run_under_the_lock_and_it_is_free_afterward(db, monkeypatch):
    sid = _company(db)
    other = connect()
    seen: list[bool] = []
    real = machine.ingest_shares_outstanding

    def probe(*a, **kw):
        try:
            acquire_company_lock(other, sid, wait_s=0).release()
            seen.append(False)
        except CompanyLockBusy:
            seen.append(True)
        return real(*a, **kw)

    monkeypatch.setattr(machine, "ingest_shares_outstanding", probe)
    try:
        _record(db, sid, ExtractionResult(facts=[_shares()]))
        assert seen == [True]  # held while writing
        acquire_company_lock(other, sid, wait_s=0).release()  # and released once done
    finally:
        other.close()


def test_a_failed_write_leaves_nothing_behind(db, monkeypatch):
    """Both types are written in one transaction: a fault on the second rolls back the first."""
    sid = _company(db)

    def boom(*a, **kw):
        raise RuntimeError("disk full")

    monkeypatch.setattr(machine, "ingest_cash_burn", boom)
    with pytest.raises(RuntimeError):
        _record(db, sid, ExtractionResult(facts=[_shares(), _cash()]))
    assert _counts(db, sid) == dict.fromkeys(TABLES, 0)


# --- the annual share-count rule (PR 5): an annual-only count within the cap is applied ---------------------------
#
# A 20-F / 40-F cover count is always a FLAG from the extractor. When the filing's financial statements confirm it
# (``statements-agree``, steward W2) and its other flags are the annual ones (``annual-cover``, ``stale-cover``), and
# it is no older than ``annual_shares_auto_max_age_days`` (400), the machine applies it like an AUTO value: stamped
# ``auto``, state "from the filing", its real as-of date and ADS ratio kept, and the same pin / already-on-file /
# older-than-on-file / after-today rules. Anything else still queues. The counts come from the real cover fixtures
# (TSM: ratio 5; ARM: ratio 1) read by the real annual extractor. Those fixtures are cover text with no statements, so
# the extractor flags them ``cover-unconfirmed``; ``_annual(confirmed=True)`` swaps that for ``statements-agree``, the
# input the machine's rule reads (a direct-input contract: the statements check itself is pinned on real filings in
# ``tests/ingest/test_cover_statements.py``).

ANNUAL_FX = Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor" / "annual"
TSM_REF = "https://www.sec.gov/Archives/edgar/data/1046179/tsm-20f.htm"
ARM_REF = "https://www.sec.gov/Archives/edgar/data/1973239/arm-20f.htm"


def _annual(
    fname: str, ref: str, age_days: int, today: date, *, has_f6: bool, confirmed: bool = True
) -> ExtractedFact:
    """The real annual cover extractor over a fixture cover, its period of report ``age_days`` before ``today``
    (no companyfacts: the cover alone). ``confirmed``: as if its statements agreed (see the section comment).
    """
    (fact,) = extract_annual_shares(
        None,
        (ANNUAL_FX / fname).read_text(encoding="utf-8"),
        annual_ref=ref,
        annual_form="20-F",
        report_date=today - timedelta(days=age_days),
        today=today,
        has_f6_filing=has_f6,
    )
    assert "cover-unconfirmed" in fact.flags  # the premise: cover text alone is one source
    # steward W3: the cover's own printed date dates the count, so each test's ``today`` is that date plus the age
    # it needs (``_at``)
    assert (today - fact.event_date).days == age_days
    if not confirmed:
        return fact
    flags = [f if f != "cover-unconfirmed" else "statements-agree" for f in fact.flags]
    return fact.model_copy(update={"flags": flags})


# The date each fixture cover prints beside its count (steward W3 dates a cover count by its own sentence):
# TSM's "as of December 31, 2025", ARM's March 31, 2026.
_PRINTED = {"TSM": date(2025, 12, 31), "ARM": date(2026, 3, 31)}


def _at(age_days: int, cover: str = "TSM") -> date:
    """The market date on which the fixture cover's count is ``age_days`` old."""
    return _PRINTED[cover] + timedelta(days=age_days)


def _tsm(age_days: int, today: date, *, confirmed: bool = True) -> ExtractedFact:
    return _annual("TSM-20f.txt", TSM_REF, age_days, today, has_f6=False, confirmed=confirmed)


def test_an_annual_cover_the_statements_do_not_confirm_waits_for_the_steward(db):
    """Rule zero check 2 (steward W2): TSM's real cover read alone carries ``cover-unconfirmed``; within the age cap
    and otherwise clean, it still queues."""
    today = _at(300)
    sid = _company(db, "TSMU")
    fact = _tsm(300, today, confirmed=False)
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=today)
    assert (out["shares_outstanding"].applied, out["shares_outstanding"].reason) == (
        False,
        "flagged",
    )
    assert _counts(db, sid)["fact_shares_outstanding"] == 0
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert sorted(cand["flags"]) == ["annual-cover", "cover-unconfirmed", "stale-cover"]


def test_an_annual_only_count_within_the_cap_is_applied_from_the_filing(db):
    today = _at(300)
    fact = _tsm(300, today)
    assert (fact.tier, fact.source, sorted(fact.flags)) == (  # the premise: before PR 5 it queued
        Tier.FLAG,
        "annual-cover",
        ["annual-cover", "stale-cover", "statements-agree"],
    )
    sid = _company(db, "TSMA")
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=today)
    o = out["shares_outstanding"]
    assert (o.applied, o.reason, o.written) == (True, "applied", True)
    (row,) = _facts(db, "fact_shares_outstanding", sid)
    assert (row["id"], row["tenant_id"], row["ratified_by"], row["vouched"]) == (
        o.fact_id,
        DATA_TENANT_ID,
        "auto",
        None,
    )
    assert (row["source"], row["source_ref"], row["valid_from"], float(row["shares"])) == (
        "annual-cover",
        TSM_REF,
        today - timedelta(days=300),  # the count's own as-of date, never moved
        25_932_524_521.0,
    )
    assert (row["ads_ratio"], row["ads_ratio_status"]) == (5, "known")
    # the stored note says it is an annual figure, its as-of date, its ADS ratio and the flags it carried
    asof = (today - timedelta(days=300)).isoformat()
    assert f"20-F cover count 25,932,524,521 as of {asof}" in row["note"]
    assert "ADS ratio 5:1" in row["note"]
    assert "annual figure" in row["note"]
    assert "flags annual-cover, stale-cover" in row["note"]
    assert _candidates(db, sid, "shares_outstanding") == []
    st = state.read_state(db, sid, "shares_outstanding", asof=today)
    assert (st.state, st.ratifier, st.value["source"]) == (
        ValueState.FROM_FILING,
        "machine",
        "annual-cover",
    )


def test_an_annual_count_applied_twice_writes_one_fact(db):
    today = _at(300)
    sid = _company(db, "TSMB")
    result = ExtractionResult(facts=[_tsm(300, today)], runway_empty_reason="cash-generative")
    _record(db, sid, result, today=today)
    before = _counts(db, sid)
    assert before["fact_shares_outstanding"] == 1
    out = _record(db, sid, result, today=today)
    assert _counts(db, sid) == before  # COUNT THE TABLE: one fact, no new candidate
    assert (out["shares_outstanding"].reason, out["shares_outstanding"].written) == (
        "already_on_file",
        False,
    )


def test_an_annual_one_to_one_count_is_applied_with_its_ratio(db):
    today = _at(200, "ARM")
    sid = _company(db, "ARMA")
    fact = _annual("ARM-20f.txt", ARM_REF, 200, today, has_f6=True)
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=today)
    assert out["shares_outstanding"].applied
    (row,) = _facts(db, "fact_shares_outstanding", sid)
    assert (row["source"], row["ads_ratio"], row["ads_ratio_status"]) == (
        "annual-cover",
        1,
        "known",
    )


@pytest.mark.parametrize("age", [401, 1_415], ids=["401-days", "years-old"])
def test_an_annual_count_older_than_the_cap_waits_for_the_steward(db, age):
    today = _at(age)
    sid = _company(db, "TSMC")
    out = _record(db, sid, ExtractionResult(facts=[_tsm(age, today)]), today=today)
    assert (out["shares_outstanding"].applied, out["shares_outstanding"].reason) == (
        False,
        "flagged",
    )
    assert _counts(db, sid)["fact_shares_outstanding"] == 0
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert (cand["outcome"], sorted(cand["flags"])) == (
        "flag",
        ["annual-cover", "stale-cover", "statements-agree"],
    )
    assert f"({age} days old)" in cand["note"]  # its age rides the note the steward reads
    st = state.read_state(db, sid, "shares_outstanding", asof=today)
    assert st.state == ValueState.AWAITING_STEWARD


@pytest.mark.parametrize(
    "extra",
    [
        "multi-value-cover",
        "dual-class",
        "ads-ratio-unread",
        "source-disagreement",
        "implausible-count",
        "cover-after-filing",
        "a-flag-nobody-has-named-yet",
    ],
)
def test_an_annual_count_with_any_other_flag_waits_for_the_steward(db, extra):
    today = _at(300)
    sid = _company(db, "TSMD")
    fact = _tsm(300, today)
    fact = fact.model_copy(update={"flags": [*fact.flags, extra]})
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=today)
    assert out["shares_outstanding"].reason == "flagged"
    assert _counts(db, sid)["fact_shares_outstanding"] == 0
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert extra in cand["flags"]


def test_an_annual_count_with_an_unread_ads_ratio_waits_for_the_steward(db):
    today = _at(300)
    sid = _company(db, "TSME")
    fact = _tsm(300, today).model_copy(update={"ads_ratio": None, "ads_ratio_status": "unread"})
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=today)
    assert out["shares_outstanding"].reason == "flagged"
    assert _counts(db, sid)["fact_shares_outstanding"] == 0


def test_a_pinned_companys_annual_count_waits_for_the_steward(db):
    today = _at(300)
    sid = _company(db, "TSMF")
    repo.append_pin(
        db, security_id=sid, fact_type="shares_outstanding", action="pin", decided_by=STEWARD
    )
    db.commit()
    out = _record(db, sid, ExtractionResult(facts=[_tsm(300, today)]), today=today)
    o = out["shares_outstanding"]
    assert (o.applied, o.reason) == (False, "pinned")
    assert _counts(db, sid)["fact_shares_outstanding"] == 0
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert cand["flags"] == ["annual-cover", "stale-cover", "statements-agree", "pinned"]


def test_an_annual_count_older_than_the_value_shown_is_skipped(db):
    today = _at(300)
    sid = _company(db, "TSMG")
    ingest_shares_outstanding(
        db,
        sid,
        shares=26_000_000_000,
        source="ratified",
        source_ref=Q2_REF,
        event_date=today - timedelta(days=100),
        ratified_by=STEWARD,
        tenant_id=DATA_TENANT_ID,
    )
    db.commit()
    before = _counts(db, sid)
    out = _record(db, sid, ExtractionResult(facts=[_tsm(300, today)]), today=today)
    assert out["shares_outstanding"].reason == "older_than_on_file"
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"]


def test_stale_cover_on_a_quarterly_cover_still_waits_for_the_steward(db):
    """On a 10-Q cover ``stale-cover`` means the count predates the quarter's end: never the annual rule."""
    today = market_today()
    sid = _company(db, "QSTL")
    fact = _shares(d=today - timedelta(days=30), tier=Tier.FLAG, flags=["stale-cover"])
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=today)
    assert out["shares_outstanding"].reason == "flagged"
    assert _counts(db, sid)["fact_shares_outstanding"] == 0


@pytest.mark.parametrize(
    "flags", [["annual-statements"], ["annual-cover", "stale-cover"]], ids=["real", "adversarial"]
)
def test_annual_cash_and_burn_still_waits_for_the_steward(db, flags):
    """The rule is for share counts only (operator decision): an annual cash and burn value stays queued."""
    today = _at(300)
    sid = _company(db, "ACSH")
    cash = _cash(d=today - timedelta(days=100), tier=Tier.FLAG, flags=flags).model_copy(
        update={"source": "annual-statements", "statement_currency": "EUR"}
    )
    out = _record(db, sid, ExtractionResult(facts=[_tsm(300, today), cash]), today=today)
    assert out["shares_outstanding"].applied  # the share count beside it is applied
    assert (out["cash_burn"].applied, out["cash_burn"].reason) == (False, "flagged")
    assert _counts(db, sid)["fact_cash_burn"] == 0


def test_an_annual_count_queued_before_the_rule_leaves_the_queue_once_applied(db):
    """A candidate the machine recorded for the same filing before this rule existed stops waiting: the applied
    value has the same date, so the state drops the older-or-equal flag (no row is deleted; History keeps it).
    """
    today = _at(300)
    sid = _company(db, "TSMH")
    fact = _tsm(300, today)
    repo.append_candidate(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        outcome="flag",
        flags=list(fact.flags),
        source=fact.source,
        source_ref=fact.source_ref,
        event_date=fact.event_date,
        shares=fact.value,
        ads_ratio=fact.ads_ratio,
        ads_ratio_status=fact.ads_ratio_status,
    )
    db.commit()
    assert sid in {a.security_id for a in state.awaiting(db, limit=None, asof=today)}
    assert _record(db, sid, ExtractionResult(facts=[fact]), today=today)[
        "shares_outstanding"
    ].applied
    assert sid not in {a.security_id for a in state.awaiting(db, limit=None, asof=today)}
    assert len(_candidates(db, sid, "shares_outstanding")) == 1  # kept, never deleted


def test_an_applied_inline_cover_count_takes_its_period_end_candidate_of_the_same_filing_off_the_queue(
    db,
):
    """W1-AUTO (A1): GOOGL's Q3 share count waited for the steward as a period-end candidate of its 10-Q (no figure,
    ``no-companyfacts``, dated 2026-09-30). The same filing re-extracted from its inline-XBRL cover, which the EPS
    share base confirms: the count is applied, dated by the cover (2026-10-21), and the older candidate stops waiting
    (no row is deleted)."""
    import json as _json

    from ingest.edgar import extract as ex
    from ingest.edgar.converts import clean_filing_text

    fx = Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor" / "inline"
    ref = "https://www.sec.gov/Archives/edgar/data/1652044/000165204426000084/goog-20260930.htm"
    day = date(2026, 11, 26)
    sid = _company(db, "GOGA")
    waiting = _shares(
        ref=ref, d=date(2026, 9, 30), value=None, tier=Tier.FLAG, flags=["no-companyfacts"]
    )
    _record(db, sid, ExtractionResult(facts=[waiting]), today=day)
    assert sid in {a.security_id for a in state.awaiting(db, limit=None, asof=day)}
    raw = (fx / "GOOGL-10q.htm").read_text(encoding="utf-8")
    text = clean_filing_text(raw)
    facts = ex.extract_facts(
        _json.loads((fx / "GOOGL-cf.json").read_text(encoding="utf-8")),
        text,
        text,
        tenq_ref=ref,
        tenk_ref=ref,
        tenq_date=date(2026, 9, 30),
        tenk_date=date(2026, 9, 30),
        tenq_raw=raw,
        tenq_filed=date(2026, 10, 29),
    )
    shares = next(f for f in facts if f.fact_type == "shares_outstanding")
    out = _record(db, sid, ExtractionResult(facts=[shares]), today=day)["shares_outstanding"]
    assert (out.applied, out.reason) == (True, "applied")
    (row,) = _facts(db, "fact_shares_outstanding", sid)
    assert (float(row["shares"]), row["valid_from"], row["ratified_by"]) == (
        12_294_000_000.0,
        date(2026, 10, 21),
        "auto",
    )
    assert sid not in {
        a.security_id
        for a in state.awaiting(db, limit=None, asof=day)
        if a.fact_type == "shares_outstanding"
    }
    st = state.read_state(db, sid, "shares_outstanding", asof=day)
    assert (st.state, st.pending) == (ValueState.FROM_FILING, None)
    assert len(_candidates(db, sid, "shares_outstanding")) == 1  # the waiting one, kept


# --- the same-day annual tie (PR D1): a form switcher's machine 10-q-cover row --------------------------------
#
# BTCT / CURR / EUDA on the fork: a MACHINE row labeled ``10-q-cover`` (citing an old 10-Q URL) dated the same day
# as the 20-F cover's count. The annual result was skipped ``older_than_on_file``, so the annual rules never ran.
# Now it is APPENDED as a new version (never an UPDATE) when the annual rule passes; a flagged annual count stays
# a candidate beside the unchanged shown value; a verified shown value (GFUZ: ``operator``) is never touched.

OLD_10Q_REF = "https://www.sec.gov/Archives/edgar/data/1046179/old-10q.htm"


def _seed_quarterly(db, sid: UUID, d: date, *, by: str | None) -> UUID:
    fid = ingest_shares_outstanding(
        db,
        sid,
        shares=25_000_000_000,
        source="10-q-cover",
        source_ref=OLD_10Q_REF,
        event_date=d,
        ratified_by=by,
        tenant_id=DATA_TENANT_ID,
    )
    db.commit()
    return fid


def test_a_same_day_annual_cover_replaces_the_machines_quarterly_count_by_appending(db):
    today = _at(300)
    fact = _tsm(300, today)
    sid = _company(db, "BTCX")
    old = _seed_quarterly(db, sid, fact.event_date, by="auto")
    before = _counts(db, sid)
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=today)
    o = out["shares_outstanding"]
    assert (o.applied, o.reason) == (True, "applied")
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"] + 1
    rows = _facts(db, "fact_shares_outstanding", sid)
    assert [r["id"] for r in rows] == [old, o.fact_id]  # appended; the old row is kept as it was
    assert (rows[0]["source"], float(rows[0]["shares"])) == ("10-q-cover", 25_000_000_000.0)
    st = state.read_state(db, sid, "shares_outstanding", asof=today)
    assert st.state == ValueState.FROM_FILING
    shown = st.value
    assert (shown["id"], shown["source"], shown["ratified_by"]) == (
        o.fact_id,
        "annual-cover",
        "auto",
    )
    assert (shown["valid_from"], shown["ads_ratio"], shown["ads_ratio_status"]) == (
        fact.event_date,  # the count's own as-of date: same day, never moved
        5,
        "known",
    )
    # idempotent: a re-run appends nothing anywhere
    again = _counts(db, sid)
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=today)
    assert (out["shares_outstanding"].reason, out["shares_outstanding"].written) == (
        "already_on_file",
        False,
    )
    assert _counts(db, sid) == again


def test_a_same_day_flagged_annual_cover_is_a_candidate_and_the_shown_value_stays(db):
    today = _at(300)
    fact = _tsm(300, today)
    fact = fact.model_copy(update={"flags": [*fact.flags, "multi-value-cover"]})
    sid = _company(db, "CURX")
    old = _seed_quarterly(db, sid, fact.event_date, by="auto")
    before = _counts(db, sid)
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=today)
    assert (out["shares_outstanding"].applied, out["shares_outstanding"].reason) == (
        False,
        "flagged",
    )
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"]
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert (cand["source"], "multi-value-cover" in cand["flags"]) == ("annual-cover", True)
    st = state.read_state(db, sid, "shares_outstanding", asof=today)
    assert (st.value["id"], st.value["source"]) == (
        old,
        "10-q-cover",
    )  # the shown value did not change


@pytest.mark.parametrize("by", ["operator", STEWARD], ids=["carried-GFUZ", "steward"])
def test_a_same_day_annual_cover_never_replaces_a_verified_quarterly_value(db, by):
    today = _at(300)
    fact = _tsm(300, today)
    sid = _company(db, "GFZX")
    old = _seed_quarterly(db, sid, fact.event_date, by=by)
    before = _counts(db, sid)
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=today)
    assert (out["shares_outstanding"].applied, out["shares_outstanding"].reason) == (
        False,
        "older_than_on_file",
    )
    after = _counts(db, sid)
    assert after["fact_shares_outstanding"] == before["fact_shares_outstanding"]
    assert _candidates(db, sid, "shares_outstanding") == []
    st = state.read_state(db, sid, "shares_outstanding", asof=today)
    assert (st.state, st.value["id"]) == (ValueState.VERIFIED, old)


def test_a_candidate_carries_the_0229_basis_and_read_day_and_a_repeat_writes_nothing(db):
    """0229: the extractor's ``count_basis_date`` and ``ads_ratio_read_on`` ride onto the candidate; the same result
    again writes no second candidate (the TABLE's rows, not the read), and a changed basis is a new candidate.
    """
    sid = _company(db, "BAS1")
    _list_split(db, sid, date(2026, 5, 4))  # the split the basis names, listed on the same day
    fact = _shares(
        tier=Tier.FLAG,
        flags=["annual-cover"],
        ads_ratio=20,
        ads_ratio_status="known",
        ads_ratio_read_on=date(2026, 4, 30),
        count_basis_date=date(2026, 5, 4),
    )
    first = _record(db, sid, ExtractionResult(facts=[fact]))["shares_outstanding"]
    assert first.written is True
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert (cand["count_basis_date"], cand["ads_ratio_read_on"]) == (
        date(2026, 5, 4),
        date(2026, 4, 30),
    )
    before = _counts(db, sid)
    again = _record(db, sid, ExtractionResult(facts=[fact]))["shares_outstanding"]
    assert (again.written, again.candidate_id) == (False, first.candidate_id)
    assert _counts(db, sid) == before
    moved = fact.model_copy(update={"count_basis_date": None})
    assert _record(db, sid, ExtractionResult(facts=[moved]))["shares_outstanding"].written is True
    assert len(_candidates(db, sid, "shares_outstanding")) == 2


def test_an_applied_value_carries_the_0229_fields(db):
    sid = _company(db, "BAS2")
    _list_split(db, sid, date(2026, 7, 6))
    fact = _shares(count_basis_date=date(2026, 7, 6))
    _record(db, sid, ExtractionResult(facts=[fact]))
    (row,) = _facts(db, "fact_shares_outstanding", sid)
    assert row["count_basis_date"] == date(2026, 7, 6) and row["ads_ratio_read_on"] is None


# --- the basis against the split list (``platform_values.basis``): the listed first session, never the legal date --
#
# Real shapes, modeled with test counts and test factors (the rules read only the dates): a filing that says the split
# "effected on August 17, 2026" (a Monday) with the split listed 2026-08-20 (a Thursday); a Friday legal date
# 2026-09-11 listed Monday 2026-09-14.


def _list_split(
    db, sid: UUID, day: date, old: int = 10, new: int = 1, status: str = "confirmed"
) -> None:
    from repositories import split_repo

    split_repo.append_version(
        db,
        tenant_id=DATA_TENANT_ID,
        security_id=sid,
        key_date=day,
        values={
            "effective_date": day,
            "ratio_from": old,
            "ratio_to": new,
            "status": status,
            "confirmed_via": "auto:sec+polygon" if status == "confirmed" else None,
            "value_source": "sec",
            "valid_from": day,
        },
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()


def _annual_post_split(named: date, **kw):
    """An annual cover count the annual rule applies (statements-agree), stated post-split as of ``named``."""
    d = kw.pop("d", D2)
    return ExtractedFact(
        fact_type="shares_outstanding",
        tier=Tier.FLAG,
        source="annual-cover",
        source_ref=Q2_REF,
        event_date=d,
        value=30_000_000.0,
        note="Annual cover count.",
        flags=["annual-cover", "statements-agree"],
        count_basis_date=named,
        **kw,
    )


def test_a_basis_on_the_legal_date_is_stored_as_the_listed_first_session(db):
    """The reader read 2026-08-17 (the legal date); the list carries 2026-08-20. Stored as is, ``count_scale`` would
    apply the 1-for-10 again (the cap ten times too low). The listed date is stored, and the note says so.
    """
    from domain import ads
    from platform_values.basis import live_splits

    sid = _company(db, "BAS3")
    _list_split(db, sid, date(2026, 8, 20))
    today = date(2026, 11, 27)
    out = _record(
        db,
        sid,
        ExtractionResult(facts=[_annual_post_split(date(2026, 8, 17))]),
        today=today,
    )["shares_outstanding"]
    assert out.applied
    (row,) = _facts(db, "fact_shares_outstanding", sid)
    assert row["count_basis_date"] == date(2026, 8, 20)
    assert "2026-08-17" in row["note"] and "stored as 2026-08-20" in row["note"]
    splits = live_splits(db, sid)
    db.rollback()
    assert ads.count_scale(row, splits, today).k == 1  # the split is in the count, applied once


def test_a_friday_legal_date_moves_to_the_monday_session_on_a_candidate_too(db):
    sid = _company(db, "BAS4")
    _list_split(db, sid, date(2026, 9, 14))
    fact = _annual_post_split(date(2026, 9, 11), ads_ratio=20, ads_ratio_status="known")
    fact = fact.model_copy(update={"flags": ["annual-cover"]})  # not statements-agree: a candidate
    _record(db, sid, ExtractionResult(facts=[fact]), today=date(2026, 11, 27))
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert cand["count_basis_date"] == date(2026, 9, 14)


def test_a_named_date_no_listed_split_is_near_stores_no_basis_and_waits(db):
    """The reader's date (an approval date weeks before the split, say) matches no live split within five sessions:
    no basis is stored, and the count is a flagged candidate, never applied."""
    sid = _company(db, "BAS5")
    _list_split(db, sid, date(2026, 9, 14))
    before = _counts(db, sid)
    out = _record(
        db,
        sid,
        ExtractionResult(facts=[_annual_post_split(date(2026, 8, 3))]),
        today=date(2026, 11, 27),
    )["shares_outstanding"]
    assert (out.applied, out.reason) == (False, "flagged")
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"]
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert cand["count_basis_date"] is None and "count-basis-unread" in cand["flags"]


def test_a_basis_the_list_carries_on_the_same_day_is_stored_as_read(db):
    """SMX's shape: "(post-4.8828125:1 reverse stock split effective February 17, 2026)", listed 2026-02-17."""
    sid = _company(db, "BAS6")
    _list_split(db, sid, date(2026, 2, 17))
    out = _record(
        db,
        sid,
        ExtractionResult(facts=[_annual_post_split(date(2026, 2, 17), d=date(2025, 12, 31))]),
        today=date(2026, 4, 30),
    )["shares_outstanding"]
    assert out.applied
    (row,) = _facts(db, "fact_shares_outstanding", sid)
    assert row["count_basis_date"] == date(2026, 2, 17)


@pytest.mark.parametrize("status", ["confirmed", "needs_review"])
def test_a_count_with_no_filing_and_no_basis_before_a_live_split_is_not_applied(db, status):
    """No filing on file dates the count (no cache), it carries no basis, and a live split (in force, or in review:
    once confirmed it would be applied) falls after its date: ``count_scale`` would put the split on it unwithheld.
    A flagged candidate (``count-basis-open``), never a fact."""
    sid = _company(db, "BAS7")
    _list_split(db, sid, date(2026, 8, 20), status=status)
    before = _counts(db, sid)
    out = _record(db, sid, ExtractionResult(facts=[_shares()]), today=date(2026, 11, 27))[
        "shares_outstanding"
    ]
    assert (out.applied, out.reason) == (False, "flagged")
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"]
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert "count-basis-open" in cand["flags"] and "2026-08-20" in cand["note"]


def test_a_count_dated_after_the_split_or_with_no_split_is_applied_as_before(db):
    sid = _company(db, "BAS8")
    _list_split(db, sid, date(2026, 5, 4))  # before the count's date (2026-06-30)
    assert _record(db, sid, ExtractionResult(facts=[_shares()]), today=date(2026, 11, 27))[
        "shares_outstanding"
    ].applied
    other = _company(db, "BAS9")
    assert _record(db, other, ExtractionResult(facts=[_shares()]), today=date(2026, 11, 27))[
        "shares_outstanding"
    ].applied


# --- S40: a 40-F's own printed cover dates the applied count -----------------------------------------------------


def test_an_applied_40f_count_stores_its_filing_and_listed_acceptance(db, tmp_path):
    """BMM's 40-F carries no inline XBRL and its count has no companyfacts row: before S40 the applied count stored
    no filing and counted from its save. Its own cover prints 80,867,521 as of December 31, 2025, so the filing and
    SEC's listed acceptance are stored (``ingest.shares.cited_text_publication``)."""
    from tests import share_provenance_cache as pv

    c = pv.COVERS["BMM"]
    cache = pv.build(tmp_path, "BMM")
    today = date(2026, 5, 1)
    (fact,) = extract_annual_shares(
        None,
        c.fixture.read_text(encoding="utf-8"),
        annual_ref=c.url,
        annual_form="40-F",
        report_date=date(2025, 12, 31),
        today=today,
        filed=date(2026, 4, 24),
    )
    assert (fact.value, fact.event_date) == (c.shares, c.as_of)
    assert (
        "cover-unconfirmed" in fact.flags
    )  # cover text alone: as if its statements agreed (see above)
    flags = [f if f != "cover-unconfirmed" else "statements-agree" for f in fact.flags]
    fact = fact.model_copy(update={"flags": flags})
    sid = _company(db, "BMMA")
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=today, cache_dir=cache)
    assert out["shares_outstanding"].applied
    (row,) = _facts(db, "fact_shares_outstanding", sid)
    assert (row["source_ref"], row["filing_accession"], row["filing_accepted"]) == (
        c.url,
        c.accession,
        c.accepted_at,
    )


def test_a_count_already_on_file_raises_no_new_basis_candidate(db):
    """Round 2: the basis hold runs only where the count would be written. A count applied before a split was listed,
    read again after it (no filing on file dates it, no basis): it is already on file, so nothing new is raised.
    """
    sid = _company(db, "BASA")
    assert _record(db, sid, ExtractionResult(facts=[_shares()]), today=date(2026, 11, 27))[
        "shares_outstanding"
    ].applied
    _list_split(db, sid, date(2026, 8, 20))
    before = _counts(db, sid)
    out = _record(db, sid, ExtractionResult(facts=[_shares()]), today=date(2026, 11, 27))[
        "shares_outstanding"
    ]
    assert (out.applied, out.reason) == (False, "already_on_file")
    assert _counts(db, sid) == before


def test_a_basis_on_an_announced_split_after_today_is_never_stored(db):
    """Round 2: the listed first session is after today (an announced split): a basis never lies after today, so none
    is stored and the count waits for the steward."""
    sid = _company(db, "BASB")
    _list_split(db, sid, date(2026, 12, 1), status="announced")
    out = _record(
        db,
        sid,
        ExtractionResult(facts=[_annual_post_split(date(2026, 11, 25))]),
        today=date(2026, 11, 27),
    )["shares_outstanding"]
    assert (out.applied, out.reason) == (False, "flagged")
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert cand["count_basis_date"] is None and "count-basis-unread" in cand["flags"]
    assert "after today" in cand["note"]


# --- round 3: after the announced split takes effect, the machine revisits the count ------------------------------

ANNOUNCED, NAMED = date(2026, 12, 1), date(2026, 11, 25)
BEFORE, AFTER = date(2026, 11, 27), date(2026, 12, 3)


def _versions(db, sid: UUID) -> list[dict]:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            "SELECT shares, valid_from, count_basis_date, filing_accepted, ratified_by FROM fact_shares_outstanding "
            "WHERE security_id = %s ORDER BY recorded_at",
            (sid,),
        )
        rows = list(cur.fetchall())
    db.rollback()
    return rows


def test_a_held_count_is_written_with_the_listed_basis_once_its_split_is_in_force(db):
    """Held while the split is ahead (no fact); once its first session has passed, the same reading settles to the
    listed date and is applied."""
    sid = _company(db, "BASC")
    _list_split(db, sid, ANNOUNCED, status="announced")
    result = ExtractionResult(facts=[_annual_post_split(NAMED)])
    first = _record(db, sid, result, today=BEFORE)["shares_outstanding"]
    assert (first.applied, first.reason) == (False, "flagged")
    assert _versions(db, sid) == []
    second = _record(db, sid, result, today=AFTER)["shares_outstanding"]
    assert (second.applied, second.reason) == (True, "applied")
    (row,) = _versions(db, sid)
    assert row["count_basis_date"] == ANNOUNCED


def _stored_no_basis(db, sid: UUID, by: str) -> None:
    """The filing's count on file with no basis, as a write before round 3 left it (a direct-input contract: the
    same filing, count and date)."""
    ingest_shares_outstanding(
        db,
        sid,
        shares=30_000_000.0,
        source="annual-cover",
        source_ref=Q2_REF,
        event_date=D2,
        ratified_by=by,
        tenant_id=DATA_TENANT_ID,
        filing_accession="0000000007-26-000002",
        filing_accepted=datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc),
    )
    db.commit()


@pytest.mark.parametrize(
    "by",
    ["auto", "steward@example.test", "operator"],
    ids=["machine", "steward-approved", "carried"],
)
def test_a_count_on_file_with_no_basis_is_never_written_again_but_flagged_once(db, by):
    """The operator's rule: the machine re-saves nothing; a person fixes it. Whoever wrote the stored no-basis count,
    the fact table is unchanged and one flagged candidate (``count-basis-open``) asks for the steward's Fix; a re-run
    writes nothing."""
    sid = _company(db, "BASF")
    _list_split(db, sid, ANNOUNCED, status="announced")
    _stored_no_basis(db, sid, by)
    before = _counts(db, sid)
    result = ExtractionResult(facts=[_annual_post_split(NAMED)])
    out = _record(db, sid, result, today=AFTER)["shares_outstanding"]
    assert (out.applied, out.reason, out.written) == (False, "flagged", True)
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"]
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert "count-basis-open" in cand["flags"]
    assert "no share basis" in cand["note"] and "Fix" in cand["note"]
    again = _record(db, sid, result, today=AFTER)["shares_outstanding"]
    assert (again.reason, again.written) == ("flagged", False)
    assert len(_candidates(db, sid, "shares_outstanding")) == 1
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"]


def test_a_no_basis_count_on_file_under_another_url_form_is_flagged_once(db):
    """The same filing stored under its index URL with no basis, read again by its document URL naming the split's
    basis: never written again, and the steward is asked for a Fix, as for the same URL."""
    sid = _company(db, "BASU")
    _list_split(db, sid, ANNOUNCED, status="announced")
    ingest_shares_outstanding(
        db,
        sid,
        shares=30_000_000.0,
        source="annual-cover",
        source_ref=FIX_URL,
        event_date=D2,
        ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
    )
    db.commit()
    before = _counts(db, sid)
    fact = _annual_post_split(NAMED).model_copy(update={"source_ref": FILING_URL})
    out = _record(db, sid, ExtractionResult(facts=[fact]), today=AFTER)["shares_outstanding"]
    assert (out.applied, out.reason, out.written) == (False, "flagged", True)
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"]
    (cand,) = _candidates(db, sid, "shares_outstanding")
    assert "count-basis-open" in cand["flags"]


def test_a_stewards_value_of_the_same_date_from_another_filing_stays_shown(db):
    """The review's case: the machine's own no-basis count of this filing, and a steward's value of the same date
    from ANOTHER filing, shown. The machine runs after the split: nothing is written, so the steward's value is
    still the one shown."""
    sid = _company(db, "BASG")
    _list_split(db, sid, ANNOUNCED, status="announced")
    _stored_no_basis(db, sid, "auto")
    shown = ingest_shares_outstanding(
        db,
        sid,
        shares=3_000_000.0,
        source="ratified",
        source_ref="https://www.sec.gov/Archives/edgar/data/7/0009-other.htm",
        event_date=D2,
        ratified_by="steward@example.test",
        tenant_id=DATA_TENANT_ID,
        count_basis_date=ANNOUNCED,
    )
    db.commit()
    assert state.read_state(db, sid, "shares_outstanding", asof=AFTER).value["id"] == shown
    db.rollback()
    before = _counts(db, sid)
    _record(db, sid, ExtractionResult(facts=[_annual_post_split(NAMED)]), today=AFTER)
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"]
    assert state.read_state(db, sid, "shares_outstanding", asof=AFTER).value["id"] == shown
    db.rollback()


def test_a_stored_basis_is_never_restated_by_the_machine(db):
    """A basis on file is a statement (here the steward's "pre-split"): the machine never overrides it."""
    sid = _company(db, "BASE")
    _list_split(db, sid, ANNOUNCED, status="announced")
    ingest_shares_outstanding(
        db,
        sid,
        shares=30_000_000.0,
        source="annual-cover",
        source_ref=Q2_REF,
        event_date=D2,
        ratified_by="steward@example.test",
        tenant_id=DATA_TENANT_ID,
        count_basis_date=D2,
    )
    db.commit()
    before = _counts(db, sid)
    out = _record(db, sid, ExtractionResult(facts=[_annual_post_split(NAMED)]), today=AFTER)[
        "shares_outstanding"
    ]
    assert (out.applied, out.reason) == (False, "already_on_file")
    assert _counts(db, sid)["fact_shares_outstanding"] == before["fact_shares_outstanding"]
    assert _candidates(db, sid, "shares_outstanding") == []  # already on file, nothing to say


# --- a decided reading never comes back ------------------------------------------------------------------------------


@pytest.mark.parametrize("decide", ["dismiss", "correct", "approve"])
def test_a_decided_reading_is_not_queued_again_until_its_decision_is_undone(db, decide):
    """The steward closes the flagged reading (dismiss, or a Fix that closes it); a "nothing" read comes between; the
    same reading again appends NOTHING (the table's rows, not the read). Undo the decision (WB#1): the same reading
    queues again, once."""
    from platform_values import steward

    sid = _company(db, "DSMX")
    only_shares = {"fact_types": ("shares_outstanding",)}
    reading = ExtractionResult(facts=[_shares(tier=Tier.FLAG, flags=["dual-class"])])
    first = _record(db, sid, reading, **only_shares)["shares_outstanding"]
    assert (first.reason, first.written) == ("flagged", True)
    db.rollback()
    if decide == "dismiss":
        did = steward.dismiss(db, first.candidate_id, by=STEWARD, reason="dual class", wait_s=0)
    elif decide == "approve":
        did = steward.approve(
            db,
            first.candidate_id,
            by=STEWARD,
            wait_s=0,
            cache_dir=Path("does-not-exist"),
            note="test: the filing cover states this count; vendor agrees",
        )
    else:
        did = steward.correct(
            db,
            sid,
            "shares_outstanding",
            {"shares": 29_000_000},
            source_ref=Q2_REF,
            event_date=D2,
            by=STEWARD,
            candidate_id=first.candidate_id,
            wait_s=0,
            cache_dir=Path("does-not-exist"),
            note="test: the filing cover states this count; vendor agrees",
        )
    nothing = _record(
        db, sid, ExtractionResult(facts=[], empty_reason="cover-not-located"), **only_shares
    )["shares_outstanding"]
    assert (nothing.reason, nothing.written) == ("nothing_found", True)
    before = _counts(db, sid)
    again = _record(db, sid, reading, **only_shares)["shares_outstanding"]
    assert (again.written, again.candidate_id) == (False, first.candidate_id)
    assert again.decided_action == decide  # the outcome names the decision, never "awaits you"
    assert _counts(db, sid) == before
    db.rollback()
    steward.undo(db, did.decision_id, by=STEWARD, wait_s=0)
    before = _counts(db, sid)
    requeued = _record(db, sid, reading, **only_shares)["shares_outstanding"]
    assert (requeued.reason, requeued.written, requeued.decided_action) == ("flagged", True, None)
    assert requeued.candidate_id != first.candidate_id
    assert _counts(db, sid)["extraction_candidate"] == before["extraction_candidate"] + 1


def test_a_dismissed_nothing_does_not_suppress_a_later_identical_nothing(db):
    """Only a FLAG reading a person decided stays closed (``decided_candidates_for`` reads flags only). A dismissal of
    a "nothing" candidate (``steward.dismiss`` takes any candidate) decides no later read: after a flagged reading came
    between, the same "nothing" read is recorded again (the table's rows, not the read)."""
    from platform_values import steward

    sid = _company(db, "DSNO")
    only_shares = {"fact_types": ("shares_outstanding",)}
    empty = ExtractionResult(facts=[], empty_reason="cover-not-located")
    first = _record(db, sid, empty, **only_shares)["shares_outstanding"]
    assert (first.reason, first.written) == ("nothing_found", True)
    db.rollback()
    steward.dismiss(db, first.candidate_id, by=STEWARD, reason="no cover yet", wait_s=0)
    flagged = ExtractionResult(facts=[_shares(tier=Tier.FLAG, flags=["dual-class"])])
    between = _record(db, sid, flagged, **only_shares)["shares_outstanding"]
    assert (between.reason, between.written) == ("flagged", True)
    before = _counts(db, sid)
    again = _record(db, sid, empty, **only_shares)["shares_outstanding"]
    assert (again.reason, again.written) == ("nothing_found", True)
    assert again.candidate_id != first.candidate_id
    assert _counts(db, sid)["extraction_candidate"] == before["extraction_candidate"] + 1


def test_the_newest_candidate_decided_is_named_when_the_same_reading_comes_again(db):
    """The same flagged reading right after the steward dismissed it (it is still the NEWEST candidate): nothing is
    written, and the outcome names the dismissal rather than saying the reading awaits. Undecided, it names none.
    """
    from platform_values import steward

    sid = _company(db, "DSNW")
    only_shares = {"fact_types": ("shares_outstanding",)}
    reading = ExtractionResult(facts=[_shares(tier=Tier.FLAG, flags=["dual-class"])])
    first = _record(db, sid, reading, **only_shares)["shares_outstanding"]
    waiting = _record(db, sid, reading, **only_shares)["shares_outstanding"]
    assert (waiting.written, waiting.decided_action) == (False, None)
    db.rollback()
    steward.dismiss(db, first.candidate_id, by=STEWARD, reason="dual class", wait_s=0)
    before = _counts(db, sid)
    again = _record(db, sid, reading, **only_shares)["shares_outstanding"]
    assert (again.written, again.candidate_id, again.decided_action) == (
        False,
        first.candidate_id,
        "dismiss",
    )
    assert _counts(db, sid) == before


def test_an_older_decided_reading_read_again_beside_a_waiting_flag_names_its_decision_only(db):
    """X is dismissed; a different reading Y is flagged and waits; X is read again. Nothing is written, the outcome
    names X's dismissal (THIS reading is not queued again), and Y still waits: the signal says nothing about the
    queue as a whole."""
    from platform_values import steward

    sid = _company(db, "DSXY")
    only_shares = {"fact_types": ("shares_outstanding",)}
    x = ExtractionResult(facts=[_shares(tier=Tier.FLAG, flags=["dual-class"])])
    y = ExtractionResult(facts=[_shares(tier=Tier.FLAG, flags=["dual-class"], value=31_000_000.0)])
    first = _record(db, sid, x, **only_shares)["shares_outstanding"]
    db.rollback()
    steward.dismiss(db, first.candidate_id, by=STEWARD, reason="dual class", wait_s=0)
    waiting = _record(db, sid, y, **only_shares)["shares_outstanding"]
    assert (waiting.reason, waiting.written, waiting.decided_action) == ("flagged", True, None)
    before = _counts(db, sid)
    again = _record(db, sid, x, **only_shares)["shares_outstanding"]
    assert (again.reason, again.written, again.candidate_id, again.decided_action) == (
        "flagged",
        False,
        first.candidate_id,
        "dismiss",
    )
    assert _counts(db, sid) == before
    st = state.read_state(db, sid, "shares_outstanding")
    db.rollback()
    assert st.awaiting is not None and st.awaiting["id"] == waiting.candidate_id  # Y still waits


# --- a pinned company is offered each newer filing once ---------------------------------------------------------------

Q3_REF = "https://www.sec.gov/Archives/edgar/data/7/0003-q3.htm"
D3 = date(2026, 9, 30)
_NOTE = "test: the filing cover states this count; vendor agrees"


def _pinned_with_a_stewards_value(db, ticker: str) -> UUID:
    """A company whose shown share count is the steward's Fix of the Q2 filing, then pinned."""
    from platform_values import steward

    sid = _company(db, ticker)
    steward.correct(
        db,
        sid,
        "shares_outstanding",
        {"shares": 29_000_000},
        source_ref=Q2_REF,
        event_date=D2,
        by=STEWARD,
        wait_s=0,
        cache_dir=Path("does-not-exist"),
        note=_NOTE,
    )
    steward.pin(db, sid, "shares_outstanding", by=STEWARD, wait_s=0)
    return sid


def _queued_refs(db, sid: UUID) -> list[str]:
    rows = [
        a.candidate["source_ref"] for a in state.awaiting(db, limit=None) if a.security_id == sid
    ]
    db.rollback()
    return rows


def test_a_pinned_companys_filing_on_file_or_older_writes_nothing(db):
    """A re-read of the filing shown, or of an older one, is never offered: Approve would refuse it."""
    sid = _pinned_with_a_stewards_value(db, "PNOF")
    only_shares = {"fact_types": ("shares_outstanding",)}
    before = _counts(db, sid)
    on_file = _record(db, sid, ExtractionResult(facts=[_shares()]), **only_shares)
    older = _record(
        db, sid, ExtractionResult(facts=[_shares(ref=Q1_REF, d=D1, value=5.0)]), **only_shares
    )
    assert (on_file["shares_outstanding"].reason, older["shares_outstanding"].reason) == (
        "already_on_file",
        "older_than_on_file",
    )
    assert _counts(db, sid) == before
    assert _queued_refs(db, sid) == []


def test_a_pinned_companys_newer_filing_waits_once_through_alternating_re_reads(db):
    """The newer reading waits; re-reads of it and of the filing on file, in any order, append nothing and never
    take it off the queue (the table's rows, not the read)."""
    sid = _pinned_with_a_stewards_value(db, "PNAL")
    only_shares = {"fact_types": ("shares_outstanding",)}
    newer = ExtractionResult(facts=[_shares(ref=Q3_REF, d=D3, value=31_000_000.0)])
    first = _record(db, sid, newer, **only_shares)["shares_outstanding"]
    assert (first.reason, first.written) == ("pinned", True)
    before = _counts(db, sid)
    for _ in range(2):
        _record(db, sid, ExtractionResult(facts=[_shares()]), **only_shares)
        again = _record(db, sid, newer, **only_shares)["shares_outstanding"]
        assert (again.reason, again.written, again.candidate_id) == (
            "pinned",
            False,
            first.candidate_id,
        )
        assert _queued_refs(db, sid) == [Q3_REF]
    assert _counts(db, sid) == before


def test_a_pinned_filing_the_steward_dismissed_is_not_offered_again_even_read_differently(db):
    from platform_values import steward

    sid = _pinned_with_a_stewards_value(db, "PNDS")
    only_shares = {"fact_types": ("shares_outstanding",)}
    first = _record(
        db, sid, ExtractionResult(facts=[_shares(ref=Q3_REF, d=D3, value=31e6)]), **only_shares
    )["shares_outstanding"]
    db.rollback()
    steward.dismiss(db, first.candidate_id, by=STEWARD, reason="cover is stale", wait_s=0)
    before = _counts(db, sid)
    reread = ExtractionResult(facts=[_shares(ref=Q3_REF, d=D3, value=32e6)])
    again = _record(db, sid, reread, **only_shares)["shares_outstanding"]
    assert (again.written, again.candidate_id, again.decided_action) == (
        False,
        first.candidate_id,
        "dismiss",
    )
    assert _counts(db, sid) == before


def test_a_pinned_filing_hidden_behind_an_older_flag_is_offered_again(db):
    """A newer filing offered earlier, then superseded by a flag on an older date (written before this rule): its
    re-read offers it again, once, so it is back in the queue."""
    sid = _pinned_with_a_stewards_value(db, "PNHD")
    only_shares = {"fact_types": ("shares_outstanding",)}
    newer = ExtractionResult(facts=[_shares(ref=Q3_REF, d=D3, value=31e6)])
    first = _record(db, sid, newer, **only_shares)["shares_outstanding"]
    repo.append_candidate(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        outcome="flag",
        flags=["pinned"],
        source="10-q-cover",
        source_ref=Q1_REF,
        event_date=D1,
        shares=5,
    )
    db.commit()
    assert _queued_refs(db, sid) == []
    again = _record(db, sid, newer, **only_shares)["shares_outstanding"]
    assert again.written and again.candidate_id != first.candidate_id
    assert _queued_refs(db, sid) == [Q3_REF]
    once_more = _record(db, sid, newer, **only_shares)["shares_outstanding"]
    assert (once_more.written, once_more.candidate_id) == (False, again.candidate_id)
