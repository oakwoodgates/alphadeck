"""S31 — a successor issuer's PREDECESSOR history: the nightly detector's link recommendation
(``pipeline/successor_cik.py``, ``PredecessorRow``), the four filing legs over the CIK lineage
(``pipeline/ingest_thesis.py``), the insider reader's own-CIK set (``db/insider_resolution.py``) and the
backfill CLI's dry run (``pipeline/backfill_predecessor_filings.py``).

The detector runs on the REAL measured shapes (``tests/fixtures/edgar/successor_cik_2026_10.json``): UROY
re-registered as a successor issuer (0001711570 -> 0002143673, 8-K12B 2026-07-28, the old CIK's 15-12G
2026-07-31). Both states the master can be in are built: TWO rows (the company list inserted the new CIK's row
beside the old one: the link is recommended) and ONE row re-pointed by a T7 adopt (already ratified: no link
row). The leg tests are direct-input contracts (placeholder CIKs and accessions; the sample Form 4 rewritten to
name the URL's CIK as its issuer, ``test_ingest_thesis._xml_for``)."""

from __future__ import annotations

import time
import uuid
from datetime import date, datetime, timedelta, timezone

from db.insider_resolution import load_inputs
from db.session import DEFAULT_TENANT_ID, connect
from ingest.edgar.submissions import edgar_tickers
from ingest.edgar.succession import TICKER_MAP_CACHE_KEY, succession_filings
from pipeline import backfill_predecessor_filings as BF
from pipeline import ingest_thesis as IT
from pipeline.cron_run_log import list_run_logs, write_cron_run_log
from pipeline.daily import ThesisRunResult
from pipeline.ingest_thesis import NameResult
from pipeline.successor_cik import (
    carried_successors,
    keys_of,
    previous_successor_keys,
    report_lines,
    run_successor_scan,
)
from repositories import predecessor_link_repo
from securities.master import get as master_get
from skips.tally import SkipTally
from tests import successor_cik_fixtures as fx
from tests.pipeline.test_ingest_thesis import _FakeClient, _subs

T = DEFAULT_TENANT_ID
OLD = "0001711570"  # UROY's predecessor (the fixture's stored CIK)
NEW = "0002143673"  # UROY's successor CIK
_OCT16 = date(2026, 10, 16)
_FAR = datetime(2100, 1, 1, tzinfo=timezone.utc)


def _row(db, ticker: str, cik: str, name: str | None = None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, T, ticker, cik, name, "2026-01-01"),
        )
    db.commit()
    return sid


def _successor_member(sid: uuid.UUID) -> NameResult:
    """The NameResult the ingest builds for a row on the NEW CIK: its symbols and its own succession reports,
    both read from the successor's real submissions doc."""
    doc = fx.successor_doc("UROY")
    return NameResult(
        "UROY",
        sid,
        0,
        0,
        edgar_tickers=edgar_tickers(doc),
        succession_filings=succession_filings(doc),
    )


def _results(sid: uuid.UUID, thesis=None) -> list[ThesisRunResult]:
    return [
        ThesisRunResult(
            thesis_id=thesis or uuid.uuid4(),
            name="T1",
            recorded=False,
            ingested=[_successor_member(sid)],
        )
    ]


def _scan(results, *, live=None, cache=None, previous=lambda: None):
    return run_successor_scan(
        results=results,
        allow_live=True,
        connect=connect,
        previous=previous,
        clock=time.perf_counter,
        live_client=live or fx.FixtureEdgar(fx.network_docs("UROY")),
        cache_client=cache or fx.FixtureEdgar(fx.cache_docs("UROY")),
    )


# --- the detector: a recommendation, never a write --------------------------------------------------------


