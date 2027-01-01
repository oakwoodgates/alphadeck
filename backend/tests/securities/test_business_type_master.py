"""The business-type MASTER seam: ``identity_for``'s derived two-level read, with the royalty overlay and a stored
re-tag folded in (DB-backed)."""

from __future__ import annotations

import uuid
from datetime import date

from db.session import DEFAULT_TENANT_ID
from domain.enums import BusinessSupersector, BusinessType
from securities import master


def _insert(db, ticker, name, sector) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, sector, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, name, sector, date(2026, 1, 1)),
        )
    db.commit()
    return sid


def test_identity_for_derives_the_two_level_read(db):
    sid = _insert(db, "NEM", "Newmont Corp", "Metal Mining")
    ident = master.identity_for(db, [sid])[sid]
    assert ident["business_type"] is BusinessType.MINER
    assert ident["business_supersector"] is BusinessSupersector.MATERIALS
    assert ident["royalty"] is False
    assert ident["business_type_override"] is None  # no re-tag stored — classified by the maps
    assert ident["instrument_kind"] == "equity"


def test_identity_for_abstains_unclassified_on_an_unenriched_row(db):
    sid = _insert(db, "DARK", "Dark Co", None)
    ident = master.identity_for(db, [sid])[sid]
    assert ident["business_type"] is None
    assert ident["business_supersector"] is None
    assert ident["royalty"] is False


def test_identity_for_lights_the_royalty_overlay_from_the_name(db):
    """The UROY class: a royalty house under an unrelated SIC — the leaf stands, the overlay lights."""
    sid = _insert(db, "UROY", "Uranium Royalty Corp.", "Commodity Contracts Brokers & Dealers")
    ident = master.identity_for(db, [sid])[sid]
    assert ident["business_type"] is BusinessType.FINANCE_BROKERS
    assert ident["royalty"] is True


def test_identity_for_folds_in_a_stored_retag(db):
    sid = _insert(db, "NEM", "Newmont Corp", "Metal Mining")
    with db.cursor() as cur:
        cur.execute("UPDATE security_master SET business_type = 'utilities' WHERE id = %s", (sid,))
    db.commit()
    ident = master.identity_for(db, [sid])[sid]
    assert ident["business_type"] is BusinessType.UTILITIES  # the re-tag wins
    assert ident["business_supersector"] is BusinessSupersector.ENERGY_UTILITIES
    assert ident["business_type_override"] == "utilities"  # verbatim, so the FE can mark it
