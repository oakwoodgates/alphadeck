"""R8-A — PIT PARITY for the Form 4/A resolution: the DuckDB replay mirror resolves ``fact_insider_txn``
byte-for-byte like Postgres (the ONE pure resolver, fed the same visible inputs), on REAL filings, at every
transaction instant that matters — before the links, after them, before and after the operator's decisions —
on both read shapes (the basket prefetch and the per-security read). Plus the PUBLIC clock (operator decision
2026-10-21): the live public read and the public mirror resolve identically; an amendment, its link and a SYSTEM
decision count from the 4/A's SEC acceptance, an OPERATOR decision from when the operator made it.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from db.clock import db_now
from db.insider_resolution import load_inputs
from db.session import DEFAULT_TENANT_ID
from domain.market_time import known_at_for_asof
from domain.security import SecurityIdentity
from ingest.edgar.form4 import ingest_form4
from replay.export import AUX_TABLES, export_snapshot
from replay.pit import ReplayPointInTimeData, connect_mirror
from repositories import cik_change_repo, insider_amendment_repo
from signals.base import PointInTimeData
from tests.form4a_fixtures import (
    FILINGS,
    amendments_of,
    ingest_amendment,
    ingest_originals,
    make_security,
    xml,
)
from tests.replay.test_pit_parity import _canon

T_ORIG = datetime(2026, 9, 1, 2, 30, tzinfo=timezone.utc)
T_LINK = datetime(2026, 10, 1, 2, 30, tzinfo=timezone.utc)
FAR = datetime(2100, 1, 1, tzinfo=timezone.utc)
_KEY = ("accession", "insider_name", "valid_from", "txn_seq")


def _seed(db) -> dict[str, object]:
    """Every disposition the resolver acts on, from the real filings: ATCH corrections, the FLS void, the TDG
    duplicates, the SKYT pair the row tie-break settles (a system-applied partial), the CVNA ambiguous pair (rule
    2b's system pick and its resolution at ingest — both decisions ride the mirror; the operator later undoes the
    pick and links the other filing), the
    IEHC 4/A whose same-day later filing the order test refuses, COIN / LFST / AMSC (several applied amendments
    of one original, composed), ONTO (a later 4/A whose own words SUPERSEDE the earlier amendment — the
    composition reads its remarks + footnotes, so both engines must carry them), ASTH-COMPOSE (a correction and
    a later restatement the rules cannot account for), the AZTA power-of-attorney void, the AVAV grant-only void the
    system resolved (its ``system:no-signal-effect`` decision rides the mirror too), the FRHC field change,
    and a VWAV other-issuer filing stored the way the leg stored it before R8-A."""
    sids: dict[str, object] = {}
    for t in (
        "ATCH",
        "FLS",
        "TDG",
        "SKYT",
        "CVNA",
        "IEHC-MISLINK",
        "COIN",
        "LFST",
        "AMSC",
        "ONTO",
        "ASTH-COMPOSE",
        "AZTA",
        "AVAV",
        "FRHC",
    ):
        sid = make_security(db, t)
        ingest_originals(db, sid, t, recorded_at=T_ORIG)
        for acc in amendments_of(t):
            ingest_amendment(db, sid, acc, recorded_at=T_LINK)
        sids[t] = sid
    vwav = make_security(db, "VWAV")
    ingest_form4(db, vwav, xml("0001731122-26-000909"), "0001731122-26-000909", recorded_at=T_ORIG)
    db.commit()
    sids["VWAV"] = vwav
    return sids


def _decide(db, sids) -> datetime:
    """The operator's decisions (recorded NOW): keep AZTA's buy (a keep stacked over the SYSTEM's application —
    R8-B), take FLS's void back from the system (revoke its application: pending, still suppressing), link +
    apply CVNA. Returns an instant BEFORE all of them."""
    before = db_now(db)
    db.commit()
    insider_amendment_repo.decide(
        db, sids["AZTA"], "0001193125-25-282945", "keep", reason="POA only", basis="operator:keep"
    )
    with db.cursor() as cur:
        cur.execute(
            "SELECT id FROM insider_amendment_decision WHERE security_id = %s AND basis LIKE 'system:%%'",
            (sids["FLS"],),
        )
        (system,) = cur.fetchall()
    insider_amendment_repo.revoke(db, system["id"], reason="mine", basis="operator:revoke")
    # CVNA: the system picked -000271 at ingest (rule 2b); the operator undoes that pick, links -000273
    insider_amendment_repo.undo_pick(
        db, sids["CVNA"], "0001690820-25-000275", reason="not that one", basis="operator:revoke"
    )
    insider_amendment_repo.link_candidate(
        db,
        sids["CVNA"],
        "0001690820-25-000275",
        "0001690820-25-000273",
        reason="S",
        basis="operator:link",
    )
    insider_amendment_repo.decide(
        db, sids["CVNA"], "0001690820-25-000275", "apply", reason="restated", basis="operator:apply"
    )
    db.commit()
    return before


def _assert_equal(live: list[dict], rep: list[dict]) -> None:
    lk = {tuple(_canon(r[c]) for c in _KEY): r for r in live}
    rk = {tuple(_canon(r[c]) for c in _KEY): r for r in rep}
    assert set(lk) == set(rk), set(lk) ^ set(rk)
    for k, lr in lk.items():
        rr = rk[k]
        assert set(lr) <= set(rr), set(lr) - set(rr)
        for col in lr:
            assert _canon(lr[col]) == _canon(rr[col]), (k, col, lr[col], rr[col])


@pytest.mark.parametrize("basket", [True, False], ids=["prefetch", "scoped"])
def test_the_mirror_resolves_amendments_exactly_like_postgres(db, tmp_path, basket):
    sids = _seed(db)
    before_decisions = _decide(db, sids)
    export_snapshot(db, tmp_path, workspace=DEFAULT_TENANT_ID)
    con = connect_mirror(tmp_path)
    ids = list(sids.values())
    asofs = (
        date(2025, 8, 15),
        date(2026, 3, 31),
        date(2026, 6, 15),
        date(2026, 6, 30),
        date(2026, 10, 1),
    )
    pins = (T_LINK - timedelta(seconds=1), T_LINK, before_decisions, FAR)
    checked = 0
    for asof in asofs:
        for known_at in pins:
            live = PointInTimeData(
                db,
                asof=asof,
                known_at=known_at,
                basket=ids if basket else None,
                workspace=DEFAULT_TENANT_ID,
            )
            rep = ReplayPointInTimeData(
                con,
                asof=asof,
                known_at=known_at,
                basket=ids if basket else None,
                workspace=DEFAULT_TENANT_ID,
            )
            for sid in ids:
                _assert_equal(live.insider_txns(sid), rep.insider_txns(sid))
                checked += 1
    assert checked == len(asofs) * len(pins) * len(ids)


def test_the_mirror_reads_the_sweep_exactly_like_postgres_before_and_after_it(db, tmp_path):
    """R8-B: the sweep's SYSTEM decisions (recorded NOW over links a pre-R8-B ingest left without one) — and the
    ROW MATCH they carry — resolve on the mirror byte-for-byte like Postgres, pinned before the sweep (FRHC's
    original title, FLS's buy and SMR's sale suppressed by pending voids, MRCY's two sales) and after it (FRHC's
    corrected title; MRCY's sales STAND beside the added grant; IEHC's sales restated by FIX words; SMR's sale
    back — its 4/A retracts nothing)."""
    sids = {}
    for t in ("FRHC", "FLS", "MRCY", "IEHC", "SMR"):
        sid = make_security(db, t)
        ingest_originals(db, sid, t, recorded_at=T_ORIG)
        for acc in amendments_of(t):
            ingest_amendment(db, sid, acc, recorded_at=T_LINK)
        sids[t] = sid
    with db.cursor() as cur:  # the decision-less backlog a pre-R8-B ingest left
        cur.execute("DELETE FROM insider_amendment_decision WHERE detail->>'via' = 'ingest'")
    db.commit()
    before_sweep = db_now(db)
    db.commit()
    insider_amendment_repo.sweep(db, security_ids=list(sids.values()))
    db.commit()
    export_snapshot(db, tmp_path, workspace=DEFAULT_TENANT_ID)
    con = connect_mirror(tmp_path)
    ids = list(sids.values())
    for known_at in (T_LINK, before_sweep, FAR):
        for asof in (date(2026, 6, 15), date(2026, 8, 31), date(2026, 10, 20)):
            live = PointInTimeData(
                db, asof=asof, known_at=known_at, basket=ids, workspace=DEFAULT_TENANT_ID
            )
            rep = ReplayPointInTimeData(
                con, asof=asof, known_at=known_at, basket=ids, workspace=DEFAULT_TENANT_ID
            )
            for sid in ids:
                _assert_equal(live.insider_txns(sid), rep.insider_txns(sid))
    pre = ReplayPointInTimeData(
        con, asof=date(2026, 10, 20), known_at=before_sweep, workspace=DEFAULT_TENANT_ID
    )
    post = ReplayPointInTimeData(
        con, asof=date(2026, 10, 20), known_at=FAR, workspace=DEFAULT_TENANT_ID
    )
    assert {r["insider_role"] for r in pre.insider_txns(sids["FRHC"])} == {
        "Chief Financial Officer"
    }
    assert {r["insider_role"] for r in post.insider_txns(sids["FRHC"])} == {
        "Special Advisor to CEO"
    }
    assert sorted(r["txn_code"] for r in pre.insider_txns(sids["MRCY"])) == ["S", "S"]
    assert sorted(r["txn_code"] for r in post.insider_txns(sids["MRCY"])) == ["A", "S", "S"]
    assert {r["accession"] for r in pre.insider_txns(sids["IEHC"])} == {"0001174947-26-000817"}
    assert {r["accession"] for r in post.insider_txns(sids["IEHC"])} == {"0001174947-26-000849"}
    assert "S" not in {r["txn_code"] for r in pre.insider_txns(sids["SMR"])}
    assert "S" in {r["txn_code"] for r in post.insider_txns(sids["SMR"])}


def test_parity_is_not_vacuous_the_resolution_moves_rows(db, tmp_path):
    """The parity above must compare RESOLVED reads, not two engines agreeing on raw rows: on the mirror the
    TDG duplicates collapse, the ATCH rows read code P, the FLS buy is gone and VWAV is screened."""
    sids = _seed(db)
    export_snapshot(db, tmp_path, workspace=DEFAULT_TENANT_ID)
    con = connect_mirror(tmp_path)
    rep = ReplayPointInTimeData(
        con,
        asof=date(2026, 10, 1),
        known_at=FAR,
        basket=list(sids.values()),
        workspace=DEFAULT_TENANT_ID,
    )
    assert {r["accession"] for r in rep.insider_txns(sids["TDG"])} == {"0001352573-26-000008"}
    assert {r["txn_code"] for r in rep.insider_txns(sids["ATCH"])} == {"P"}
    assert "0001628280-26-035913" not in {r["accession"] for r in rep.insider_txns(sids["FLS"])}
    assert rep.insider_txns(sids["VWAV"]) == []
    pre = ReplayPointInTimeData(
        con,
        asof=date(2026, 10, 1),
        known_at=T_LINK - timedelta(seconds=1),
        workspace=DEFAULT_TENANT_ID,
    )
    assert {r["txn_code"] for r in pre.insider_txns(sids["ATCH"])} == {
        "A"
    }  # before the link: the original


def _mirror_ciks(con) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for sid, cik in con.execute("SELECT security_id, cik FROM security_cik").fetchall():
        out.setdefault(str(sid), set()).add(str(cik))
    return out


def test_the_mirror_carries_the_same_own_issuer_ciks_as_postgres_across_adopts_and_undos(
    db, tmp_path
):
    """Rule 2026-12-undone-cik-adopt-leaves-insider-read, both engines: the exported ``security_cik`` pairs are
    the Postgres reader's own-issuer sets (the CIK lineage), and each engine reads the same insider rows. Three
    placeholder securities through the real writers: an UNDONE adopt whose CIK brought a Form 4 in (the CIK is
    out, the row screened), a STANDING adopt (its prior CIK is in) and a CHAIN of two standing adopts. The one
    real input is the fixture Form 4 and its issuer CIK."""
    filed_under, acc = "0001894693", "0001731122-26-000909"

    def security(ticker: str, cik: str):
        sid = uuid.uuid4()
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
                "VALUES (%s, %s, %s, %s, %s)",
                (sid, DEFAULT_TENANT_ID, ticker, cik, "2020-01-01"),
            )
        db.commit()
        return sid

    def adopt(sid, prior: str, new: str):
        change = cik_change_repo.adopt(
            db,
            sid,
            new_cik=new,
            expected_cik=prior,
            identity=SecurityIdentity(),
            entity_name=None,
            basis="operator:adopt-cik",
        )
        db.commit()
        return change

    undone = security("ZZUND", "0009999991")
    wrong = adopt(undone, "0009999991", filed_under)
    ingest_form4(db, undone, xml(acc), acc, recorded_at=T_ORIG, member_cik=filed_under)
    db.commit()
    standing = security("ZZSTD", "0009999992")
    adopt(standing, "0009999992", "0009999993")
    chain = security("ZZCHN", "0009999994")
    adopt(chain, "0009999994", "0009999995")
    adopt(chain, "0009999995", "0009999996")
    ids = [undone, standing, chain]

    def check(path, expected: dict) -> None:
        export_snapshot(db, path, workspace=DEFAULT_TENANT_ID)
        con = connect_mirror(path)
        live = load_inputs(db, ids, known_at=FAR, tenant_id=DEFAULT_TENANT_ID).own_ciks
        assert live == {str(k): v for k, v in expected.items()}
        assert _mirror_ciks(con) == live
        kw = dict(asof=date(2026, 7, 31), known_at=FAR, workspace=DEFAULT_TENANT_ID)
        _assert_equal(
            PointInTimeData(db, **kw).insider_txns(undone),
            ReplayPointInTimeData(con, **kw).insider_txns(undone),
        )
        con.close()

    rest = {standing: {"9999992", "9999993"}, chain: {"9999994", "9999995", "9999996"}}
    (tmp_path / "standing").mkdir()
    check(tmp_path / "standing", {undone: {"9999991", "1894693"}, **rest})
    kw = dict(asof=date(2026, 7, 31), known_at=FAR, workspace=DEFAULT_TENANT_ID)
    assert PointInTimeData(db, **kw).insider_txns(undone)  # read while the adopt stands

    cik_change_repo.undo(db, wrong.id, basis="operator:undo")
    db.commit()
    (tmp_path / "undone").mkdir()
    check(tmp_path / "undone", {undone: {"9999991"}, **rest})
    assert PointInTimeData(db, **kw).insider_txns(undone) == []  # screened in both engines


def test_a_mirror_without_the_aux_tables_reads_unresolved(db, tmp_path):
    """A mirror exported BEFORE R8-A carries no aux files: it reads exactly what it held (no resolution);
    a PARTIAL aux set is a broken export and refuses to open."""
    sids = _seed(db)
    export_snapshot(db, tmp_path, workspace=DEFAULT_TENANT_ID)
    for t in AUX_TABLES:
        (tmp_path / f"{t}.parquet").unlink()
    con = connect_mirror(tmp_path)
    rep = ReplayPointInTimeData(
        con, asof=date(2026, 10, 1), known_at=FAR, workspace=DEFAULT_TENANT_ID
    )
    assert {r["txn_code"] for r in rep.insider_txns(sids["ATCH"])} == {"A"}
    export_snapshot(db, tmp_path, workspace=DEFAULT_TENANT_ID)
    (tmp_path / "insider_amendment_link.parquet").unlink()
    with pytest.raises(FileNotFoundError, match="partial insider-amendment aux set"):
        connect_mirror(tmp_path)


def test_public_clock_shows_an_amendment_at_its_sec_acceptance(db, tmp_path):
    sid = make_security(db, "ATCH")
    # originals carry their own acceptance (the public clock); the 4/As are linked "tonight" (system time)
    ingest_originals(db, sid, "ATCH", recorded_at=T_LINK)
    for acc in amendments_of("ATCH"):
        ingest_amendment(db, sid, acc, recorded_at=FAR - timedelta(days=1))
    export_snapshot(db, tmp_path, clock="public", workspace=DEFAULT_TENANT_ID)
    con = connect_mirror(tmp_path)
    first = min(FILINGS[a].accepted for a in amendments_of("ATCH"))  # 2026-09-29T01:01:24Z
    last = max(FILINGS[a].accepted for a in amendments_of("ATCH"))  # 2026-09-29T01:01:30Z
    asof = date(2026, 9, 28)
    # the originals were public at 17:22Z on 09-28; the 4/As at 21:01 ET the same market day
    before = ReplayPointInTimeData(
        con, asof=asof, known_at=first - timedelta(seconds=1), workspace=DEFAULT_TENANT_ID
    )
    assert {r["txn_code"] for r in before.insider_txns(sid)} == {"A"}
    after = ReplayPointInTimeData(con, asof=asof, known_at=last, workspace=DEFAULT_TENANT_ID)
    assert {r["txn_code"] for r in after.insider_txns(sid)} == {"P"}
    # lockstep's end of the 09-28 market day already holds the 4/As (accepted 21:01 ET that evening)
    eod = ReplayPointInTimeData(
        con, asof=asof, known_at=known_at_for_asof(asof, FAR), workspace=DEFAULT_TENANT_ID
    )
    assert {r["txn_code"] for r in eod.insider_txns(sid)} == {"P"}


@pytest.mark.parametrize("basket", [True, False], ids=["prefetch", "scoped"])
def test_the_public_mirror_resolves_amendments_exactly_like_the_live_public_read(
    db, tmp_path, basket
):
    """ONE public-clock definition, two engines: every disposition, every as-of, at the lockstep cap (the end
    of each market day — what the history views and a public backtest read) and at instants around the
    operator's decisions, the live ``PointInTimeData(clock="public")`` and the public mirror agree row for
    row. The links + system decisions were recorded "tonight" (``T_LINK``) and the operator's decisions NOW —
    on the public clock the former count from each 4/A's acceptance, the latter from when they were made.
    """
    sids = _seed(db)
    before_decisions = _decide(db, sids)
    export_snapshot(db, tmp_path, clock="public", workspace=DEFAULT_TENANT_ID)
    con = connect_mirror(tmp_path)
    ids = list(sids.values())
    checked = 0
    for asof in (date(2025, 8, 15), date(2026, 3, 31), date(2026, 6, 15), date(2026, 10, 1)):
        for known_at in (known_at_for_asof(asof, FAR), before_decisions, FAR):
            live = PointInTimeData(
                db,
                asof=asof,
                known_at=known_at,
                basket=ids if basket else None,
                clock="public",
                workspace=DEFAULT_TENANT_ID,
            )
            rep = ReplayPointInTimeData(
                con,
                asof=asof,
                known_at=known_at,
                basket=ids if basket else None,
                workspace=DEFAULT_TENANT_ID,
            )
            for sid in ids:
                _assert_equal(live.insider_txns(sid), rep.insider_txns(sid))
                checked += 1
    assert checked == 4 * 3 * len(ids)


def test_public_clock_counts_an_operator_decision_from_when_it_was_made(db, tmp_path):
    """AZTA's power-of-attorney 4/A: the SYSTEM resolved it at ingest (``T_LINK``) — no retraction language,
    so it KEPT the CFO's buy; on the public clock that reading of a public filing counts from the 4/A's
    acceptance. The OPERATOR then applied the void, undid that, and applied it again, NOW. An operator
    decision counts from when it was made: a read at the 4/A's acceptance reads the system's keep (the buy
    stands), a read after the operator's apply reads the buy voided — on the live public read and the mirror
    alike. Every decision rides the mirror with its honest ``recorded_at`` (the order the resolver reads —
    the newest standing verdict wins) beside ``public_at``."""
    sid = make_security(db, "AZTA")
    ingest_originals(db, sid, "AZTA", recorded_at=T_ORIG)
    ingest_amendment(db, sid, "0001193125-25-282945", recorded_at=T_LINK)
    db.commit()
    first = insider_amendment_repo.decide(
        db, sid, "0001193125-25-282945", "apply", reason="void", basis="operator:apply"
    )
    insider_amendment_repo.revoke(db, first["id"], reason="undo", basis="operator:revoke")
    insider_amendment_repo.decide(
        db, sid, "0001193125-25-282945", "apply", reason="void, again", basis="operator:apply"
    )
    db.commit()
    decided = db_now(db)
    db.commit()
    manifest = export_snapshot(db, tmp_path, clock="public", workspace=DEFAULT_TENANT_ID)
    con = connect_mirror(tmp_path)
    accepted = FILINGS["0001193125-25-282945"].accepted
    rows = con.execute(
        "SELECT action, basis, recorded_at, public_at FROM insider_amendment_decision"
    ).fetchall()
    assert manifest["aux_tables"]["insider_amendment_decision"]["rows"] == len(rows)
    operator = [r for r in rows if r[1].startswith("operator:")]
    system = [r for r in rows if r[1].startswith("system:")]
    assert sorted(r[0] for r in operator) == ["apply", "apply", "revoke"]
    assert all(r[3] == r[2] for r in operator)  # the operator's: when it was made
    assert system and all(r[3] == accepted for r in system)  # the system's: the 4/A's acceptance
    asof = date(2025, 11, 20)
    for known_at, buy_stands in ((accepted, True), (decided, False)):
        live = PointInTimeData(
            db, asof=asof, known_at=known_at, clock="public", workspace=DEFAULT_TENANT_ID
        )
        rep = ReplayPointInTimeData(con, asof=asof, known_at=known_at, workspace=DEFAULT_TENANT_ID)
        for view in (live, rep):
            assert any(r["txn_code"] == "P" for r in view.insider_txns(sid)) is buy_stands