def test_STATE_B_two_rows_the_old_cik_row_is_RECOMMENDED_with_its_real_evidence(db):
    """The new CIK's row beside the old one (same ticker): SEC's map lists nothing for the old CIK, so it is the
    one qualifying sibling. Its evidence comes from the cache (the ingest's copy): the ticker map is the one
    request."""
    sid = _row(db, "UROY", NEW, "Uranium Royalty Corp.")
    old = _row(db, "UROY", OLD, "Uranium Royalty Corp.")
    live = fx.FixtureEdgar(fx.network_docs("UROY"))
    cache = fx.FixtureEdgar(fx.cache_docs("UROY"))

    scan = _scan(_results(sid), live=live, cache=cache)

    assert scan.evaluated and scan.error is None and scan.rows == ()  # the T7 rule does not fire
    (row,) = scan.links
    assert (row.security_id, row.member_cik, row.recommended) == (sid, NEW, OLD)
    assert [(f.form, f.filed) for f in row.succession_filings] == [("8-K12B", date(2026, 7, 28))]
    (c,) = row.candidates
    assert (c.security_id, c.cik, c.listed, c.qualifies) == (old, OLD, (), True)
    assert c.entity_name == "Uranium Royalty Corp. /CA"
    assert [(d.form, d.filed) for d in c.deregistrations] == [("15-12G", date(2026, 7, 31))]
    assert (
        row.label == "UROY: successor issuer (8-K12B 2026-07-28), link predecessor CIK 0001711570"
    )
    assert row.key == f"{sid}:predecessor:{OLD}"
    assert scan.fetches == 1 and live.keys == [TICKER_MAP_CACHE_KEY]
    assert cache.keys == [f"submissions/CIK{OLD}.json"]
    assert scan.new_links == scan.links and scan.new_labels == (row.label,)
    # the detector writes nothing: no link stands until the steward confirms (invariant #10)
    assert predecessor_link_repo.standing_links(db) == []


def test_an_UNCACHED_predecessor_doc_costs_one_network_read(db):
    sid = _row(db, "UROY", NEW)
    _row(db, "UROY", OLD)
    docs = {**fx.network_docs("UROY"), **fx.cache_docs("UROY")}
    live = fx.FixtureEdgar(docs)

    scan = _scan(_results(sid), live=live, cache=fx.FixtureEdgar({}))

    (row,) = scan.links
    assert row.recommended == OLD and row.candidates[0].deregistrations
    assert scan.fetches == 2 and live.keys[1] == f"submissions/CIK{OLD}.json"


def test_with_NO_sibling_row_the_predecessor_is_UNKNOWN_and_no_request_is_made(db):
    """No other row holds the symbol: nothing is guessed (invariant #11); the steward types the CIK."""
    sid = _row(db, "UROY", NEW)
    live = fx.FixtureEdgar(fx.network_docs("UROY"))

    scan = _scan(_results(sid), live=live)

    (row,) = scan.links
    assert row.candidates == () and row.recommended is None
    assert row.label == "UROY: successor issuer (8-K12B 2026-07-28), predecessor unknown"
    assert row.key == f"{sid}:predecessor:unknown"
    assert scan.fetches == 0


def test_a_sibling_SEC_still_LISTS_is_shown_but_never_recommended(db):
    """A direct-input contract: a sibling row holding the symbol on a CIK SEC's map still lists (here the
    fixture's REAX successor CIK) is a live company, not a predecessor. Shown, unread, not recommended.
    """
    sid = _row(db, "UROY", NEW)
    _row(db, "UROY", "0002136387")
    live = fx.FixtureEdgar(fx.network_docs("UROY"))

    scan = _scan(_results(sid), live=live)

    (row,) = scan.links
    (c,) = row.candidates
    assert c.listed == ("REAX",) and not c.qualifies and c.entity_name is None
    assert row.recommended is None and scan.fetches == 1


def test_STATE_A_a_re_pointed_row_with_a_standing_adopt_needs_NO_link(db):
    """One row re-pointed by a T7 adopt: the prior CIK is already the steward's (no second confirm)."""
    sid = _row(db, "UROY", NEW)
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_cik_change (tenant_id, security_id, action, prior_cik, new_cik, prior_values, "
            "new_values, basis) VALUES (%s, %s, 'adopt', %s, %s, '{}', '{}', 'operator:adopt-cik')",
            (T, sid, OLD, NEW),
        )
    db.commit()
    live = fx.FixtureEdgar(fx.network_docs("UROY"))

    scan = _scan(_results(sid), live=live)

    assert scan.evaluated and scan.links == () and scan.rows == () and scan.fetches == 0
    assert report_lines(scan) == []


def test_a_CONFIRMED_link_takes_the_name_off_the_list(db):
    sid = _row(db, "UROY", NEW)
    _row(db, "UROY", OLD)
    predecessor_link_repo.link(db, sid, predecessor_cik=OLD, expected_successor=NEW, basis="t")
    db.commit()
    assert _scan(_results(sid)).links == ()


