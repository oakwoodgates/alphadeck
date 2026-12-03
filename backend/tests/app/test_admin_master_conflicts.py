"""S28 — the company-list CONFLICTS on ``GET /admin/status`` (``master_refresh.conflicts``), end to end: the REAL
refresh (``pipeline.populate_master.run``, ``--apply`` against a cached SEC file) plans and writes the run
artifact, and the status read lists what it left unapplied with the live overlay and its ``reading``.

The master and SEC's file build eleven conflicts of every shape the refresh produces, with fictional tickers,
names and placeholder CIKs ``00019900xx``: seven preferred lines of one utility that SEC lists under the
utility's CIK while its parent's rows hold them (``new_class``); a rename onto another company's live row
(``rename``); a new primary line onto an unrelated trust's row (``new_primary``); a new line SEC lists under two
CIKs at once (``new_class``, read ``listed_twice``); and a rename onto a delisted row whose CIK SEC's file no
longer lists (``rename``, read ``held_by_delisted_row``).

Nothing here settles a conflict: the status read writes nothing (tables counted).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from app.company_list_conflicts import conflicts_out
from app.schemas_api import AdminCikChangeOut, AdminPriceRepairsOut, AdminSuccessorRowOut
from db.session import DEFAULT_TENANT_ID
from pipeline import populate_master
from securities import sec_tickers

_NOV28 = datetime(2026, 11, 28, 14, 0, tzinfo=timezone.utc)  # Saturday 09:00 ET
_DEC5 = _NOV28 + timedelta(days=7)

UTILITY, PARENT = "0001990030", "0001990031"
MINER, GOLD_CO = "0001990001", "0001990032"
BANK_CO, TRUST = "0001990002", "0001990003"
TREASURY_CO, SATELLITE_CO = "0001990033", "0001990034"
PHARMA_CO, OLD_PHARMA = "0001990035", "0001990036"
PREFERREDS = ["PXUT-PA", "PXUT-PB", "PXUT-PC", "PXUT-PD", "PXUT-PG", "PXUT-PH", "PXUT-PI"]


def _row(db, cik, ticker, name, *, primary=True, exchange="NYSE") -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, cik, ticker, name, exchange, is_primary, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, cik, ticker, name, exchange, primary, date(2026, 8, 16)),
        )
    db.commit()
    return sid


def _basket(db, *sids) -> uuid.UUID:
    tid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, 't', 'n')",
            (tid, DEFAULT_TENANT_ID),
        )
        for i, sid in enumerate(sids):
            cur.execute(
                "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
                "SELECT %s, %s, %s, %s, ticker, '—', id FROM security_master WHERE id = %s",
                (uuid.uuid4(), DEFAULT_TENANT_ID, tid, i, sid),
            )
    db.commit()
    return tid


def _file(rows) -> dict:
    return {
        "fields": ["cik", "name", "ticker", "exchange"],
        "data": [[int(c), n, t, e] for c, n, t, e in rows],
    }


def _sec_rows() -> list[tuple]:
    return [
        (UTILITY, "Example Utility Co", "PXUT-PE", "NYSE"),
        *[(UTILITY, "Example Utility Co", t, "NYSE") for t in PREFERREDS],
        (PARENT, "Example Utility Holdings", "PXUT", "NYSE"),
        (MINER, "Example Mining Corp", "GXRO", "NYSE"),
        (BANK_CO, "Example Bank Holdings", "OXBKU", "Nasdaq"),
        (BANK_CO, "Example Bank Holdings", "OXBK", "Nasdaq"),
        (TREASURY_CO, "Example Treasury, Inc.", "AXST", "Nasdaq"),
        (TREASURY_CO, "Example Treasury, Inc.", "SXAT", "Nasdaq"),
        (SATELLITE_CO, "Example Satellite Corp", "SXAT", "Nasdaq"),
        (PHARMA_CO, "Example Pharma PLC", "SXPN", "Nasdaq"),
    ]


@pytest.fixture
def conflict_shape(db):
    """The master before the Nov 28 refresh: each company's row, and the rows already holding the tickers."""
    ids = {
        "pxut_pe": _row(db, UTILITY, "PXUT-PE", "Example Utility Co"),
        "pxut": _row(db, PARENT, "PXUT", "Example Utility Holdings"),
        **{t: _row(db, PARENT, t, "Example Utility Holdings", primary=False) for t in PREFERREDS},
        "gxmnf": _row(db, MINER, "GXMNF", "Example Mining Corp", exchange="OTC"),
        "gxro": _row(db, GOLD_CO, "GXRO", "Example Gold Corp"),
        "oxbku": _row(db, BANK_CO, "OXBKU", "Example Bank Holdings", exchange="Nasdaq"),
        "trust": _row(db, TRUST, "OXBK", "Example Royalty Trust"),
        "axst": _row(db, TREASURY_CO, "AXST", "Example Treasury, Inc.", exchange="Nasdaq"),
        "sxat": _row(db, SATELLITE_CO, "SXAT", "Example Satellite Corp", exchange="Nasdaq"),
        "ixph": _row(db, PHARMA_CO, "IXPH", "Example Pharma PLC", exchange="Nasdaq"),
        "sxpn": _row(db, OLD_PHARMA, "SXPN", "Example Therapeutics", exchange="Nasdaq"),
    }
    _basket(
        db, ids["gxmnf"], ids["trust"]
    )  # one live card holds our GXMNF row and the trust's OXBK row
    return ids


