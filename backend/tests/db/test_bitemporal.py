from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

import psycopg
import pytest

from db.bitemporal import append_fact, as_of, as_of_thesis, fact_exists
from db.session import DEFAULT_TENANT_ID


def _insider(security_id, *, accession, insider_name, valid_from, usd, recorded_at, accepted=None):
    values = {
        "tenant_id": DEFAULT_TENANT_ID,
        "security_id": security_id,
        "insider_name": insider_name,
        "txn_code": "P",
        "usd": usd,
        "accession": accession,
        "valid_from": valid_from,
        "recorded_at": recorded_at,
    }
    if accepted is not None:
        values["accepted"] = accepted
    return values


def test_transaction_time_gate_keys_on_recorded_at_not_accepted(db, security_id):
    """The single strict no-lookahead definition (#1): the transaction-time gate keys on ``recorded_at``
    for EVERY fact table — an early ``accepted`` (SEC acceptance datetime) is a display/metrics column and
    NEVER opens the gate. A Form 4 ACCEPTED 06-03 but re-ingested (``recorded_at``) 09-01 is INVISIBLE to a
    read pinned 06-10 (accepted already, but the system had not recorded it) and VISIBLE only from 09-01.
    (Regression guard: PR #283 briefly moved this gate onto ``COALESCE(accepted, recorded_at)``, reverted —
    the same re-version-in-place leak the 8-K resolve carries is why ``accepted`` must not gate.)"""
    append_fact(
        db,
        "fact_insider_txn",
        _insider(
            security_id,
            accession="acc-late-ingest",
            insider_name="CEO",
            valid_from=date(2026, 6, 1),
            usd=1_000_000,
            recorded_at=datetime(
                2026, 9, 1, tzinfo=timezone.utc
            ),  # the late re-ingest = the gate axis
            accepted=datetime(
                2026, 6, 3, 12, tzinfo=timezone.utc
            ),  # public early, but display-only
        ),
    )
    db.commit()
    read = dict(security_id=security_id, asof=date(2026, 12, 1), tenant_id=DEFAULT_TENANT_ID)
    before_ingest = as_of(
        db, "fact_insider_txn", known_at=datetime(2026, 6, 10, tzinfo=timezone.utc), **read
    )
    assert (
        before_ingest == []
    )  # accepted 06-03 does NOT open the gate — recorded_at 09-01 is the axis
    after_ingest = as_of(
        db, "fact_insider_txn", known_at=datetime(2026, 9, 2, tzinfo=timezone.utc), **read
    )
    assert len(after_ingest) == 1  # visible only once we had recorded it


def test_valid_time_read_has_no_lookahead(db, security_id):
    """A fact whose event date is after `asof` is invisible to the read."""
    t = datetime(2026, 6, 3, tzinfo=timezone.utc)
    append_fact(
        db,
        "fact_insider_txn",
        _insider(
            security_id,
            accession="a-1",
            insider_name="CEO",
            valid_from=date(2026, 6, 1),
            usd=1_000_000,
            recorded_at=t,
        ),
    )
    append_fact(
        db,
        "fact_insider_txn",
        _insider(
            security_id,
            accession="a-2",
            insider_name="CEO",
            valid_from=date(2026, 6, 5),
            usd=2_000_000,
            recorded_at=t,
        ),
    )
    db.commit()

    rows = as_of(
        db,
        "fact_insider_txn",
        security_id=security_id,
        asof=date(2026, 6, 2),
        known_at=datetime(2026, 6, 30, tzinfo=timezone.utc),
        tenant_id=DEFAULT_TENANT_ID,
    )
    assert [r["accession"] for r in rows] == [
        "a-1"
    ]  # the 2026-06-05 txn is in the future as of 06-02


def test_transaction_time_correction_does_not_leak_backward(db, security_id):
    """The required honest bitemporal test: a later correction must not change an earlier as-of read."""
    t1 = datetime(2026, 6, 3, 12, tzinfo=timezone.utc)
    t2 = datetime(2026, 6, 10, 12, tzinfo=timezone.utc)
    # original value $2.1M, learned at t1
    append_fact(
        db,
        "fact_insider_txn",
        _insider(
            security_id,
            accession="acc-X",
            insider_name="CEO",
            valid_from=date(2026, 6, 1),
            usd=2_100_000,
            recorded_at=t1,
        ),
    )
    # correction (same natural key) learned at t2: it was actually $0.9M
    append_fact(
        db,
        "fact_insider_txn",
        _insider(
            security_id,
            accession="acc-X",
            insider_name="CEO",
            valid_from=date(2026, 6, 1),
            usd=900_000,
            recorded_at=t2,
        ),
    )
    db.commit()

    asof = date(2026, 6, 30)
    at_t1 = as_of(
        db,
        "fact_insider_txn",
        security_id=security_id,
        asof=asof,
        known_at=t1,
        tenant_id=DEFAULT_TENANT_ID,
    )
    at_t2 = as_of(
        db,
        "fact_insider_txn",
        security_id=security_id,
        asof=asof,
        known_at=t2,
        tenant_id=DEFAULT_TENANT_ID,
    )

    assert len(at_t1) == 1 and float(at_t1[0]["usd"]) == 2_100_000  # correction not yet known at t1
    assert len(at_t2) == 1 and float(at_t2[0]["usd"]) == 900_000  # correction applied by t2