def test_the_link_row_PAGES_ONCE_and_is_carried_forward(db, tmp_path):
    sid = _row(db, "UROY", NEW)
    _row(db, "UROY", OLD)
    results = _results(sid)
    at = datetime(2026, 10, 17, 2, 30, tzinfo=timezone.utc)

    def _previous():
        return previous_successor_keys(base_dir=tmp_path)

    first = _scan(results, previous=_previous)
    assert [r.security_id for r in first.new_links] == [sid]
    assert report_lines(first)[0].startswith("PREDECESSOR CIK — NEW")
    write_cron_run_log(
        results,
        asof=_OCT16,
        allow_live=True,
        started_at=at,
        finished_at=at + timedelta(minutes=40),
        base_dir=tmp_path,
        successor=first,
    )
    (doc,) = list_run_logs(base_dir=tmp_path)
    assert keys_of(doc) == {f"{sid}:predecessor:{OLD}"}
    inv = carried_successors([doc])
    assert inv is not None and inv.link_source_of(sid)[0]["recommended"] == OLD
    assert inv.as_doc()["successor_cik"]["links"][0]["security_id"] == str(sid)

    second = _scan(results, previous=_previous)
    assert second.new_links == () and len(second.links) == 1
    assert report_lines(second) == [
        "1 known successor issuer(s) awaiting the steward's predecessor link (Admin page): UROY"
    ]


# --- the filing legs over the lineage (direct-input contracts) -------------------------------------------

P_CIK = "0000000111"  # a placeholder predecessor
S_CIK = "0000000222"  # a placeholder successor (the master's current CIK)


def _docs(monkeypatch, by_cik: dict[str, dict]) -> list[str]:
    """Serve one submissions doc per filer CIK; record which CIKs were read."""
    read: list[str] = []

    def _fetch(client, cik):
        read.append(str(cik))
        return by_cik[str(cik)]

    monkeypatch.setattr(IT, "fetch_submissions", _fetch)
    return read


def _two_filers(monkeypatch):
    """The successor lists S-1 and a filing both CIKs list (SHARED); the predecessor lists P-1, P-2, SHARED and
    an 8-K."""
    return _docs(
        monkeypatch,
        {
            S_CIK: _subs(["S-1", "SHARED"]),
            P_CIK: _subs(["P-1", "P-2", "SHARED"], form8ks=(("P-8K", "2026-05-03", "2.02"),)),
        },
    )


def _count(db, table: str, sid) -> int:
    with db.cursor() as cur:
        cur.execute(
            f"SELECT count(*) AS n FROM {table} WHERE security_id = %s",
            (sid,),  # noqa: S608 — fixed names
        )
        return cur.fetchone()["n"]


def _link(db, sid) -> uuid.UUID:
    out = predecessor_link_repo.link(
        db, sid, predecessor_cik=P_CIK, expected_successor=S_CIK, basis="t"
    )
    db.commit()
    return out.id


def _leg(db, client, sec):
    """The Form 4 leg with its own tally: ``(appended, skipped, txn_rejected, skips)``."""
    tally = SkipTally()
    out = IT._form4_leg(
        db, client, sec, tenant_id=T, skips=tally.reporter(security_id=sec.id, ticker=sec.ticker)
    )
    return (*out, tally.rows())


def test_with_NO_link_the_legs_read_only_the_current_cik(db, monkeypatch):
    sid = _row(db, "SUCC", S_CIK)
    read = _two_filers(monkeypatch)
    sec = master_get(db, sid, tenant_id=T)

    appended, *_ = _leg(db, _FakeClient(), sec)
    db.commit()

    assert set(read) == {S_CIK} and appended == 2 * 2  # two filings, two txns each
    assert _count(db, "fact_insider_txn", sid) == 4


def test_a_LINKED_predecessor_s_Form_4s_are_stored_on_the_successor_once_each(db, monkeypatch):
    """The predecessor's own Form 4s (its CIK as issuer) are this security's history; a filing both CIKs list is
    stored once (the current CIK's walk first); a re-run appends ZERO (the TABLE is counted)."""
    sid = _row(db, "SUCC", S_CIK)
    _link(db, sid)
    read = _two_filers(monkeypatch)
    sec = master_get(db, sid, tenant_id=T)

    appended, skipped, _rej, skips = _leg(db, _FakeClient(), sec)
    db.commit()

    assert read[0] == S_CIK and set(read) == {S_CIK, P_CIK}
    assert (appended, skipped, skips) == (4 * 2, 0, ())  # S-1, SHARED, P-1, P-2
    with db.cursor() as cur:
        cur.execute(
            "SELECT accession, issuer_cik FROM fact_insider_txn WHERE security_id = %s", (sid,)
        )
        by = {(r["accession"], r["issuer_cik"]) for r in cur.fetchall()}
    assert by == {  # the issuer CIK as the leg stores it (no leading zeros)
        ("S-1", "222"),
        ("SHARED", "222"),  # stored once, from the current CIK's walk
        ("P-1", "111"),
        ("P-2", "111"),
    }
    before = _count(db, "fact_insider_txn", sid)
    again = _leg(db, _FakeClient(), sec)
    db.commit()
    assert again[0] == 0 and _count(db, "fact_insider_txn", sid) == before


