"""S31 on the REAL Exxon pair (``tests/fixtures/edgar/successor_xom_2026_12.json``, read-only copies of prod's EDGAR
cache; see its ``_provenance``). Prod holds XOM in the TWO-ROW state: the old row on CIK 0000034088 (EXXON MOBIL
CORP, the predecessor) and a new row on CIK 0002115436 (ExxonMobil Holdings Corp, whose own 8-K12B
0001193125-26-291990 was filed 2026-07-01), same ticker.

- The trigger and the recommendation run on the real documents: the new row's own 8-K12B, SEC's real ticker map
  (it lists XOM for 0002115436 and nothing for 0000034088), the predecessor's cached submissions.
- The Form 4 leg walks the confirmed lineage over the real predecessor submissions row and the real cached
  document. That document (0001193125-26-236842, filed 2026-05-22) is Exxon's own filing as a 10% owner of ANOTHER
  issuer (ProPetro, CIK 0001680247), so the other-issuer screen keeps it off XOM's tape: the walk reaches it under
  the predecessor's CIK and records the skip; nothing is stored. A direct-input variant of the same filing shows
  what an XOM-issuer Form 4 in that position does: stored on the successor's security at its own listed acceptance.
- The cases prod's same-ticker pairs hold that are NOT successions never get a recommendation: a SPAC merger (the
  old CIK is the shell, with a 15-12G and no 8-K12B) and a preferred re-attributed to another registrant.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import date, datetime, timezone
from functools import cache
from pathlib import Path

from db.session import DEFAULT_TENANT_ID, connect
from ingest.edgar.submissions import edgar_tickers
from ingest.edgar.succession import TICKER_MAP_CACHE_KEY, parse_ticker_map, succession_filings
from pipeline import ingest_thesis as IT
from pipeline.daily import ThesisRunResult
from pipeline.ingest_thesis import NameResult
from pipeline.successor_cik import _listed_by_cik, run_successor_scan
from repositories import predecessor_link_repo
from securities.master import get as master_get
from skips.kinds import FORM4_OTHER_ISSUER
from skips.tally import SkipTally
from tests import successor_cik_fixtures as fx

T = DEFAULT_TENANT_ID
_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "edgar"
OLD = "0000034088"
NEW = "0002115436"
F4 = "0001193125-26-236842"
F4_KEY = f"forms/{F4}/ownership.xml"


@cache
def _data() -> dict:
    return json.loads((_DIR / "successor_xom_2026_12.json").read_text(encoding="utf-8"))


def _xml() -> str:
    return (_DIR / f"xom_form4_{F4}.xml").read_text(encoding="utf-8")


def _subs_key(cik: str) -> str:
    return f"submissions/CIK{int(cik):010d}.json"


class _Edgar(fx.FixtureEdgar):
    """``FixtureEdgar`` plus documents by cache key (``get_text``), recording each document URL read."""

    def __init__(self, docs: dict, texts: dict[str, str] | None = None) -> None:
        super().__init__(docs)
        self.texts = texts or {}
        self.urls: list[str] = []

    def get_text(self, url: str, cache_key: str) -> str:
        self.live_fetches += 1
        self.keys.append(cache_key)
        self.urls.append(url)
        if cache_key not in self.texts:
            raise LookupError(f"{cache_key} not served")
        return self.texts[cache_key]


def _row(db, ticker: str, cik: str, name: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, T, ticker, cik, name, "2026-01-01"),
        )
    db.commit()
    return sid


def _two_rows(db) -> tuple[uuid.UUID, uuid.UUID]:
    """Prod's state: the new row (the member) and the old row, same ticker."""
    new = _row(db, "XOM", NEW, "ExxonMobil Holdings Corp")
    old = _row(db, "XOM", OLD, "EXXON MOBIL CORP")
    return new, old


def _scan(member: NameResult, *, live, cache_client):
    return run_successor_scan(
        results=[
            ThesisRunResult(thesis_id=uuid.uuid4(), name="T1", recorded=False, ingested=[member])
        ],
        allow_live=True,
        connect=connect,
        previous=lambda: None,
        clock=time.perf_counter,
        live_client=live,
        cache_client=cache_client,
    )


def _member(sid: uuid.UUID, ticker: str, subs: dict) -> NameResult:
    """The NameResult the ingest builds from the member's own submissions doc."""
    return NameResult(
        ticker,
        sid,
        0,
        0,
        edgar_tickers=edgar_tickers(subs),
        succession_filings=succession_filings(subs),
    )


def _count(db, sid) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM fact_insider_txn WHERE security_id = %s", (sid,))
        return cur.fetchone()["n"]