def _refresh(tmp_path, rows, *, at=_NOV28, fetch=None) -> int:
    cache = tmp_path / "sec_cache"
    sec_tickers.store_raw(_file(rows), cache)
    return populate_master.run(
        live=fetch is not None,
        apply=True,
        tenant_id=DEFAULT_TENANT_ID,
        now=lambda: at,
        fetch=fetch,
        fund_refresh=lambda: 0,
        cache_dir=cache,
        fund_cache_dir=tmp_path / "fund",
    )


def _counts(db) -> dict[str, int]:
    db.rollback()
    with db.cursor() as cur:
        out = {}
        for t in (
            "security_master",
            "security_ticker_history",
            "basket_member",
            "price_symbol_change",
        ):
            cur.execute(f"SELECT count(*) AS n FROM {t}")  # noqa: S608 — fixed table names
            out[t] = cur.fetchone()["n"]
    return out


def _by_ticker(body: dict) -> dict[str, dict]:
    return {c["ticker"]: c for c in body["master_refresh"]["conflicts"]}


def test_the_status_lists_the_eleven_conflicts_with_their_reading(
    client, db, conflict_shape, tmp_path
):
    assert _refresh(tmp_path, _sec_rows()) == 0
    before = _counts(db)

    body = client.get("/admin/status").json()
    mr = body["master_refresh"]

    assert mr["line"] == "Company list · refreshed Nov 28 · 0 new · 0 renames · 11 conflicts"
    assert mr["attention"] is True and mr["refreshed_on"] == "2026-11-28"
    assert mr["conflicts_from"] is None and mr["conflicts_error"] is None
    rows = _by_ticker(body)
    assert len(mr["conflicts"]) == 11 and set(rows) == {*PREFERREDS, "GXRO", "OXBK", "SXAT", "SXPN"}
    # the rows touching a live basket come first
    assert [c["ticker"] for c in mr["conflicts"][:2]] == ["GXRO", "OXBK"]
    assert [c["touches_basket"] for c in mr["conflicts"]] == [True] * 2 + [False] * 9

    pa = rows["PXUT-PA"]
    assert (pa["kind"], pa["cik"], pa["reading"]) == ("new_class", UTILITY, "held")
    (h,) = pa["holders"]
    assert (h["cik"], h["listed_in_file"], h["lists_ticker"]) == (PARENT, True, False)
    assert h["security_id"] == str(conflict_shape["PXUT-PA"]) and h["current_ticker"] == "PXUT-PA"

    gxro = rows["GXRO"]
    assert (gxro["kind"], gxro["old_ticker"], gxro["reading"]) == (
        "rename",
        "GXMNF",
        "held_by_delisted_row",
    )
    assert gxro["security_id"] == str(conflict_shape["gxmnf"]) and gxro["current_ticker"] == "GXMNF"
    assert gxro["cards"] == 1 and gxro["holders"][0]["cards"] == 0

    oxbk = rows["OXBK"]
    assert (oxbk["kind"], oxbk["reading"], oxbk["cards"]) == (
        "new_primary",
        "held_by_basket_row",
        0,
    )
    assert oxbk["holders"][0]["cards"] == 1 and oxbk["holders"][0]["listed_in_file"] is False

    sxat = rows["SXAT"]
    assert (sxat["kind"], sxat["cik"], sxat["reading"]) == (
        "new_class",
        TREASURY_CO,
        "listed_twice",
    )
    assert sxat["holders"][0]["cik"] == SATELLITE_CO and sxat["holders"][0]["lists_ticker"] is True

    sxpn = rows["SXPN"]
    assert (sxpn["kind"], sxpn["cik"], sxpn["old_ticker"]) == ("rename", PHARMA_CO, "IXPH")
    assert sxpn["reading"] == "held_by_delisted_row"
    assert sxpn["holders"][0]["cik"] == OLD_PHARMA and sxpn["holders"][0]["listed_in_file"] is False

    for c in mr["conflicts"]:
        assert c["first_seen"] == "2026-11-28" and c["refreshes_seen"] == 1
        assert c["moved_since"] is False and c["successor"] is None and c["detail"]
    assert _counts(db) == before  # the read wrote nothing


