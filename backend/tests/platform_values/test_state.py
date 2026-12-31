"""V2 W2a: the state read of a platform value (``platform_values.state``) and its repository
(``repositories.platform_value_repo``), from real rows.

The state of a company's share count or cash/burn is derived ONCE (``domain.platform_values.derive_state``) from:
the value the meters show (the data tenant's per-filing rows through the same point-in-time accessor, then the one
pick), the newest candidate, the standing steward decision on it, and the newest pin event. A row stored under a
workspace is never read; an undone approve falls back to the earlier value and reopens its candidate.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). Every test commits what it reads (the
state read builds its own point-in-time view on the same connection) and the next test's fixture empties the tables.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from db.bitemporal import append_fact
from domain.platform_values import ValueState
from domain.scopes import DATA_TENANT_ID
from ingest.cash_burn import ingest_cash_burn
from ingest.shares import ingest_shares_outstanding
from platform_values import state
from repositories import platform_value_repo as repo
from tests.workspaces import new_workspace

STEWARD = "steward@example.test"
OLD_REF = "https://www.sec.gov/Archives/edgar/data/7/0001-q1.htm"
NEW_REF = "https://www.sec.gov/Archives/edgar/data/7/0002-q2.htm"
D1, D2 = date(2026, 3, 31), date(2026, 6, 30)
T0 = datetime(2026, 7, 1, tzinfo=timezone.utc)


def _company(db, ticker: str = "STATE") -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp", "0000000007", date(2026, 1, 1)),
        )
    return sid


def _shares(db, sid: UUID, ref: str, d: date, count: float, by: str | None = "auto", at: int = 0):
    return ingest_shares_outstanding(
        db,
        sid,
        shares=count,
        source="cover",
        source_ref=ref,
        event_date=d,
        ratified_by=by,
        tenant_id=DATA_TENANT_ID,
        recorded_at=T0 + timedelta(hours=at),
    )


def _cash(db, sid: UUID, ref: str, d: date, cash: float, by: str | None = "auto"):
    return ingest_cash_burn(
        db,
        sid,
        cash_usd=cash,
        quarterly_burn_usd=1_000_000.0,
        source="10-Q",
        source_ref=ref,
        event_date=d,
        ratified_by=by,
        tenant_id=DATA_TENANT_ID,
        recorded_at=T0,
    )


def _flag(db, sid: UUID, d: date, fact_type: str = "shares_outstanding", ref: str = NEW_REF):
    return repo.append_candidate(
        db,
        security_id=sid,
        fact_type=fact_type,
        outcome="flag",
        flags=["dual-class"],
        source="cover",
        source_ref=ref,
        event_date=d,
        shares=30_000_000 if fact_type == "shares_outstanding" else None,
        located_passages=[{"text": "Class A common stock", "url": ref}],
    )


def _read(db, sid: UUID, fact_type: str = "shares_outstanding"):
    db.commit()
    return state.read_state(db, sid, fact_type)


# --- each state from real rows -------------------------------------------------------------------------------


@pytest.mark.parametrize("fact_type", ["shares_outstanding", "cash_burn"])
def test_no_value_and_no_candidate(db, fact_type):
    got = _read(db, _company(db), fact_type)
    assert (got.state, got.reason, got.value, got.awaiting) == (
        ValueState.NO_VALUE,
        "not-extracted",
        None,
        None,
    )


def test_from_the_filing(db):
    sid = _company(db)
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    _cash(db, sid, OLD_REF, D1, 5_000_000)
    for fact_type in ("shares_outstanding", "cash_burn"):
        got = _read(db, sid, fact_type)
        assert (got.state, got.ratifier, got.value["source_ref"]) == (
            ValueState.FROM_FILING,
            "machine",
            OLD_REF,
        )


@pytest.mark.parametrize(("by", "ratifier"), [("operator", "carried"), (STEWARD, "steward")])
def test_verified(db, by, ratifier):
    """A V1 row stamped ``operator`` (carried over) and a steward's own both read ``verified``."""
    sid = _company(db)
    _shares(db, sid, OLD_REF, D1, 10_000_000, by=by)
    _cash(db, sid, OLD_REF, D1, 5_000_000, by=by)
    for fact_type in ("shares_outstanding", "cash_burn"):
        got = _read(db, sid, fact_type)
        assert (got.state, got.ratifier) == (ValueState.VERIFIED, ratifier)