# --- the trigger and the recommendation on the real pair ------------------------------------------------


def test_the_REAL_XOM_pair_recommends_the_predecessor_cik_for_the_successor_row(db):
    new, old = _two_rows(db)
    live = fx.FixtureEdgar({TICKER_MAP_CACHE_KEY: _data()["ticker_map"]})
    cache_client = fx.FixtureEdgar({_subs_key(OLD): _data()["predecessor_submissions"]})

    scan = _scan(
        _member(new, "XOM", _data()["successor_submissions"]), live=live, cache_client=cache_client
    )

    assert scan.evaluated and scan.error is None and scan.rows == ()  # the T7 rule does not fire
    (row,) = scan.links
    assert (row.security_id, row.member_cik, row.recommended) == (new, NEW, OLD)
    assert [(f.form, f.filed, f.accession) for f in row.succession_filings] == [
        ("8-K12B", date(2026, 7, 1), "0001193125-26-291990")
    ]
    (c,) = row.candidates
    assert (c.security_id, c.cik, c.listed, c.qualifies) == (old, OLD, (), True)
    assert c.entity_name == "EXXON MOBIL CORP"
    assert [f.name for f in c.former_names] == ["EXXON CORP"]
    assert row.label == "XOM: successor issuer (8-K12B 2026-07-01), link predecessor CIK 0000034088"
    assert scan.fetches == 1 and cache_client.keys == [_subs_key(OLD)]
    assert predecessor_link_repo.standing_links(db) == []  # a recommendation, never a write


def test_the_OLD_row_as_a_member_is_never_a_predecessor_link_row(db):
    """The predecessor's own submissions list no succession report: it is not a successor issuer."""
    _new, old = _two_rows(db)
    member = _member(old, "XOM", _data()["predecessor_submissions"])
    assert member.succession_filings == ()
    live = fx.FixtureEdgar({TICKER_MAP_CACHE_KEY: _data()["ticker_map"]})
    scan = _scan(member, live=live, cache_client=fx.FixtureEdgar({}))
    assert scan.links == ()


# --- the Form 4 leg over the confirmed lineage ----------------------------------------------------------


def _linked(db) -> uuid.UUID:
    new, _old = _two_rows(db)
    predecessor_link_repo.link(
        db, new, predecessor_cik=OLD, expected_successor=NEW, basis="operator:link-predecessor"
    )
    db.commit()
    return new


def _edgar(xml: str) -> _Edgar:
    return _Edgar(
        {
            _subs_key(NEW): _data()["successor_submissions"],
            _subs_key(OLD): _data()["predecessor_submissions"],
        },
        {F4_KEY: xml},
    )


def _leg(db, client, sec):
    """The Form 4 leg with its own tally: ``(appended, skipped, txn_rejected, skips)``."""
    tally = SkipTally()
    out = IT._form4_leg(
        db, client, sec, tenant_id=T, skips=tally.reporter(security_id=sec.id, ticker=sec.ticker)
    )
    return (*out, tally.rows())


def test_the_REAL_pre_July_Form_4_is_reached_under_the_predecessor_cik_and_SCREENED_as_another_issuer(
    db,
):
    """The cached 2026-05-22 Form 4 is Exxon reporting as a 10% owner of ProPetro (issuer CIK 0001680247). The
    linked walk reads it from the predecessor's EDGAR path; the other-issuer screen records it as a skip and
    stores nothing on XOM; a re-run appends ZERO (the table is counted)."""
    sid = _linked(db)
    sec = master_get(db, sid, tenant_id=T)
    client = _edgar(_xml())

    appended, skipped, _rej, skips = _leg(db, client, sec)
    db.commit()

    # ``skipped`` counts fetch / parse failures; an other-issuer filing is a named Q18 skip instead
    assert (appended, skipped) == (0, 0)
    (skip,) = skips
    assert (skip.kind, skip.accession, skip.security_id) == (FORM4_OTHER_ISSUER, F4, sid)
    assert "1680247" in skip.reason and skip.other_cik == "0001680247"
    assert client.urls == [client.urls[0]] and f"/data/{int(OLD)}/" in client.urls[0]
    assert _count(db, sid) == 0
    again = _leg(db, client, sec)
    db.commit()
    assert again[0] == 0 and _count(db, sid) == 0


