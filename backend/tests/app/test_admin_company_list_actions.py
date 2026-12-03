"""S28 PR 2 — the steward's actions on the company-list conflicts, end to end: the REAL refresh
(``pipeline.populate_master.run``) writes the run artifact, the status read lists the conflicts, and the routes
under ``/admin/company-list/conflicts`` act on them by key.

The shape is PR 1's (``test_admin_master_conflicts``: fictional tickers, placeholder CIKs ``00019900xx``). Two
conflicts touch a live basket (owed): GXRO, a rename of our GXMNF member onto a row whose CIK SEC no longer lists
(``held_by_delisted_row``), and OXBK, a new primary line onto a trust row a live card holds. SXPN is the same
delisted-holder rename on a row no basket holds (quiet).

- Acknowledge / Revoke: a flag that writes only its own table (the master, the ticker history and the repair log
  are counted); idempotent; a stale key and a quiet row are 409s; it carries across refreshes while the key
  stands, and ``attention`` follows the owed rows.
- The rename: offered only for ``held_by_delisted_row``; applied through the refresh's writers (the holder row is
  never written); a ticker lookup answers our row; the next refresh clears the conflict; the Undo restores the
  row exactly, pin included; every refusal the rule names is a 409.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest

from db.session import DEFAULT_TENANT_ID, connect
from domain.market_time import market_today
from ingest.prices.eod_loader import ingest_prices
from pipeline.populate_master import ack_key
from pipeline.run_lock import LOCK_ID_MASTER_REFRESH, LOCK_NAMESPACE
from repositories import price_feed_repo
from securities import master
from tests.app.test_admin_master_conflicts import (
    _DEC5,
    GOLD_CO,
    MINER,
    OLD_PHARMA,
    _basket,
    _refresh,
    _row,
    _sec_rows,
    conflict_shape,  # noqa: F401 — PR 1's fixture, read through ``shape`` below
)


@pytest.fixture
def shape(request):
    """PR 1's master before the Nov 28 refresh (``conflict_shape``), under a name that does not shadow the import."""
    return request.getfixturevalue("conflict_shape")


ACK = "/admin/company-list/conflicts/acknowledge"
RENAME = "/admin/company-list/conflicts/rename"


def _status(client) -> dict:
    return client.get("/admin/status").json()["master_refresh"]


def _by(mr: dict) -> dict[str, dict]:
    return {c["ticker"]: c for c in mr["conflicts"]}


def _counts(db) -> dict[str, int]:
    db.rollback()
    out = {}
    with db.cursor() as cur:
        for t in (
            "security_master",
            "security_ticker_history",
            "price_symbol_change",
            "company_list_conflict_ack",
            "security_ticker_change",
        ):
            cur.execute(f"SELECT count(*) AS n FROM {t}")  # noqa: S608 — fixed table names
            out[t] = cur.fetchone()["n"]
    return out


def _master_row(db, sid) -> dict:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            "SELECT ticker, name, exchange, is_primary, price_symbol, price_symbol_basis, cik "
            "FROM security_master WHERE id = %s",
            (sid,),
        )
        return dict(cur.fetchone())


def _bar(d: date) -> dict:
    return {"d": d, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 100.0}


# --- Acknowledge / Revoke -------------------------------------------------------------------------------


def test_acknowledge_quiets_an_owed_conflict_and_writes_only_its_own_table(
    client, db, shape, tmp_path
):
    assert _refresh(tmp_path, _sec_rows()) == 0
    mr = _status(client)
    rows = _by(mr)
    assert [c["ticker"] for c in mr["conflicts"] if c["owed"]] == ["GXRO", "OXBK"]
    assert mr["attention"] is True and rows["GXRO"]["acknowledgment"] is None
    before = _counts(db)

    r = client.post(
        ACK, json={"key": rows["GXRO"]["key"], "reason": "the member's own rename waits"}
    )
    assert r.status_code == 200, r.text
    ack = r.json()
    assert (ack["action"], ack["ticker"], ack["reason"]) == (
        "acknowledge",
        "GXRO",
        "the member's own rename waits",
    )
    assert ack["actor"]  # the steward's email

    after = _counts(db)
    assert after["company_list_conflict_ack"] == before["company_list_conflict_ack"] + 1
    assert {k: v for k, v in after.items() if k != "company_list_conflict_ack"} == {
        k: v for k, v in before.items() if k != "company_list_conflict_ack"
    }  # a flag, never a fix: the company list is untouched

    mr = _status(client)
    gxro = _by(mr)["GXRO"]
    assert gxro["owed"] is False and gxro["touches_basket"] is True
    assert gxro["acknowledgment"]["id"] == ack["id"]
    assert [c["ticker"] for c in mr["conflicts"] if c["owed"]] == ["OXBK"]
    assert mr["conflicts"][0]["ticker"] == "OXBK"  # the owed row leads
    assert mr["attention"] is True  # OXBK is still owed

    # idempotent: the same key answers the standing row, and the table does not grow
    again = client.post(ACK, json={"key": gxro["key"], "reason": "again"})
    assert again.status_code == 200 and again.json()["id"] == ack["id"]
    assert _counts(db) == after

    oxbk = _by(mr)["OXBK"]
    assert (
        client.post(ACK, json={"key": oxbk["key"], "reason": "trust row, known"}).status_code == 200
    )
    mr = _status(client)
    assert not any(c["owed"] for c in mr["conflicts"]) and mr["attention"] is False


