"""Stale companies (migration 0232, ``platform_values.stale`` and ``steward.stale_decide`` / ``stale_reopen``), from
real rows.

The machine proposes a reason from a Form 15 or Form 25 in the company's stored filing index and the proposal changes
nothing; the steward's keep, withhold and successor each have a reopen that restores the queue and the shown count; a
decision applies only to the count it was made on, so a newer count ends it with no timer; a decision closes a
stale-only audit finding and leaves any other open. Every write is counted on the TABLE, not only the read.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). A steward action commits on its own
connection and must start with no open transaction, so every seed is committed first.
"""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest

from app import auth
from domain.market_time import market_today
from domain.platform_values import ValueState
from domain.scopes import DATA_TENANT_ID
from ingest.shares import ingest_shares_outstanding
from platform_values import flags, stale, state, steward, user_view
from platform_values.steward import PlatformValueConflict, PlatformValueInvalid
from repositories import platform_value_repo as repo
from repositories import stale_company_repo as stale_repo

STEWARD = "steward@stale.test"
OLD_REF = "https://www.sec.gov/Archives/edgar/data/7/000000000724000001/q.htm"
NEW_REF = "https://www.sec.gov/Archives/edgar/data/7/000000000726000002/q.htm"
F15_URL = "https://www.sec.gov/Archives/edgar/data/7/000000000724000009/"


# --- pure rules ---------------------------------------------------------------------------------------------------


def _filing(form: str, filed: date, acc: str = "0000000007-24-000009") -> dict:
    return {"form": form, "filed": filed, "accession": acc, "source_ref": F15_URL}


def test_propose_prefers_a_form_15_to_a_form_25_and_skips_one_filed_before_the_count():
    count = date(2024, 3, 31)
    f25 = _filing("25-NSE", date(2024, 6, 1), "a")
    f15 = _filing("15-12G", date(2024, 6, 11), "b")
    early = _filing("15-12B", date(2019, 1, 2), "c")
    p = stale.propose([f15, f25, early], count)
    assert (p.reason, p.form, p.filed, p.accession, p.url) == (
        "deregistered",
        "15-12G",
        date(2024, 6, 11),
        "b",
        F15_URL,
    )
    assert stale.propose([f25], count).reason == "delisted"
    assert stale.propose([early], count) is None  # it kept reporting after that one
    assert stale.propose([early], None).form == "15-12B"  # no count shown: any counts
    assert stale.propose([_filing("15F-12G", date(2024, 7, 1))], count).reason == "deregistered"
    assert stale.propose([_filing("10-Q", date(2024, 7, 1))], count) is None


def test_stale_only_key_reads_an_audit_note_that_names_only_stale_18m():
    assert stale.stale_only_key(
        "Audit: [key 0a1b2c3d4e5f] stale-18m: as of 2024-03-31, 900 days"
    ) == ("0a1b2c3d4e5f")
    two = "Audit: [key 0a1b2c3d4e5f] stale-18m: as of 2024-03-31 | carried-v1: a V1 value"
    assert stale.stale_only_key(two) is None
    assert stale.stale_only_key("Audit: carried-v1: x") is None
    assert stale.stale_only_key("the cover says 5") is None
    note = stale.finding_close_note("0a1b2c3d4e5f", "keep", "deregistered", "Form 15 in 2024")
    assert note.startswith(
        "Audit: [key 0a1b2c3d4e5f] "
    )  # the next audit's kept_match reads the key


def test_a_standing_row_applies_only_to_its_own_count():
    row = {"action": "keep", "count_fact_id": "f1"}
    assert stale.applying(row, {"id": "f1"}) is row
    assert (
        stale.applying(row, {"id": "f2"}) is None
    )  # a newer count: the decision no longer applies
    assert stale.applying({"action": "reopen", "count_fact_id": None}, None) is None
    none_row = {"action": "keep", "count_fact_id": None}
    assert stale.applying(none_row, None) is none_row
    assert stale.applying(none_row, {"id": "f1"}) is None


# --- real rows --------------------------------------------------------------------------------------------------


def _company(db, ticker: str = "GONE", cik: str = "0000000007") -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp", cik, date(2020, 1, 1)),
        )
    db.commit()
    return sid


def _count(db, sid: UUID, d: date, n: float = 12_000_000, ref: str = OLD_REF) -> UUID:
    fid = ingest_shares_outstanding(
        db,
        sid,
        shares=n,
        source="cover",
        source_ref=ref,
        event_date=d,
        ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
    )
    db.commit()
    return fid


