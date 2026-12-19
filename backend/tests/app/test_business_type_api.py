"""The SCORED wire carries the two-level business-type read (the surface every card view joins), off the
master identity. The master's re-tag writer is tested in ``tests/securities/test_business_type_master.py``.
"""

from __future__ import annotations

import uuid
from datetime import date

from db.session import DEFAULT_TENANT_ID
from tests.cards import save_card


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


def test_scored_wire_carries_the_two_level_read(client, db):
    """The integration proof: a saved basket's scored view joins the business type — leaf, super,
    overlay, and the null-override marker — off the master identity (never promoted onto the spine).
    """
    sid = _insert(db, "UROY", "Uranium Royalty Corp.", "Commodity Contracts Brokers & Dealers")
    tid = save_card(
        db,
        DEFAULT_TENANT_ID,
        {
            "name": "Uranium theme",
            "narrative": "fuel-cycle exposure.",
            "basket": [{"ticker": "UROY", "role": "royalty house", "security_id": str(sid)}],
        },
    )
    scored = client.get(f"/workbench/theses/{tid}/scored", params={"asof": "2026-06-01"})
    assert scored.status_code == 200
    (m,) = scored.json()["members"]
    assert m["business_type"] == "finance_brokers"  # the SIC leaf stands...
    assert m["business_supersector"] == "financials"
    assert m["royalty"] is True  # ...and the name-overlay lights beside it
    assert m["business_type_override"] is None
    assert m["instrument_kind"] == "equity"