def test_fact_tables_are_append_only(db, security_id):
    """Append-only is enforced by a DB trigger, not convention: an UPDATE raises."""
    t = datetime(2026, 6, 3, tzinfo=timezone.utc)
    fid = append_fact(
        db,
        "fact_insider_txn",
        _insider(
            security_id,
            accession="acc-Y",
            insider_name="CFO",
            valid_from=date(2026, 6, 1),
            usd=500_000,
            recorded_at=t,
        ),
    )
    db.commit()
    with pytest.raises(psycopg.errors.RaiseException):
        with db.cursor() as cur:
            cur.execute("UPDATE fact_insider_txn SET usd = 1 WHERE id = %s", (fid,))
    db.rollback()


def _catalyst(security_id, *, source_ref, grade, valid_from, recorded_at):
    return {
        "tenant_id": DEFAULT_TENANT_ID,
        "security_id": security_id,
        "catalyst_type": "contract",
        "grade": grade,
        "label": "power-offtake agreement",
        "source": "ratified",
        "source_ref": source_ref,
        "ratified_by": "operator",
        "valid_from": valid_from,
        "recorded_at": recorded_at,
    }


def test_fact_catalyst_is_append_only(db, security_id):
    """The catalyst conviction fact is append-only too — an UPDATE raises (a re-grade is a new row)."""
    t = datetime(2026, 6, 3, tzinfo=timezone.utc)
    fid = append_fact(
        db,
        "fact_catalyst",
        _catalyst(
            security_id,
            source_ref="cat-1",
            grade="flip",
            valid_from=date(2026, 5, 1),
            recorded_at=t,
        ),
    )
    db.commit()
    with pytest.raises(psycopg.errors.RaiseException):
        with db.cursor() as cur:
            cur.execute("UPDATE fact_catalyst SET grade = 'core' WHERE id = %s", (fid,))
    db.rollback()


@pytest.mark.parametrize(
    "table, values, edit",
    [
        ("fact_shares_outstanding", {"shares": 1000, "source": "cover"}, "shares = 1"),
        (
            "fact_cash_burn",
            {"cash_usd": 10, "quarterly_burn_usd": 1, "source": "10-q"},
            "cash_usd = 1",
        ),
        (
            "fact_revenue_mix",
            {"segment_label": "fuel", "mix_pct": 62.5, "source": "ratified"},
            "mix_pct = 1",
        ),
    ],
)
def test_share_cash_and_purity_facts_are_append_only(db, security_id, table, values, edit):
    """A share count, a cash and burn row and a purity row are append-only: an UPDATE raises (a correction is a
    new row)."""
    fid = append_fact(
        db,
        table,
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "security_id": security_id,
            "source_ref": "append-only",
            "ratified_by": "operator",
            "valid_from": date(2026, 3, 31),
            **values,
        },
    )
    db.commit()
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        with db.cursor() as cur:
            cur.execute(f"UPDATE {table} SET {edit} WHERE id = %s", (fid,))
    db.rollback()


def test_fact_catalyst_correction_is_bitemporal(db, security_id):
    """A re-grade (provisional -> binding once the deal is signed) is a NEW row; the as-of read returns
    the version known at each transaction time — no lookahead on the correction."""
    t1 = datetime(2026, 6, 3, tzinfo=timezone.utc)
    t2 = datetime(2026, 6, 10, tzinfo=timezone.utc)
    append_fact(
        db,
        "fact_catalyst",
        _catalyst(
            security_id,
            source_ref="cat-X",
            grade="flip",
            valid_from=date(2026, 5, 1),
            recorded_at=t1,
        ),
    )
    append_fact(
        db,
        "fact_catalyst",
        _catalyst(
            security_id,
            source_ref="cat-X",
            grade="core",
            valid_from=date(2026, 5, 1),
            recorded_at=t2,
        ),
    )
    db.commit()
    asof = date(2026, 6, 30)
    common = dict(security_id=security_id, asof=asof, tenant_id=DEFAULT_TENANT_ID)
    at_t1 = as_of(db, "fact_catalyst", known_at=t1, **common)
    at_t2 = as_of(db, "fact_catalyst", known_at=t2, **common)
    assert len(at_t1) == 1 and at_t1[0]["grade"] == "flip"  # the upgrade isn't known yet at t1
    assert len(at_t2) == 1 and at_t2[0]["grade"] == "core"  # by t2 it's binding