def test_a_v1_null_row_reads_from_the_filing(db):
    sid = _company(db)
    _shares(db, sid, OLD_REF, D1, 10_000_000, by=None)
    assert _read(db, sid).state is ValueState.FROM_FILING


def test_awaiting_the_steward(db):
    sid = _company(db)
    cid = _flag(db, sid, D2)
    got = _read(db, sid)
    assert (got.state, got.value, got.meter_value) == (ValueState.AWAITING_STEWARD, None, None)
    assert got.awaiting["id"] == cid
    assert got.awaiting["located_passages"] == [{"text": "Class A common stock", "url": NEW_REF}]


def test_nothing_found_reads_its_reason(db):
    sid = _company(db)
    repo.append_candidate(
        db, security_id=sid, fact_type="cash_burn", outcome="nothing", reason="cash-generative"
    )
    got = _read(db, sid, "cash_burn")
    assert (got.state, got.reason) == (ValueState.NO_VALUE, "cash-generative")
    assert (
        _read(db, sid, "shares_outstanding").reason == "not-extracted"
    )  # the other type is untouched


def test_a_row_stored_under_a_workspace_is_never_read(db):
    sid = _company(db)
    workspace = new_workspace(db, "a stray workspace")
    append_fact(
        db,
        "fact_shares_outstanding",
        {
            "tenant_id": workspace,
            "security_id": sid,
            "shares": 99,
            "source": "cover",
            "source_ref": OLD_REF,
            "valid_from": D1,
            "ratified_by": "operator",
        },
    )
    assert _read(db, sid).state is ValueState.NO_VALUE


def test_a_newer_flag_beside_a_value_is_pending_and_an_older_one_is_not(db):
    sid = _company(db)
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    older = _flag(db, sid, date(2025, 12, 31), ref="https://www.sec.gov/x/older.htm")
    got = _read(db, sid)
    assert (got.state, got.pending) == (ValueState.FROM_FILING, None)
    newer = _flag(db, sid, D2)
    got = _read(db, sid)
    assert (got.state, got.pending["id"], got.meter_value["source_ref"]) == (
        ValueState.FROM_FILING,
        newer,
        OLD_REF,
    )
    assert older != newer


def test_a_dismissed_flag_with_no_value_reads_dismissed(db):
    sid = _company(db)
    cid = _flag(db, sid, D2)
    repo.append_decision(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        action="dismiss",
        candidate_id=cid,
        reason="the other class",
        decided_by=STEWARD,
    )
    got = _read(db, sid)
    assert (got.state, got.reason, got.awaiting) == (ValueState.NO_VALUE, "dismissed", None)


def _approve(db, sid: UUID, cid: UUID) -> tuple[UUID, UUID]:
    fid = _shares(db, sid, NEW_REF, D2, 30_000_000, by=STEWARD, at=24)
    did = repo.append_decision(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        action="approve",
        candidate_id=cid,
        fact_id=fid,
        decided_by=STEWARD,
    )
    return fid, did


def test_an_undone_approve_reads_the_fallback_and_the_candidate_again(db):
    sid = _company(db)
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    cid = _flag(db, sid, D2)
    fid, did = _approve(db, sid, cid)
    got = _read(db, sid)
    assert (got.state, got.ratifier, got.value["id"], got.pending) == (
        ValueState.VERIFIED,
        "steward",
        fid,
        None,
    )
    repo.append_decision(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        action="undo",
        revokes=did,
        reason="misread the cover",
        decided_by=STEWARD,
    )
    got = _read(db, sid)
    assert (got.state, got.value["source_ref"], got.pending["id"]) == (
        ValueState.FROM_FILING,
        OLD_REF,
        cid,
    )