def test_revoke_makes_it_owed_again_and_is_append_only(client, db, shape, tmp_path):
    assert _refresh(tmp_path, _sec_rows()) == 0
    key = _by(_status(client))["GXRO"]["key"]
    ack = client.post(ACK, json={"key": key, "reason": "seen"}).json()
    n = _counts(db)["company_list_conflict_ack"]

    r = client.post(f"/admin/company-list/conflicts/acks/{ack['id']}/revoke")
    assert r.status_code == 200, r.text
    assert (r.json()["action"], r.json()["revokes"]) == ("revoke", ack["id"])
    assert _counts(db)["company_list_conflict_ack"] == n + 1
    gxro = _by(_status(client))["GXRO"]
    assert gxro["owed"] is True and gxro["acknowledgment"] is None

    assert client.post(f"/admin/company-list/conflicts/acks/{ack['id']}/revoke").status_code == 409
    assert (
        client.post(f"/admin/company-list/conflicts/acks/{uuid.uuid4()}/revoke").status_code == 404
    )
    # acknowledged again: a NEW row (the old one stays revoked)
    again = client.post(ACK, json={"key": key, "reason": "seen twice"}).json()
    assert again["id"] != ack["id"] and _counts(db)["company_list_conflict_ack"] == n + 2


def test_a_stale_key_and_a_quiet_row_are_refused(client, db, shape, tmp_path):
    assert _refresh(tmp_path, _sec_rows()) == 0
    rows = _by(_status(client))
    before = _counts(db)
    stale = client.post(ACK, json={"key": rows["GXRO"]["key"] + "x", "reason": "seen"})
    assert stale.status_code == 409 and "changed or cleared" in stale.json()["detail"]
    quiet = client.post(ACK, json={"key": rows["SXPN"]["key"], "reason": "seen"})
    assert quiet.status_code == 409 and "quiet" in quiet.json()["detail"]
    assert client.post(ACK, json={"key": rows["GXRO"]["key"], "reason": ""}).status_code == 422
    assert _counts(db) == before


def test_an_acknowledgment_carries_across_refreshes_while_its_key_stands(
    client, db, shape, tmp_path
):
    assert _refresh(tmp_path, _sec_rows()) == 0
    key = _by(_status(client))["GXRO"]["key"]
    client.post(ACK, json={"key": key, "reason": "seen"})
    assert _refresh(tmp_path, _sec_rows(), at=_DEC5) == 0
    gxro = _by(_status(client))["GXRO"]
    assert gxro["key"] == key and gxro["refreshes_seen"] == 2
    assert gxro["acknowledgment"] is not None and gxro["owed"] is False


def test_the_key_names_every_holder():
    c = {
        "kind": "rename",
        "cik": "0001990001",
        "ticker": "GXRO",
        "old_ticker": "GXMNF",
        "security_id": "a",
        "holders": [{"cik": "0001990032", "security_id": "b"}],
    }
    other = {**c, "holders": [{"cik": "0001990032", "security_id": "c"}]}
    two = {**c, "holders": [*c["holders"], {"cik": "0001990039", "security_id": None}]}
    assert len({ack_key(c), ack_key(other), ack_key(two)}) == 3
    assert ack_key({**c, "detail": "x", "first_seen": "2026-11-28"}) == ack_key(c)


# --- the steward rename ---------------------------------------------------------------------------------


def test_the_rename_is_offered_only_for_a_delisted_holder(client, db, shape, tmp_path):
    assert _refresh(tmp_path, _sec_rows()) == 0
    offered = {c["ticker"] for c in _status(client)["conflicts"] if c["rename_offer"]}
    assert offered == {"GXRO", "SXPN"}
    before = _counts(db)
    for t in ("PXUT-PA", "OXBK", "SXAT"):  # held, held by a basket row, listed twice
        r = client.post(RENAME, json={"key": _by(_status(client))[t]["key"]})
        assert r.status_code == 409 and t in r.json()["detail"], r.text
    assert _counts(db) == before