def _make_thesis_row(db) -> uuid.UUID:
    """A bare thesis row so a thesis-scoped fact (fact_thesis_catalyst) has something to reference."""
    tid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DEFAULT_TENANT_ID, "Small-scale nuclear", "a theme"),
        )
    db.commit()
    return tid


def _thesis_catalyst(thesis_id, *, entry_id, valid_from, recorded_at, grade="flip", counts=True):
    return {
        "tenant_id": DEFAULT_TENANT_ID,
        "thesis_id": thesis_id,
        "entry_id": entry_id,
        "counts": counts,
        "security_ids": [],
        "grade": grade,
        "label": "small-scale-nuclear theme catalyst",
        "citation": "https://example.test/catalyst",
        "source": "thesis_catalyst",
        "entered_at": recorded_at,
        "valid_from": valid_from,
        "recorded_at": recorded_at,
    }


def test_fact_thesis_catalyst_is_append_only(db):
    """The thesis-catalyst fact is append-only too — an UPDATE raises (an edit is a NEW row)."""
    tid = _make_thesis_row(db)
    t = datetime(2026, 1, 20, tzinfo=timezone.utc)
    fid = append_fact(
        db,
        "fact_thesis_catalyst",
        _thesis_catalyst(tid, entry_id=uuid.uuid4(), valid_from=date(2026, 1, 15), recorded_at=t),
    )
    db.commit()
    with pytest.raises(psycopg.errors.RaiseException):
        with db.cursor() as cur:
            cur.execute("UPDATE fact_thesis_catalyst SET counts = false WHERE id = %s", (fid,))
    db.rollback()


def _fund_shares(security_id, *, d, shares_out, recorded_at, source="globalx"):
    return {
        "tenant_id": DEFAULT_TENANT_ID,
        "security_id": security_id,
        "d": d,
        "shares_out": shares_out,
        "source": source,
        "source_ref": "https://www.globalxetfs.com/funds/ura/",
        "valid_from": d,
        "recorded_at": recorded_at,
    }


def test_fact_fund_shares_is_append_only(db, security_id):
    """The fund shares-out sample is append-only too — an UPDATE raises (a restated count is a new row)."""
    t = datetime(2026, 7, 24, tzinfo=timezone.utc)
    fid = append_fact(
        db,
        "fact_fund_shares",
        _fund_shares(security_id, d=date(2026, 7, 24), shares_out=138771666, recorded_at=t),
    )
    db.commit()
    with pytest.raises(psycopg.errors.RaiseException):
        with db.cursor() as cur:
            cur.execute("UPDATE fact_fund_shares SET shares_out = 1 WHERE id = %s", (fid,))
    db.rollback()


def test_fact_fund_shares_correction_is_bitemporal(db, security_id):
    """A same-day restated count (the aggregator's rounded sample corrected by the issuer's exact one)
    is a NEW version of the (security, d) fact; each transaction time reads its own version."""
    t1 = datetime(2026, 7, 24, 20, tzinfo=timezone.utc)
    t2 = datetime(2026, 7, 25, 20, tzinfo=timezone.utc)
    d = date(2026, 7, 24)
    append_fact(
        db,
        "fact_fund_shares",
        _fund_shares(
            security_id, d=d, shares_out=138770000, recorded_at=t1, source="stockanalysis"
        ),
    )
    append_fact(
        db,
        "fact_fund_shares",
        _fund_shares(security_id, d=d, shares_out=138771666, recorded_at=t2),
    )
    db.commit()
    common = dict(security_id=security_id, asof=date(2026, 7, 30), tenant_id=DEFAULT_TENANT_ID)
    at_t1 = as_of(db, "fact_fund_shares", known_at=t1, **common)
    at_t2 = as_of(db, "fact_fund_shares", known_at=t2, **common)
    assert len(at_t1) == 1 and float(at_t1[0]["shares_out"]) == 138770000  # rounded, as known at t1
    assert len(at_t2) == 1 and float(at_t2[0]["shares_out"]) == 138771666  # the correction, by t2
    assert at_t2[0]["source"] == "globalx"  # provenance rides the winning version (#6)