def test_an_undone_approve_with_nothing_else_on_file_is_awaiting_again(db):
    sid = _company(db)
    cid = _flag(db, sid, D2)
    _, did = _approve(db, sid, cid)
    assert _read(db, sid).state is ValueState.VERIFIED
    repo.append_decision(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        action="undo",
        revokes=did,
        decided_by=STEWARD,
    )
    got = _read(db, sid)
    assert (got.state, got.awaiting["id"]) == (ValueState.AWAITING_STEWARD, cid)


def test_the_pin_rides_along(db):
    sid = _company(db)
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    repo.append_pin(
        db, security_id=sid, fact_type="shares_outstanding", action="pin", decided_by=STEWARD
    )
    assert _read(db, sid).pinned
    assert not _read(db, sid, "cash_burn").pinned
    repo.append_pin(
        db, security_id=sid, fact_type="shares_outstanding", action="unpin", decided_by=STEWARD
    )
    assert not _read(db, sid).pinned


# --- the company read and the awaiting list ------------------------------------------------------------------


def test_read_company_carries_versions_candidates_and_decisions(db):
    sid = _company(db, "FULL")
    _shares(db, sid, OLD_REF, D1, 10_000_000)
    cid = _flag(db, sid, D2)
    fid, did = _approve(db, sid, cid)
    db.commit()  # a later transaction: the undo is recorded after the approve (now() is per transaction)
    undo = repo.append_decision(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        action="undo",
        revokes=did,
        decided_by=STEWARD,
    )
    db.commit()
    company = state.read_company(db, sid)
    assert (company.security_id, company.ticker, company.name) == (sid, "FULL", "FULL Corp")
    shares, cash = company.shares, company.cash_burn
    assert shares.state.state is ValueState.FROM_FILING
    assert [(v["source_ref"], v["set_aside"]) for v in shares.versions] == [
        (OLD_REF, False),
        (NEW_REF, True),
    ]
    assert [c["id"] for c in shares.candidates] == [cid]
    assert [(d["id"], d["action"], d["undone"]) for d in shares.decisions] == [
        (undo, "undo", False),
        (did, "approve", True),
    ]
    assert (cash.state.state, cash.versions, cash.candidates, cash.decisions) == (
        ValueState.NO_VALUE,
        [],
        [],
        [],
    )
    assert fid in {v["id"] for v in shares.versions}


def test_unknown_company_raises_lookup_error(db):
    with pytest.raises(LookupError):
        state.read_company(db, uuid4())


def test_the_awaiting_list_holds_open_flags_newest_first(db):
    waiting = _company(db, "WAIT")
    pending = _company(db, "PEND")
    decided = _company(db, "DONE")
    stale = _company(db, "STALE")
    first = _flag(db, waiting, D2)
    db.commit()  # a later transaction: the next candidates are recorded after this one
    _shares(db, pending, OLD_REF, D1, 10_000_000)
    second = _flag(db, pending, D2)
    done = _flag(db, decided, D2)
    repo.append_decision(
        db,
        security_id=decided,
        fact_type="shares_outstanding",
        action="dismiss",
        candidate_id=done,
        reason="no",
        decided_by=STEWARD,
    )
    _shares(db, stale, NEW_REF, D2, 10_000_000)
    _flag(db, stale, D1, ref=OLD_REF)  # older than the value shown: not awaiting anything
    db.commit()
    items = state.awaiting(db, limit=200)
    assert [(i.ticker, i.candidate["id"], i.state.state) for i in items] == [
        ("PEND", second, ValueState.FROM_FILING),
        ("WAIT", first, ValueState.AWAITING_STEWARD),
    ]
    assert [i.ticker for i in state.awaiting(db, limit=1)] == ["PEND"]


def _nothing(
    db, sid: UUID, reason: str, fact_type: str = "shares_outstanding", on: date | None = None
) -> UUID:
    return repo.append_candidate(
        db, security_id=sid, fact_type=fact_type, outcome="nothing", reason=reason, event_date=on
    )