def test_apply_rename_then_the_next_refresh_clears_it_and_undo_restores_exactly(
    client, db, shape, tmp_path
):
    assert _refresh(tmp_path, _sec_rows()) == 0
    ours, holder = shape["gxmnf"], shape["gxro"]
    prior, holder_before = _master_row(db, ours), _master_row(db, holder)
    before = _counts(db)

    r = client.post(RENAME, json={"key": _by(_status(client))["GXRO"]["key"]})
    assert r.status_code == 200, r.text
    change = r.json()
    assert (change["old_ticker"], change["new_ticker"], change["pinned"]) == (
        "GXMNF",
        "GXRO",
        False,
    )
    assert change["cik"] == MINER and change["undoable"] is True

    now = _master_row(db, ours)
    assert (now["ticker"], now["name"], now["exchange"], now["is_primary"]) == (
        "GXRO",
        "Example Mining Corp",
        "NYSE",
        True,
    )
    assert _master_row(db, holder) == holder_before  # the dead holder row is never written
    after = _counts(db)
    assert after["security_ticker_history"] == before["security_ticker_history"] + 1
    assert after["security_ticker_change"] == before["security_ticker_change"] + 1
    assert after["security_master"] == before["security_master"]
    # a ticker lookup answers the newest row holding GXRO: ours
    assert master.ids_for_tickers(db, ["GXRO"], tenant_id=DEFAULT_TENANT_ID)["GXRO"] == ours

    mr = _status(client)
    gxro = _by(mr)["GXRO"]
    assert gxro["renamed"]["id"] == change["id"] and gxro["owed"] is False
    assert gxro["moved_since"] is True and gxro["rename_offer"] is False
    assert [x["id"] for x in mr["renames"]] == [change["id"]]
    again = client.post(RENAME, json={"key": gxro["key"]})
    assert again.status_code == 409 and "already renamed" in again.json()["detail"]

    # the next refresh finds our CIK's row on its file ticker: the conflict clears, the Undo stays listed
    assert _refresh(tmp_path, _sec_rows(), at=_DEC5) == 0
    mr = _status(client)
    assert "GXRO" not in _by(mr) and len(mr["conflicts"]) == 10
    (listed,) = mr["renames"]
    assert listed["id"] == change["id"] and listed["undoable"] is True
    assert _master_row(db, ours) == now  # the refresh left the renamed row as it is

    u = client.post(f"/admin/company-list/conflicts/renames/{change['id']}/undo")
    assert u.status_code == 200, u.text
    assert (u.json()["action"], u.json()["new_ticker"]) == ("undo", "GXMNF")
    assert _master_row(db, ours) == prior
    assert _master_row(db, holder) == holder_before
    done = _counts(db)
    assert done["security_ticker_change"] == after["security_ticker_change"] + 1
    assert (
        done["security_ticker_history"] == after["security_ticker_history"] + 1
    )  # the reverse pair
    assert _status(client)["renames"] == []
    assert master.ids_for_tickers(db, ["GXRO"], tenant_id=DEFAULT_TENANT_ID)["GXRO"] == holder
    assert (
        client.post(f"/admin/company-list/conflicts/renames/{change['id']}/undo").status_code == 409
    )
    assert (
        client.post(f"/admin/company-list/conflicts/renames/{uuid.uuid4()}/undo").status_code == 404
    )


def test_a_row_with_a_tape_is_pinned_and_the_undo_reverses_the_pin(client, db, shape, tmp_path):
    ours = shape["ixph"]
    ingest_prices(db, ours, [_bar(date(2026, 6, d)) for d in (1, 2, 3)])
    db.commit()
    assert _refresh(tmp_path, _sec_rows()) == 0
    prior = _master_row(db, ours)
    assert prior["price_symbol"] is None

    change = client.post(RENAME, json={"key": _by(_status(client))["SXPN"]["key"]}).json()
    assert change["pinned"] is True
    now = _master_row(db, ours)
    assert (now["ticker"], now["price_symbol"], now["price_symbol_basis"]) == (
        "SXPN",
        "IXPH",
        "system:rename-pin",
    )

    # a later price change (the nightly auto-adopt, or the steward's) blocks the rename's undo until undone
    later = price_feed_repo.apply_change(
        db, ours, action="adopt", symbol="SXPN", basis="operator:adopt"
    )
    db.commit()
    blocked = client.post(f"/admin/company-list/conflicts/renames/{change['id']}/undo")
    assert blocked.status_code == 409 and "later price change" in blocked.json()["detail"]
    price_feed_repo.undo_change(db, later.id, basis="operator:undo")
    db.commit()

    u = client.post(f"/admin/company-list/conflicts/renames/{change['id']}/undo")
    assert u.status_code == 200, u.text
    assert _master_row(db, ours) == prior  # ticker, name, exchange, flag and price symbol, exactly
    with db.cursor() as cur:
        cur.execute(
            "SELECT action, basis FROM price_symbol_change WHERE security_id = %s ORDER BY created_at, id",
            (ours,),
        )
        assert [(r["action"], r["basis"]) for r in cur.fetchall()] == [
            ("set", "system:rename-pin"),
            ("adopt", "operator:adopt"),
            ("undo", "operator:undo"),
            ("undo", "steward:undo"),
        ]