def test_thesis_catalyst_as_of_thesis_is_thesis_scoped_and_bitemporal(db):
    """``as_of_thesis`` reads a THESIS-scoped fact (a counting thesis catalyst lives on the card, not on
    a single security) and honors transaction time: a newer version is invisible until known.
    """
    tid = _make_thesis_row(db)
    eid = uuid.uuid4()
    t1 = datetime(2026, 1, 20, tzinfo=timezone.utc)
    t2 = datetime(2026, 3, 1, tzinfo=timezone.utc)
    append_fact(
        db,
        "fact_thesis_catalyst",
        _thesis_catalyst(tid, entry_id=eid, valid_from=date(2026, 1, 15), recorded_at=t1),
    )
    # a newer version (same entry_id, a fresher event date) learned at t2
    append_fact(
        db,
        "fact_thesis_catalyst",
        _thesis_catalyst(tid, entry_id=eid, valid_from=date(2026, 2, 1), recorded_at=t2),
    )
    db.commit()
    common = dict(thesis_id=tid, asof=date(2026, 6, 5), tenant_id=DEFAULT_TENANT_ID)
    at_t1 = as_of_thesis(db, "fact_thesis_catalyst", known_at=t1, **common)
    at_t2 = as_of_thesis(db, "fact_thesis_catalyst", known_at=t2, **common)
    assert len(at_t1) == 1 and at_t1[0]["valid_from"] == date(
        2026, 1, 15
    )  # newer version not yet known
    assert len(at_t2) == 1 and at_t2[0]["valid_from"] == date(
        2026, 2, 1
    )  # by t2 the newer one is live


def test_fact_exists_is_version_and_time_agnostic(db, security_id):
    """``fact_exists`` answers "is this natural key stored AT ALL?" — no as-of gate, no version pick.

    That is deliberate and is what makes it a safe idempotency guard for a caller replaying a STATIC
    fixture: a fact whose event date is in the future, or that was recorded after any ``known_at`` a
    reader might pin, still counts as stored. Anything needing the fact's VALUE at a time uses ``as_of``.
    """
    assert not fact_exists(
        db,
        "fact_catalyst",
        security_id=security_id,
        tenant_id=DEFAULT_TENANT_ID,
        source_ref="cat-1",
    )
    append_fact(
        db,
        "fact_catalyst",
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "security_id": security_id,
            "catalyst_type": "gov_funding",
            "grade": "core",
            "label": "an award",
            "source": "ratified",
            "source_ref": "cat-1",
            "valid_from": date(2030, 1, 1),  # far-future event time
            "recorded_at": datetime(2030, 1, 1, tzinfo=timezone.utc),  # and far-future ingest time
        },
    )
    db.commit()
    assert fact_exists(
        db,
        "fact_catalyst",
        security_id=security_id,
        tenant_id=DEFAULT_TENANT_ID,
        source_ref="cat-1",
    )
    # an as-of read pinned before either axis sees nothing — the two questions are genuinely different
    assert (
        as_of(
            db,
            "fact_catalyst",
            security_id=security_id,
            asof=date(2026, 6, 1),
            known_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
            tenant_id=DEFAULT_TENANT_ID,
        )
        == []
    )
    # and it is scoped: another security / another tenant does not see it
    assert not fact_exists(
        db,
        "fact_catalyst",
        security_id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        source_ref="cat-1",
    )
    assert not fact_exists(
        db, "fact_catalyst", security_id=security_id, tenant_id=uuid.uuid4(), source_ref="cat-1"
    )


def test_fact_exists_refuses_an_unknown_table_or_a_non_identity_column(db, security_id):
    """The injection-safe whitelist: the table must be a known fact table and every key column must belong
    to that table's ``_FACT_IDENTITY``. Anything else raises before a query is built."""
    with pytest.raises(ValueError, match="unknown fact table"):
        fact_exists(
            db,
            "users; DROP TABLE thesis",
            security_id=security_id,
            tenant_id=DEFAULT_TENANT_ID,
            x=1,
        )
    with pytest.raises(ValueError, match="natural key"):
        fact_exists(  # a real column, but not part of fact_catalyst's identity
            db, "fact_catalyst", security_id=security_id, tenant_id=DEFAULT_TENANT_ID, label="x"
        )
    with pytest.raises(ValueError, match="at least one natural-key column"):
        fact_exists(db, "fact_catalyst", security_id=security_id, tenant_id=DEFAULT_TENANT_ID)