def test_a_conflict_carries_its_first_seen_and_one_that_drops_is_gone(
    client, db, conflict_shape, tmp_path
):
    assert _refresh(tmp_path, _sec_rows()) == 0
    # a week on, SEC's file no longer lists SXAT under Example Treasury: that conflict drops; the rest stand
    rows = [r for r in _sec_rows() if r[:3] != (TREASURY_CO, "Example Treasury, Inc.", "SXAT")]
    assert _refresh(tmp_path, rows, at=_DEC5) == 0

    mr = client.get("/admin/status").json()["master_refresh"]
    by = _by_ticker({"master_refresh": mr})
    assert mr["refreshed_on"] == "2026-12-05" and "SXAT" not in by and len(by) == 10
    assert {(c["first_seen"], c["refreshes_seen"]) for c in by.values()} == {("2026-11-28", 2)}

    # it comes back a week later: counted from that run again, not from its first sighting
    assert _refresh(tmp_path, _sec_rows(), at=_DEC5 + timedelta(days=7)) == 0
    sxat = _by_ticker(client.get("/admin/status").json())["SXAT"]
    assert (sxat["first_seen"], sxat["refreshes_seen"]) == ("2026-12-12", 1)


def test_a_failed_run_keeps_the_last_finished_conflicts_readable(
    client, db, conflict_shape, tmp_path
):
    assert _refresh(tmp_path, _sec_rows()) == 0

    def boom():
        raise RuntimeError("SEC 503")

    assert _refresh(tmp_path, _sec_rows(), at=_DEC5, fetch=boom) == 1

    mr = client.get("/admin/status").json()["master_refresh"]
    assert "refresh FAILED Dec 5" in mr["line"] and mr["attention"] is True
    assert mr["refreshed_on"] == "2026-11-28" and mr["conflicts_from"] == "2026-11-28"
    assert len(mr["conflicts"]) == 11


def test_the_overlay_marks_a_row_that_moved_since_the_refresh(client, db, conflict_shape, tmp_path):
    assert _refresh(tmp_path, _sec_rows()) == 0
    with (
        db.cursor() as cur
    ):  # someone renamed the old Example Therapeutics row off SXPN after the run
        cur.execute(
            "UPDATE security_master SET ticker = 'SXPNQ' WHERE id = %s", (conflict_shape["sxpn"],)
        )
    db.commit()
    sxpn = _by_ticker(client.get("/admin/status").json())["SXPN"]
    assert sxpn["moved_since"] is True and sxpn["holders"][0]["current_ticker"] == "SXPNQ"