def test_a_newer_empty_read_never_hides_an_open_flag_and_the_queue_agrees_with_the_state(db):
    """The flag that waits is the newest flag no decision closes (``domain.platform_values.open_flag``); a newer
    "nothing" from a failed read does not hide it, a settled one (``cash-generative``) does. The queue
    (``state.awaiting``, over ``platform_value_repo.awaiting``) lists exactly what the state says waits, for every
    case: never a state that says "awaiting" for an item the queue does not list. Each step is its own
    transaction, so a later row is recorded after an earlier one."""
    shares, cash = "shares_outstanding", "cash_burn"
    co = {
        label: _company(db, label)
        for label in (
            "FAILED",
            "SETTLED",
            "SETOLD",
            "UNDATED",
            "SETFIRST",
            "DISMISS",
            "TWOFLAGS",
            "OLDER",
            "PENDNOTH",
        )
    }
    first = {
        "FAILED": _flag(db, co["FAILED"], D2),
        "SETTLED": _flag(db, co["SETTLED"], D1, fact_type=cash),
        "SETOLD": _flag(db, co["SETOLD"], D2, fact_type=cash),
        "UNDATED": _flag(db, co["UNDATED"], D2, fact_type=cash),
        "DISMISS": _flag(db, co["DISMISS"], D2),
        "TWOFLAGS": _flag(db, co["TWOFLAGS"], D1, ref=OLD_REF),
        "OLDER": _flag(db, co["OLDER"], D1, ref=OLD_REF),
        "PENDNOTH": _flag(db, co["PENDNOTH"], D2),
    }
    # a settled read written BEFORE the flag (same period) closes nothing: the flag comes after it
    _nothing(db, co["SETFIRST"], "cash-generative", fact_type=cash, on=D2)
    _shares(db, co["OLDER"], NEW_REF, D2, 10_000_000)  # the flag is older than the value shown
    _shares(db, co["PENDNOTH"], OLD_REF, D1, 10_000_000)  # the flag is newer than the value shown
    repo.append_decision(
        db,
        security_id=co["DISMISS"],
        fact_type=shares,
        action="dismiss",
        candidate_id=first["DISMISS"],
        reason="the other class",
        decided_by=STEWARD,
    )
    db.commit()
    _nothing(db, co["FAILED"], "cover-not-located")
    # a settled read of a period at least as new as the flag's closes it; of an OLDER period, or undated, it does not
    _nothing(db, co["SETTLED"], "cash-generative", fact_type=cash, on=D2)
    _nothing(db, co["SETOLD"], "cash-generative", fact_type=cash, on=D1)
    _nothing(db, co["UNDATED"], "cash-generative", fact_type=cash)
    _nothing(db, co["DISMISS"], "cover-not-located")
    newer = _flag(db, co["TWOFLAGS"], D2)
    first["SETFIRST"] = _flag(db, co["SETFIRST"], D2, fact_type=cash)
    _nothing(db, co["OLDER"], "cover-not-located")
    _nothing(db, co["PENDNOTH"], "statements-not-located")
    db.commit()

    queue = {(i.security_id, i.fact_type): i for i in state.awaiting(db, limit=None)}
    raw = {(r["security_id"], r["fact_type"]): r["id"] for r in repo.awaiting(db, limit=None)}
    states = {
        ft: state.read_states(db, list(co.values()), ft)
        for ft in ("shares_outstanding", "cash_burn")
    }
    # the queue and the state agree on every company and value: what the state says waits is listed, and only that
    for ft, by_sid in states.items():
        for sid, st in by_sid.items():
            waits = st.awaiting or st.pending
            listed = queue.get((sid, ft))
            assert (listed.candidate["id"] if listed else None) == (
                waits["id"] if waits else None
            ), (sid, ft)
            if waits is not None:
                assert raw[(sid, ft)] == waits["id"]

    def st(label: str, ft: str = shares):
        return states[ft][co[label]]

    # a flag then a failed read: still awaiting, listed
    assert (st("FAILED").state, st("FAILED").awaiting["id"]) == (
        ValueState.AWAITING_STEWARD,
        first["FAILED"],
    )
    # a flag then a settled "nothing": the company's state closes it
    assert (st("SETTLED", cash).state, st("SETTLED", cash).reason) == (
        ValueState.NO_VALUE,
        "cash-generative",
    )
    assert (co["SETTLED"], cash) not in queue
    # a settled read of an OLDER period written later, one with no date, or one written before the flag: it waits
    for label in ("SETOLD", "UNDATED", "SETFIRST"):
        assert st(label, cash).state is ValueState.AWAITING_STEWARD, label
        assert queue[(co[label], cash)].candidate["id"] == first[label], label
    # a dismissed flag then a failed read: the decision stands, the read's reason shows
    assert (st("DISMISS").state, st("DISMISS").reason) == (ValueState.NO_VALUE, "cover-not-located")
    assert (co["DISMISS"], shares) not in queue
    # a flag, then a newer flag: the newer one waits
    assert st("TWOFLAGS").awaiting["id"] == newer
    assert queue[(co["TWOFLAGS"], shares)].candidate["id"] == newer
    # a flag older than the value shown: not pending, not listed, whatever came after it
    assert (st("OLDER").state, st("OLDER").pending) == (ValueState.FROM_FILING, None)
    assert (co["OLDER"], shares) not in queue
    # a newer flag beside a value, then a failed read: still pending, listed
    assert st("PENDNOTH").pending["id"] == first["PENDNOTH"]
    assert queue[(co["PENDNOTH"], shares)].state.state is ValueState.FROM_FILING


