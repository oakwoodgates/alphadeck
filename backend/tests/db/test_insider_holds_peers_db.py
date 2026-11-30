"""W7 (S2) — the steward's queue reads PEER FILINGS from our own tables (``repositories.insider_hold_repo.items``):
the three real VTGN Form 4s (``tests/domain/test_insider_holds_peers.py`` states what they say) ingested under one
security the way the Form 4 leg stores them. No SEC or Massive.com read.

DIRECT INPUT, not SEC's: the acceptance (``ACCEPTED``, 2022-07-15 from the documents' file names and signature
dates, UNVERIFIED) passed to the ingest as the leg would pass SEC's.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from db.session import DEFAULT_TENANT_ID
from domain.insider_holds import BASIS_ONE_ROW, BASIS_PEER_FILINGS
from ingest.edgar.form4 import hold_evidence, ingest_form4, parse_form4, write_hold
from pipeline.hold_suggestions import COLUMNS, lines
from repositories import insider_hold_repo as repo
from tests import held_fixtures as H
from tests.domain.test_insider_holds_peers import ACCEPTED, DOTSON, SINGH, SMITH, vtgn_xml

T = DEFAULT_TENANT_ID
VTGN_CIK = "0001411685"  # the filings' own issuerCik


def _ingest(db, sid: UUID, accessions=(DOTSON, SMITH, SINGH)) -> None:
    for acc in accessions:
        ingest_form4(db, sid, vtgn_xml(acc), acc, accepted=ACCEPTED, member_cik=VTGN_CIK)
    db.commit()


def _dotson(db, sid: UUID) -> repo.HoldItem:
    (it,) = [i for i in repo.items(db, tenant_id=T) if i.hold["security_id"] == sid]
    assert str(it.hold["accession"]) == DOTSON
    return it


def _counts(db, sid: UUID) -> tuple[int, int]:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_insider_txn WHERE security_id = %s", (sid,))
        facts = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM insider_txn_hold WHERE security_id = %s", (sid,))
        return facts, cur.fetchone()["n"]


def test_two_stored_peer_filings_make_the_held_rows_suggestion_agree(db):
    sid = H.make_issuer_security(db, "VTGNX", VTGN_CIK)
    _ingest(db, sid)
    assert _counts(db, sid) == (2, 1)  # Smith's and Singh's rows stored, Dotson's held
    it = _dotson(db, sid)
    s = it.suggestion
    assert (s.date, s.agrees, s.basis) == (date(2022, 6, 30), True, BASIS_PEER_FILINGS)
    assert (it.suggested, it.agrees) == (date(2022, 6, 30), True)
    assert SMITH in s.words and SINGH in s.words
    # the read-only listing prints exactly that line
    assert lines([it]) == [f"VTGNX\t{DOTSON}\t0\t4\towed\t2022-06-30\ttrue\t{BASIS_PEER_FILINGS}"]
    assert len(COLUMNS) == 8


def test_with_its_peers_not_stored_the_suggestion_is_todays(db):
    sid = H.make_issuer_security(db, "VTGNY", VTGN_CIK)
    _ingest(db, sid, (DOTSON,))
    s = _dotson(db, sid).suggestion
    assert (s.date, s.agrees, s.basis) == (date(2022, 6, 30), False, BASIS_ONE_ROW)


def test_a_peer_stored_under_another_security_is_no_peer(db):
    """The queue reads peers of the held row's own security only."""
    a = H.make_issuer_security(db, "VTGNA", VTGN_CIK)
    b = H.make_issuer_security(db, "VTGNB", VTGN_CIK)
    _ingest(db, a, (DOTSON,))
    _ingest(db, b, (SMITH, SINGH))
    s = _dotson(db, a).suggestion
    assert (s.agrees, s.basis) == (False, BASIS_ONE_ROW)


def test_a_peer_row_that_is_itself_held_is_no_peer(db):
    """DIRECT INPUT: Smith's and Singh's stored rows also given a hold (as an older ingest left a stored row a
    later rule held): a row whose date is itself in question never corroborates another."""
    sid = H.make_issuer_security(db, "VTGNZ", VTGN_CIK)
    _ingest(db, sid)
    for acc in (SMITH, SINGH):
        xml = vtgn_xml(acc)
        (t,) = parse_form4(xml)
        write_hold(
            db,
            tenant_id=T,
            security_id=sid,
            accession=acc,
            txn_seq=0,
            form="4",
            reason="after_filing",
            row=t,
            evidence=hold_evidence(xml),
            filed=None,
            accepted=ACCEPTED,
        )
    db.commit()
    (it,) = [i for i in repo.items(db, tenant_id=T) if str(i.hold["accession"]) == DOTSON]
    s = it.suggestion
    assert (s.date, s.agrees, s.basis) == (date(2022, 6, 30), False, BASIS_ONE_ROW)