def _index(db, sid: UUID, form: str, filed: date, acc: str = "0000000007-24-000009") -> None:
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO fact_filing_index (tenant_id, security_id, form, accession, filed, source_ref, "
            "valid_from) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (DATA_TENANT_ID, sid, form, acc, filed, F15_URL, filed),
        )
    db.commit()


def _rows(db) -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM stale_company_decision")
        n = cur.fetchone()["n"]
    db.rollback()
    return n


def _read(db, fn, *args, **kwargs):
    db.rollback()
    try:
        return fn(db, *args, **kwargs)
    finally:
        db.rollback()


def _stale_one(db, sid: UUID) -> stale.StaleCompany:
    return next(c for c in _read(db, stale.stale_companies) if c.security_id == sid)


@pytest.fixture
def gone(db):
    """A company whose last count is 700 days old and which filed a Form 15 after it."""
    today = market_today()
    sid = _company(db)
    count_day = today - timedelta(days=700)
    fid = _count(db, sid, count_day)
    _index(db, sid, "15-12G", count_day + timedelta(days=60))
    return {"sid": sid, "fid": fid, "count_day": count_day, "today": today}


def test_a_cached_form_15_proposes_deregistered_and_the_proposal_changes_nothing(db, gone):
    sid = gone["sid"]
    rows = _rows(db)
    c = _stale_one(db, sid)
    assert c.kind == "to_decide"
    assert (c.proposal.reason, c.proposal.form, c.proposal.accession) == (
        "deregistered",
        "15-12G",
        "0000000007-24-000009",
    )
    assert c.standing is None and c.age_days == 700
    # nothing was written, the count is still shown, and the queue still lists it past the age limit
    assert _rows(db) == rows
    st = _read(db, state.read_state, sid, "shares_outstanding")
    assert st.meter_value["id"] == gone["fid"] and not st.withheld
    assert sid in _read(db, state.aged_share_counts)


def test_keep_takes_the_company_out_of_the_queue_and_reopen_puts_it_back(db, gone):
    sid = gone["sid"]
    out = steward.stale_decide(
        db, sid, action="keep", reason="deregistered", note="Form 15 filed; final", by=STEWARD
    )
    assert _rows(db) == 1
    row = _read(db, stale_repo.row, out.decision_id)
    assert (row["action"], row["reason"], row["count_fact_id"], row["decided_by"]) == (
        "keep",
        "deregistered",
        gone["fid"],
        STEWARD,
    )
    assert (row["evidence_form"], row["evidence_accession"], row["tenant_id"]) == (
        "15-12G",
        "0000000007-24-000009",
        DATA_TENANT_ID,
    )
    assert sid not in _read(db, state.aged_share_counts)
    assert _read(db, state.read_state, sid, "shares_outstanding").meter_value["id"] == gone["fid"]
    c = _stale_one(db, sid)
    assert c.kind == "decided" and c.standing["id"] == out.decision_id  # visible, never dropped

    # a second decision is refused while one stands, and writes nothing (the table, not the read)
    with pytest.raises(PlatformValueConflict) as e:
        steward.stale_decide(db, sid, action="keep", reason="deregistered", note="x", by=STEWARD)
    assert e.value.kind == "stale_already_decided"
    assert _rows(db) == 1

    steward.stale_reopen(db, out.decision_id, by=STEWARD)
    assert _rows(db) == 2
    assert sid in _read(db, state.aged_share_counts)
    assert _stale_one(db, sid).kind == "to_decide"
    with pytest.raises(PlatformValueConflict) as e:
        steward.stale_reopen(db, out.decision_id, by=STEWARD)
    assert e.value.kind == "stale_not_standing"
    assert _rows(db) == 2


def test_withhold_shows_no_count_to_any_meter_or_user_and_reopen_shows_it_again(db, gone):
    sid = gone["sid"]
    out = steward.stale_decide(
        db, sid, action="withhold", reason="deregistered", note="too old to use", by=STEWARD
    )
    st = _read(db, state.read_state, sid, "shares_outstanding")
    assert st.withheld and st.meter_value is None
    assert st.value["id"] == gone["fid"]  # the writers still see the picked count
    assert sid not in _read(db, state.aged_share_counts)
    seen = _read(db, user_view.values_for, [sid], user_id=uuid4())[sid].shares
    assert (seen.state, seen.reason, seen.value) == (ValueState.NO_VALUE, "withheld", None)
    assert "withheld" in seen.label

    steward.stale_reopen(db, out.decision_id, by=STEWARD, note="reconsidered")
    st = _read(db, state.read_state, sid, "shares_outstanding")
    assert not st.withheld and st.meter_value["id"] == gone["fid"]