def test_the_8K_and_filing_index_legs_walk_the_lineage_and_link_each_filing_to_its_own_filer(
    db, monkeypatch
):
    sid = _row(db, "SUCC", S_CIK)
    _link(db, sid)
    _two_filers(monkeypatch)
    sec = master_get(db, sid, tenant_id=T)

    assert IT._form8k_leg(db, _FakeClient(), sec, tenant_id=T) == (1, 0)
    idx = IT._filing_index_leg(db, _FakeClient(), sec, tenant_id=T)
    db.commit()

    assert idx.appended == 5  # S-1, SHARED, P-1, P-2, P-8K: SHARED once
    with db.cursor() as cur:
        cur.execute(
            "SELECT accession, source_ref FROM fact_filing_index WHERE security_id = %s", (sid,)
        )
        refs = {r["accession"]: r["source_ref"] for r in cur.fetchall()}
    assert f"/data/{int(P_CIK)}/" in refs["P-1"] and f"/data/{int(S_CIK)}/" in refs["SHARED"]
    before = _count(db, "fact_filing_index", sid)
    assert IT._filing_index_leg(db, _FakeClient(), sec, tenant_id=T).appended == 0
    assert _count(db, "fact_filing_index", sid) == before


def test_an_UNDONE_link_returns_the_legs_to_the_current_cik(db, monkeypatch):
    sid = _row(db, "SUCC", S_CIK)
    link_id = _link(db, sid)
    predecessor_link_repo.undo(db, link_id, basis="operator:undo")
    db.commit()
    read = _two_filers(monkeypatch)
    sec = master_get(db, sid, tenant_id=T)

    _leg(db, _FakeClient(), sec)
    db.commit()

    assert set(read) == {S_CIK}


def test_the_insider_reader_counts_a_LINKED_predecessor_as_the_company_s_own_until_undone(db):
    sid = _row(db, "SUCC", S_CIK)
    assert load_inputs(db, [sid], known_at=_FAR, tenant_id=T).own_ciks[str(sid)] == {"222"}
    link_id = _link(db, sid)
    assert load_inputs(db, [sid], known_at=_FAR, tenant_id=T).own_ciks[str(sid)] == {"222", "111"}
    predecessor_link_repo.undo(db, link_id, basis="operator:undo")
    db.commit()
    assert load_inputs(db, [sid], known_at=_FAR, tenant_id=T).own_ciks[str(sid)] == {"222"}


# --- the backfill CLI's dry run (read-only) -------------------------------------------------------------


def test_the_backfill_DRY_RUN_counts_the_unstored_predecessor_filings_by_family(db, monkeypatch):
    sid = _row(db, "SUCC", S_CIK)
    _row(db, "OTHR", "0000000444")  # no predecessor: not a target
    _link(db, sid)
    assert BF.targets(db, None) == {sid: (P_CIK,)}
    assert BF.targets(db, [sid]) == {sid: (P_CIK,)}

    monkeypatch.setattr(
        BF,
        "fetch_submissions",
        lambda client, cik: _subs(["P-1", "P-2"], form8ks=(("P-8K", "2026-05-03", "2.02"),)),
    )
    pv = BF.preview(db, sid, (P_CIK,), object(), tenant_id=T)
    assert pv.by_predecessor == {P_CIK: {"form 4": 2, "8-K": 1}}
    assert pv.lines()[1] == f"  predecessor CIK {P_CIK}: 3 new filing(s): 1 8-K, 2 form 4"

    def _miss(client, cik):
        raise LookupError("not cached")

    monkeypatch.setattr(BF, "fetch_submissions", _miss)
    assert BF.preview(db, sid, (P_CIK,), object(), tenant_id=T).by_predecessor == {P_CIK: None}