# --- the repository's write guard ----------------------------------------------------------------------------


def test_the_repository_writes_the_data_tenant_only(db):
    sid = _company(db)
    workspace = new_workspace(db, "not the data tenant")
    with pytest.raises(ValueError, match="data tenant"):
        repo.append_candidate(
            db,
            security_id=sid,
            fact_type="cash_burn",
            outcome="nothing",
            reason="x",
            tenant_id=workspace,
        )
    with pytest.raises(ValueError, match="data tenant"):
        repo.append_decision(
            db,
            security_id=sid,
            fact_type="cash_burn",
            action="correct",
            fact_id=uuid4(),
            decided_by=STEWARD,
            tenant_id=workspace,
        )
    with pytest.raises(ValueError, match="data tenant"):
        repo.append_pin(
            db,
            security_id=sid,
            fact_type="cash_burn",
            action="pin",
            decided_by=STEWARD,
            tenant_id=workspace,
        )


def test_stored_refs_include_set_aside_versions(db):
    """The machine's "already on file" reads every stored version, so an undone approve's filing is never
    re-applied."""
    sid = _company(db)
    cid = _flag(db, sid, D2)
    _, did = _approve(db, sid, cid)
    repo.append_decision(
        db,
        security_id=sid,
        fact_type="shares_outstanding",
        action="undo",
        revokes=did,
        decided_by=STEWARD,
    )
    db.commit()
    assert repo.stored_source_refs(db, sid, "shares_outstanding") == {NEW_REF}
    assert repo.stored_source_refs(db, sid, "cash_burn") == set()


def test_aged_share_counts_ignores_versions_dated_after_asof(db):
    """The prefilter in ``share_counts_dated_before`` bounds ``valid_from <= asof`` so a post-``asof``
    row never masks a shown count that is past the age limit as of ``asof``."""
    sid = _company(db, "TST1")
    old_day = date(2024, 1, 1)
    future_day = date(2026, 6, 1)
    asof = date(2026, 1, 1)
    _shares(db, sid, OLD_REF, old_day, 10_000_000)
    _shares(db, sid, NEW_REF, future_day, 12_000_000)
    db.commit()

    aged = state.aged_share_counts(db, asof=asof, limit_days=548)
    assert sid in aged
    assert aged[sid].value["valid_from"] == old_day
    assert aged[sid].age_days == (asof - old_day).days

    # After the newer row's valid_from, it becomes the shown count and is no longer aged
    assert sid not in state.aged_share_counts(db, asof=date(2026, 7, 1), limit_days=548)