def test_an_undo_refuses_when_the_row_changed_since(client, db, shape, tmp_path):
    assert _refresh(tmp_path, _sec_rows()) == 0
    change = client.post(RENAME, json={"key": _by(_status(client))["SXPN"]["key"]}).json()
    master.set_name(db, shape["ixph"], "Example Pharma Renamed", tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    before = _counts(db)
    r = client.post(f"/admin/company-list/conflicts/renames/{change['id']}/undo")
    assert r.status_code == 409 and "changed since" in r.json()["detail"]
    assert _counts(db) == before


def test_a_holder_with_a_live_tape_is_refused(client, db, shape, tmp_path):
    ingest_prices(db, shape["sxpn"], [_bar(market_today() - timedelta(days=1))])
    db.commit()
    assert _refresh(tmp_path, _sec_rows()) == 0
    sxpn = _by(_status(client))["SXPN"]
    assert sxpn["reading"] == "held_by_delisted_row" and sxpn["rename_offer"] is False
    before = _counts(db)
    r = client.post(RENAME, json={"key": sxpn["key"]})
    assert r.status_code == 409 and "live price tape" in r.json()["detail"]
    assert _counts(db) == before


def test_an_old_tape_on_the_holder_does_not_block_it(client, db, shape, tmp_path):
    ingest_prices(db, shape["sxpn"], [_bar(date(2026, 1, 5))])
    db.commit()
    assert _refresh(tmp_path, _sec_rows()) == 0
    assert _by(_status(client))["SXPN"]["rename_offer"] is True


def test_a_holder_that_joined_a_basket_since_is_refused(client, db, shape, tmp_path):
    assert _refresh(tmp_path, _sec_rows()) == 0
    key = _by(_status(client))["SXPN"]["key"]
    _basket(db, shape["sxpn"])
    r = client.post(RENAME, json={"key": key})
    assert r.status_code == 409 and "held by basket row" in r.json()["detail"]


def test_our_row_or_the_holder_moved_since_is_refused(client, db, shape, tmp_path):
    assert _refresh(tmp_path, _sec_rows()) == 0
    key = _by(_status(client))["SXPN"]["key"]
    with db.cursor() as cur:
        cur.execute(
            "UPDATE security_master SET cik = %s WHERE id = %s",
            ("0001990049", shape["sxpn"]),
        )
    db.commit()
    r = client.post(RENAME, json={"key": key})
    assert r.status_code == 409 and "CIK 0001990049" in r.json()["detail"]


def test_a_running_refresh_wins(client, db, shape, tmp_path):
    assert _refresh(tmp_path, _sec_rows()) == 0
    key = _by(_status(client))["SXPN"]["key"]
    other = connect()
    try:
        with other.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s, %s)", (LOCK_NAMESPACE, LOCK_ID_MASTER_REFRESH))
        before = _counts(db)
        r = client.post(RENAME, json={"key": key})
        assert r.status_code == 409 and "refresh is running" in r.json()["detail"]
        assert _counts(db) == before
    finally:
        other.close()
    assert client.post(RENAME, json={"key": key}).status_code == 200


@pytest.mark.parametrize("holder_cik", [GOLD_CO, OLD_PHARMA])
def test_the_holders_are_the_runs_dead_rows(client, db, shape, tmp_path, holder_cik):
    """The two delisted-holder renames name their holders by CIK, as the run saw them (a guard on the shape the
    tests above act on)."""
    assert _refresh(tmp_path, _sec_rows()) == 0
    rows = [
        c for c in _status(client)["conflicts"] if any(h["cik"] == holder_cik for h in c["holders"])
    ]
    assert len(rows) == 1 and rows[0]["reading"] == "held_by_delisted_row"


def test_a_second_primary_row_on_our_cik_refuses_the_rename(client, db, shape, tmp_path):
    """A second primary row of our CIK (here hand-made) refuses the rename: at most one primary per CIK."""
    assert _refresh(tmp_path, _sec_rows()) == 0
    key = _by(_status(client))["GXRO"]["key"]
    _row(db, MINER, "GXMNW", "Example Mining Corp")
    before = _counts(db)
    r = client.post(RENAME, json={"key": key})
    assert r.status_code == 409 and "two primary rows" in r.json()["detail"]
    assert _counts(db) == before