def test_an_XOM_issuer_Form_4_in_that_position_is_stored_on_the_successor_at_its_own_acceptance(db):
    """DIRECT-INPUT contract: the same real submissions row and document, with the issuer rewritten to the
    predecessor's CIK (the shape every Form 4 by Exxon's own insiders has). Stored on the successor's
    security, at the acceptance the predecessor's listing gives (2026-05-22T20:05:12Z); a re-run appends ZERO.
    """
    xml = _xml().replace("<issuerCik>0001680247</issuerCik>", f"<issuerCik>{OLD}</issuerCik>")
    assert xml != _xml()
    sid = _linked(db)
    sec = master_get(db, sid, tenant_id=T)
    client = _edgar(xml)

    appended, skipped, _rej, skips = _leg(db, client, sec)
    db.commit()

    assert appended > 0 and (skipped, skips) == (0, ())
    with db.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT accession, issuer_cik, accepted FROM fact_insider_txn WHERE security_id = %s",
            (sid,),
        )
        rows = cur.fetchall()
    assert [(r["accession"], r["issuer_cik"], r["accepted"]) for r in rows] == [
        (F4, "34088", datetime(2026, 5, 22, 20, 5, 12, tzinfo=timezone.utc))
    ]
    before = _count(db, sid)
    assert before == appended
    again = _leg(db, client, sec)
    db.commit()
    assert again[0] == 0 and _count(db, sid) == before


# --- same-ticker pairs that are NOT successions: never recommended ---------------------------------------


def test_a_SPAC_merger_pair_is_never_recommended(db):
    """XRPN: the merged company (CIK 0002092592, the real map lists XRPN and XRPNW for it) beside the SPAC shell's
    row. The shell deregistered (a 15-12G) but neither side filed an 8-K12B, so no succession report triggers a
    link. DIRECT-INPUT: the shell's CIK is a placeholder (not in the copied files) and the member's submissions
    rows list the de-SPAC forms (8-K, 425, S-4, Form 3/4) with no 8-K12B; the shell's 15-12G is the shell's own.
    """
    member = _row(db, "XRPN", "0002092592", "Evernorth Holdings Inc.")
    _row(db, "XRPN", "0009990001", "the SPAC shell (placeholder CIK)")
    forms = ["8-K", "8-K/A", "425", "S-4/A", "3", "4"]
    subs = {
        "tickers": ["XRPN", "XRPNW"],
        "filings": {
            "recent": {
                "form": forms,
                "accessionNumber": [f"0009990002-26-{i:06d}" for i in range(len(forms))],
                "filingDate": ["2026-09-01"] * len(forms),
                "primaryDocument": ["d.htm"] * len(forms),
                "items": [""] * len(forms),
            }
        },
    }
    shell_forms = {"filings": {"recent": {**subs["filings"]["recent"], "form": ["15-12G"] * 6}}}
    assert succession_filings(subs) == () and succession_filings(shell_forms) == ()
    live = fx.FixtureEdgar({TICKER_MAP_CACHE_KEY: _data()["ticker_map"]})

    scan = _scan(_member(member, "XRPN", subs), live=live, cache_client=fx.FixtureEdgar({}))

    assert scan.evaluated and scan.links == () and scan.rows == ()
    assert scan.fetches == 0  # nothing triggered: not even the map is read


def test_a_PREFERRED_re_attributed_to_another_registrant_is_never_recommended(db):
    """PCG-PA: SEC's real map gives the preferred to the utility (CIK 0000075488) and PCG to the parent (CIK
    0001004980). Neither filed a succession report, and both CIKs are still listed, so neither row could
    qualify as a predecessor even if one did. DIRECT-INPUT: the members' submissions rows (no 8-K12B).
    """
    utility = _row(db, "PCG-PA", "0000075488", "PACIFIC GAS & ELECTRIC Co")
    parent = _row(db, "PCG-PA", "0001004980", "PG&E Corp")
    listed = _listed_by_cik(parse_ticker_map(_data()["ticker_map"]))
    assert listed["0000075488"] == ("PCG-PA",) and listed["0001004980"] == ("PCG",)
    subs = {
        "filings": {
            "recent": {
                "form": ["8-K", "10-Q", "424B2"],
                "accessionNumber": [
                    "0009990003-26-000001",
                    "0009990003-26-000002",
                    "0009990003-26-000003",
                ],
                "filingDate": ["2026-09-01"] * 3,
                "primaryDocument": ["d.htm"] * 3,
                "items": [""] * 3,
            }
        }
    }
    live = fx.FixtureEdgar({TICKER_MAP_CACHE_KEY: _data()["ticker_map"]})
    for sid in (utility, parent):
        scan = _scan(_member(sid, "PCG-PA", subs), live=live, cache_client=fx.FixtureEdgar({}))
        assert scan.evaluated and scan.links == ()
