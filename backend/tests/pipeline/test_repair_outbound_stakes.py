"""``repair_outbound_stakes``: only a filing read as about another company is taken off, counted on the table."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from db.bitemporal import append_fact, as_of
from db.session import DEFAULT_TENANT_ID
from pipeline import repair_outbound_stakes as m

_COVER = """<?xml version="1.0"?><edgarSubmission><issuerCIK>{subject}</issuerCIK>
<reportingPersonName>Example Holder LP</reportingPersonName></edgarSubmission>"""


class _Client:
    def __init__(self, subjects: dict[str, str]) -> None:
        self.by_key = {
            f"forms/{acc}/primary_doc.xml": _COVER.format(subject=s) for acc, s in subjects.items()
        }

    def get_text(self, url: str, cache_key: str) -> str:
        return self.by_key[cache_key]


def _company(db) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, 'EXMP', '0000000111', '2026-01-01')",
            (sid, DEFAULT_TENANT_ID),
        )
    return sid


def _stake(db, sid, accession, *, form="SCHEDULE 13D/A", filer=None) -> None:
    append_fact(
        db,
        "fact_activist_stake",
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "security_id": sid,
            "form": form,
            "filer_name": filer,
            "accession": accession,
            "filed": date(2026, 5, 1),
            "source_ref": f"https://www.sec.gov/Archives/edgar/data/111/x/{accession}-index.htm",
            "valid_from": date(2026, 5, 1),
        },
    )


def _count(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_activist_stake")
        return cur.fetchone()["n"]


def test_only_a_filing_about_another_company_is_taken_off(db):
    sid = _company(db)
    for acc in ("OUT", "OWN", "GONE"):
        _stake(db, sid, acc)
    _stake(db, sid, "NAMED", filer="Example Holder LP")  # has a filer: not a target
    _stake(db, sid, "PASSIVE", form="SC 13G")  # no filer by design: not a target
    db.commit()
    client = _Client({"OUT": "0000000222", "OWN": "0000000111"})

    rows = m.scan(db, client, tenant_id=DEFAULT_TENANT_ID)
    assert {r.stored["accession"]: r.status for r in rows} == {
        "OUT": m.OUTBOUND,
        "OWN": m.OWN,
        "GONE": m.UNREAD,
    }
    assert _count(db) == 5  # the scan writes nothing

    assert m.apply(db, rows) == 1
    assert _count(db) == 6
    left = as_of(
        db,
        "fact_activist_stake",
        security_id=sid,
        asof=date(2026, 12, 31),
        known_at=datetime(2100, 1, 1, tzinfo=timezone.utc),
        tenant_id=DEFAULT_TENANT_ID,
    )
    assert {r["accession"] for r in left} == {"OWN", "GONE", "NAMED", "PASSIVE"}

    again = m.scan(db, client, tenant_id=DEFAULT_TENANT_ID)
    assert m.apply(db, again) == 0 and _count(db) == 6