def test_a_holder_the_same_run_renamed_away_reads_so(client, db, tmp_path):
    """Two companies swap: SEC gives our company SWAP while the company holding SWAP moves to SWAPB in the same
    file. The plan reads the master as it stood, so ours is a conflict, but its holder was renamed off the
    ticker by that very run: it clears at the next refresh."""
    ours = _row(db, "0001990010", "OLDA", "Ours Inc")
    holder = _row(db, "0001990011", "SWAP", "Holder Inc")
    rows = [
        ("0001990010", "Ours Inc", "SWAP", "NYSE"),
        ("0001990011", "Holder Inc", "SWAPB", "NYSE"),
    ]
    assert _refresh(tmp_path, rows) == 0
    (c,) = client.get("/admin/status").json()["master_refresh"]["conflicts"]
    assert (c["kind"], c["security_id"], c["reading"]) == (
        "rename",
        str(ours),
        "holder_renamed_away",
    )
    assert c["holders"][0]["security_id"] == str(holder)
    assert c["moved_since"] is True  # the holder now carries SWAPB

    assert _refresh(tmp_path, rows, at=_DEC5) == 0  # the next refresh applies the rename
    assert client.get("/admin/status").json()["master_refresh"]["conflicts"] == []


def _successor_shape(db, tmp_path) -> tuple[dict, uuid.UUID]:
    """A live-basket member whose ticker SEC now lists under a NEW CIK only (its own CIK left the file): the
    refresh will not insert the new company over the member (``new_company``)."""
    member = _row(db, "0001990020", "XMPL", "Example Holdings /OLD")
    _basket(db, member)
    assert _refresh(tmp_path, [("0001990021", "Example Holdings Inc", "XMPL", "NYSE")]) == 0
    doc = populate_master.latest_finished_master_run()
    return doc, member


def test_a_new_company_on_a_members_ticker_is_a_possible_successor_only_when_the_scan_names_it(
    db, tmp_path
):
    doc, member = _successor_shape(db, tmp_path)

    (c,), err = conflicts_out(db, doc, AdminPriceRepairsOut())
    assert err is None and c.kind == "new_company" and c.cik == "0001990021"
    assert c.reading == "held_by_basket_row" and c.successor is None and c.touches_basket

    # the nightly successor scan recommends ANOTHER CIK for the member: no match (CIK equality only)
    other = AdminSuccessorRowOut(
        security_id=member, ticker="XMPL", stored_cik="0001990020", recommended="0001990099"
    )
    (c,), _ = conflicts_out(db, doc, AdminPriceRepairsOut(successor=[other]))
    assert c.reading == "held_by_basket_row"

    rec = other.model_copy(update={"recommended": "0001990021"})
    (c,), _ = conflicts_out(db, doc, AdminPriceRepairsOut(successor=[rec]))
    assert c.reading == "possible_successor"
    assert (c.successor.holder_security_id, c.successor.state) == (member, "recommended")

    adopted = AdminCikChangeOut(
        id=uuid.uuid4(),
        security_id=member,
        ticker="XMPL",
        action="adopt",
        prior_cik="0001990020",
        new_cik="0001990021",
        basis="operator:adopt-cik",
        created_at=_NOV28,
        undoable=True,
    )
    (c,), _ = conflicts_out(db, doc, AdminPriceRepairsOut(cik_applied=[adopted]))
    assert c.reading == "possible_successor" and c.successor.state == "adopted"


def test_without_a_connection_the_rows_carry_the_runs_own_record(db, tmp_path):
    doc, member = _successor_shape(db, tmp_path)
    (c,), err = conflicts_out(None, doc)
    assert err is None and c.holders[0].cards == 1  # the run's own in_basket flag
    assert c.holders[0].current_ticker is None and c.reading == "held_by_basket_row"


def test_an_artifact_from_before_the_fields_reads_as_unknown(db, tmp_path):
    doc, _ = _successor_shape(db, tmp_path)
    for c in doc["plan"]["conflicts"]:
        for k in ("first_seen", "refreshes_seen"):
            c.pop(k)
        for h in c["holders"]:
            h.pop("listed_in_file")
            h.pop("lists_ticker")
    (c,), _ = conflicts_out(db, doc)
    assert c.first_seen is None and c.refreshes_seen is None
    assert c.holders[0].listed_in_file is None and c.reading == "held_by_basket_row"