def test_withhold_needs_a_count_and_every_decision_needs_a_permanent_reason_and_a_note(db, gone):
    sid = gone["sid"]
    for kwargs, kind in (
        ({"action": "keep", "reason": "late_filer", "note": "x"}, "stale_needs_permanent"),
        ({"action": "keep", "reason": "deregistered", "note": "  "}, "stale_blank_note"),
        ({"action": "successor", "reason": "succeeded", "note": "x"}, "stale_no_successor"),
        (
            {"action": "keep", "reason": "deregistered", "note": "x", "successor_ticker": "NEW"},
            "stale_successor_reason",
        ),
        ({"action": "erase", "reason": "deregistered", "note": "x"}, "stale_bad_action"),
    ):
        with pytest.raises(PlatformValueInvalid) as e:
            steward.stale_decide(db, sid, by=STEWARD, **kwargs)
        assert e.value.kind == kind
    assert _rows(db) == 0


def test_a_current_count_is_refused_and_nothing_is_written(db):
    sid = _company(db, "LIVE")
    _count(db, sid, market_today() - timedelta(days=40))
    with pytest.raises(PlatformValueConflict) as e:
        steward.stale_decide(db, sid, action="keep", reason="delisted", note="x", by=STEWARD)
    assert e.value.kind == "stale_not_stale"
    assert _rows(db) == 0


def test_successor_resolves_an_exact_master_match_and_keeps_text_otherwise(db, gone):
    sid = gone["sid"]
    heir = _company(db, "HEIR", cik="0000000099")
    out = steward.stale_decide(
        db,
        sid,
        action="successor",
        reason="succeeded",
        note="merged into HEIR",
        successor_ticker="heir",
        successor_cik="99",
        by=STEWARD,
    )
    row = _read(db, stale_repo.row, out.decision_id)
    assert (row["successor_security_id"], row["successor_ticker"], row["successor_cik"]) == (
        heir,
        "HEIR",
        "0000000099",
    )
    assert row["evidence_form"] is None  # the proposal said deregistered, not succeeded
    steward.stale_reopen(db, out.decision_id, by=STEWARD)
    # a ticker the master does not hold is stored as typed, unresolved (never a fuzzy match)
    out = steward.stale_decide(
        db,
        sid,
        action="successor",
        reason="succeeded",
        note="spun into a private company",
        successor_ticker="HEIRX",
        by=STEWARD,
    )
    row = _read(db, stale_repo.row, out.decision_id)
    assert (row["successor_security_id"], row["successor_ticker"]) == (None, "HEIRX")
    # the company keeps its own prices, cards and facts: nothing is re-pointed
    st = _read(db, state.read_state, sid, "shares_outstanding")
    assert st.meter_value["id"] == gone["fid"]


def test_a_newer_count_ends_the_decision_by_itself(db, gone):
    sid = gone["sid"]
    steward.stale_decide(
        db, sid, action="withhold", reason="deregistered", note="final", by=STEWARD
    )
    newer = _count(db, sid, gone["today"] - timedelta(days=20), 13_000_000, ref=NEW_REF)
    st = _read(db, state.read_state, sid, "shares_outstanding")
    assert not st.withheld and st.meter_value["id"] == newer
    assert all(c.security_id != sid for c in _read(db, stale.stale_companies))
    assert _rows(db) == 1  # nothing was written to end it


def test_a_temporary_reason_labels_the_queue_row_and_clears_with_a_newer_count(db, gone):
    sid = gone["sid"]
    steward.stale_decide(db, sid, action="reason", reason="late_filer", by=STEWARD)
    aged = _read(db, state.aged_share_counts)
    assert aged[sid].stale_reason == "late_filer"
    assert _stale_one(db, sid).kind == "no_reason"  # the steward's word beats the proposal
    _count(db, sid, gone["today"] - timedelta(days=600), ref=NEW_REF)  # newer, still old
    assert _read(db, state.aged_share_counts)[sid].stale_reason is None


def _steward_user(db) -> UUID:
    wid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, name, kind) VALUES (%s, 'stale steward', 'workspace')", (wid,)
        )
    uid = auth.create_user(
        db,
        email=f"s{uuid4().hex[:6]}@stale.test",
        display_name="S",
        password="correct horse battery",
        role="super_admin",
        workspace_id=wid,
    )
    db.commit()
    return uid


def _finding(db, uid: UUID, sid: UUID, note: str) -> UUID:
    raised = flags.raise_audit_finding(
        db, steward_user_id=uid, security_id=sid, value_type="shares_outstanding", note=note
    )
    db.commit()
    return raised.flag["id"]


def test_a_decision_closes_only_a_stale_only_audit_finding_on_its_count(db, gone):
    sid = gone["sid"]
    uid = _steward_user(db)
    stale_only = _finding(db, uid, sid, "Audit: [key 0a1b2c3d4e5f] stale-18m: as of then")
    out = steward.stale_decide(
        db, sid, action="keep", reason="deregistered", note="Form 15 filed", by=STEWARD
    )
    assert out.closed_findings == (stale_only,)
    closed = _read(db, flags.for_company, sid, origin="audit").closed
    assert [(f["id"], f["outcome"]) for f in closed] == [(stale_only, "kept")]
    assert closed[0]["outcome_note"].startswith("Audit: [key 0a1b2c3d4e5f] ")
    # a reopen leaves the closed finding as it is (the company page reopens it)
    steward.stale_reopen(db, out.decision_id, by=STEWARD)
    other = _finding(
        db, uid, sid, "Audit: [key 111111111111] stale-18m: as of then | carried-v1: V1"
    )
    out = steward.stale_decide(
        db, sid, action="keep", reason="deregistered", note="again", by=STEWARD
    )
    assert out.closed_findings == ()
    still = _read(db, flags.for_company, sid, origin="audit").open
    assert [f["id"] for f in still] == [other]


def test_a_company_with_no_current_count_is_listed_and_keep_drops_its_queue_item(db):
    sid = _company(db, "NOCT")
    repo.append_candidate(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        outcome="flag",
        flags=["no-current-sec-count"],
        source="cover",
        source_ref=OLD_REF,
        event_date=market_today() - timedelta(days=900),
    )
    db.commit()
    _index(db, sid, "25-NSE", market_today() - timedelta(days=800))
    from app.routers.admin_platform_values import _queue_rows

    def queued() -> bool:
        return any(r.security_id == sid and r.shares is not None for r in _read(db, _queue_rows))

    assert queued()  # its value-less candidate waits in the share-count queue
    c = _stale_one(db, sid)
    assert (c.kind, c.proposal.reason, c.age_days) == ("to_decide", "delisted", None)
    with pytest.raises(PlatformValueInvalid) as e:
        steward.stale_decide(db, sid, action="withhold", reason="delisted", note="x", by=STEWARD)
    assert e.value.kind == "stale_nothing_to_withhold"
    out = steward.stale_decide(
        db, sid, action="keep", reason="delisted", note="left the exchange", by=STEWARD
    )
    row = _read(db, stale_repo.row, out.decision_id)
    assert (row["count_fact_id"], row["count_valid_from"]) == (None, None)
    assert _stale_one(db, sid).kind == "decided"
    assert not queued()  # staleness has one home: the decided company leaves the queue
    steward.stale_reopen(db, out.decision_id, by=STEWARD)
    assert queued()


def test_the_stale_read_runs_a_fixed_number_of_statements(db, gone, monkeypatch):
    import psycopg

    seen: list[str] = []
    real = psycopg.Cursor.execute

    def counting(self, query, *args, **kwargs):
        seen.append(str(query)[:60])
        return real(self, query, *args, **kwargs)

    db.rollback()
    monkeypatch.setattr(psycopg.Cursor, "execute", counting)
    stale.stale_companies(db)
    db.rollback()
    one = len(seen)
    monkeypatch.setattr(psycopg.Cursor, "execute", real)
    for i in range(3):
        sid = _company(db, f"OLD{i}")
        _count(db, sid, gone["today"] - timedelta(days=800 + i))
        _index(
            db, sid, "15-12B", gone["today"] - timedelta(days=700), acc=f"0000000007-24-00010{i}"
        )
    seen.clear()
    monkeypatch.setattr(psycopg.Cursor, "execute", counting)
    assert len(stale.stale_companies(db)) >= 4
    db.rollback()
    assert len(seen) == one, seen
