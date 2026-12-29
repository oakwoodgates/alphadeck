"""The editions RESET (0242, ``editions.reset``): one workspace back to Edition 0, deleting nothing.

A reset appends one ``edition_reset`` row; every read of the store then serves the workspace as if nothing
were published, the next edition is Edition 1 again, a retired edition is a 404 by number, and another
workspace is untouched. Every test counts the tables: no row leaves any edition table or ``calls``.
The card sits in a real user workspace, never the data tenant (invariant 12, rule 3): a reset refuses that one.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest

from app.auth import CurrentUser, require_super_admin, require_user
from app.main import app
from calls.assembler import assemble_call
from db.session import DEFAULT_TENANT_ID
from domain.config import DEFAULT_CONFIG
from domain.thesis import BasketMember
from editions import reset as reset_cli
from editions.run import _refusal
from repositories import editions_repo, thesis_repo
from repositories.insider_amendment_repo import earliest_edition_night
from tests.calls.factories import insider_event, make_thesis

ASOF = "2026-07-15"
CUT = datetime(2026, 7, 15, 2, 0, tzinfo=timezone.utc)
ENGINE = {"fingerprint": "f" * 64, "config_hash": "c" * 64, "code_sha": "abc1234def"}
EDITION_TABLES = (
    "edition",
    "edition_event",
    "edition_entry",
    "edition_call",
    "edition_outcome",
    "edition_cause",
    "calls",
)


def _security(db, ticker: str, cik: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, '2026-01-01')",
            (sid, DEFAULT_TENANT_ID, ticker, cik),
        )
    db.commit()
    return sid


def _workspace(db, label: str) -> uuid.UUID:
    wid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, name, kind) VALUES (%s, %s, 'workspace')", (wid, label)
        )
    db.commit()
    return wid


def thesis_in(db, workspace: uuid.UUID, sid: uuid.UUID, ticker: str):
    """A one-company card in ``workspace``."""
    t = make_thesis(
        id=uuid.uuid4(),
        tenant_id=workspace,
        basket=[BasketMember(ticker=ticker, role="Lead developer", security_id=sid)],
    )
    thesis_repo.upsert(db, t)
    db.commit()
    return t


def sign_in_on(workspace: uuid.UUID) -> None:
    """Sign the test client in as a steward of ``workspace`` (the autouse fixture signs in on ...0001)."""
    user = CurrentUser(
        id=uuid.UUID("00000000-0000-0000-0000-00000000a002"),
        email="reset@test.invalid",
        display_name="Reset steward",
        role="super_admin",
        workspace_id=workspace,
        principal="session",
    )
    app.dependency_overrides[require_user] = lambda: user
    app.dependency_overrides[require_super_admin] = lambda: user


def _publish(db, thesis, sid, *, number: int, label: str, first: date, cut: datetime) -> uuid.UUID:
    """One stored edition with one page and one join date, through the repo's own writer."""
    ev = insider_event(security_id=sid, liveness=120).model_copy(update={"asof": first})
    eid = editions_repo.publish_edition(
        db,
        tenant_id=thesis.tenant_id,
        number=number,
        label=label,
        causes=["initial"],
        engine=ENGINE,
        data_known_by=cut,
        pages=[assemble_call(thesis, [ev], first, DEFAULT_CONFIG)],
        entries=[
            {
                "thesis_id": str(thesis.id),
                "security_id": str(sid),
                "entry_date": first.isoformat(),
                "estimated": False,
                "method": "snapshot",
                "evidence": {},
            }
        ],
        computed_at=cut,
    )
    db.commit()
    return eid


def _counts(db) -> dict[str, int]:
    c = editions_repo.table_counts(db)
    db.commit()
    return c


def _assert_nothing_deleted(before: dict[str, int], after: dict[str, int]) -> None:
    for t in EDITION_TABLES:
        assert after[t] == before[t], t  # a reset appends to edition_reset only


@pytest.fixture
def seeded(db):
    sid = _security(db, "RSTA", "0000000301")
    thesis = thesis_in(db, _workspace(db, "reset-mine"), sid, "RSTA")
    _publish(db, thesis, sid, number=1, label="first re-run", first=date(2026, 7, 8), cut=CUT)
    _publish(
        db,
        thesis,
        sid,
        number=2,
        label="rule change",
        first=date(2026, 7, 9),
        cut=CUT + timedelta(days=1),
    )
    return thesis, sid


def test_a_dry_run_writes_nothing_and_names_what_it_would_retire(db, seeded):
    thesis, _ = seeded
    before = _counts(db)
    s = reset_cli.run_reset(db, tenant_id=thesis.tenant_id, apply=False)
    assert [e["number"] for e in s["retire"]] == [1, 2] and s["applied"] is False
    assert _counts(db) == before
    assert len(editions_repo.list_editions(db, tenant_id=thesis.tenant_id)) == 2


def test_reset_retires_every_edition_and_deletes_nothing(db, seeded):
    thesis, _ = seeded
    ws = thesis.tenant_id
    before = _counts(db)
    s = reset_cli.run_reset(db, tenant_id=ws, apply=True)
    after = _counts(db)
    assert s["applied"] is True and s["new_generation"] == 1
    _assert_nothing_deleted(before, after)
    assert after["edition_reset"] == before["edition_reset"] + 1
    assert s["counts_before"] == before and s["counts_after"] == after
    # every default read is Edition 0's
    assert editions_repo.list_editions(db, tenant_id=ws) == []
    assert editions_repo.newest(db, tenant_id=ws) is None
    assert (
        editions_repo.current_edition(db, tenant_id=ws) is None
    )  # the nightly and cut find nothing
    assert editions_repo.get_by_number(db, tenant_id=ws, number=1) is None
    assert editions_repo.get_by_cut(db, tenant_id=ws, data_known_by=CUT) is None
    assert earliest_edition_night(db, tenant_id=ws) is None
    last = editions_repo.last_reset(db, tenant_id=ws)
    assert last is not None and last.generation == 1
    assert [e["number"] for e in last.detail["retired"]] == [1, 2]


def test_after_a_reset_the_next_edition_is_edition_1(db, seeded):
    thesis, sid = seeded
    ws = thesis.tenant_id
    reset_cli.run_reset(db, tenant_id=ws, apply=True)
    assert (
        _refusal(db, ws, CUT) is None
    )  # publish no longer refuses: Edition 1 (and its cut) are free
    db.commit()
    _publish(db, thesis, sid, number=1, label="fresh start", first=date(2026, 7, 10), cut=CUT)
    eds = editions_repo.list_editions(db, tenant_id=ws)
    assert [(e.number, e.label, e.generation) for e in eds] == [(1, "fresh start", 1)]
    assert editions_repo.current_edition(db, tenant_id=ws).label == "fresh start"
    assert earliest_edition_night(db, tenant_id=ws) == date(2026, 7, 10)
    with pytest.raises(editions_repo.EditionExists):  # the new Edition 1 is as immutable as any
        _publish(db, thesis, sid, number=1, label="again", first=date(2026, 7, 10), cut=CUT)
    db.rollback()


def test_two_resets_keep_each_retired_set_distinguishable(db, seeded):
    thesis, sid = seeded
    ws = thesis.tenant_id
    first = reset_cli.run_reset(db, tenant_id=ws, apply=True)
    _publish(db, thesis, sid, number=1, label="second try", first=date(2026, 7, 10), cut=CUT)
    before = _counts(db)
    second = reset_cli.run_reset(db, tenant_id=ws, apply=True)
    _assert_nothing_deleted(before, _counts(db))
    assert (first["new_generation"], second["new_generation"]) == (1, 2)
    got = editions_repo.resets(db, tenant_id=ws)
    assert [(r.generation, [e["number"] for e in r.detail["retired"]]) for r in got] == [
        (1, [1, 2]),
        (2, [1]),
    ]
    assert got[0].at <= got[1].at
    # each stored edition still sits under the generation it was published in
    with db.cursor() as cur:
        cur.execute(
            "SELECT generation, number, label FROM edition WHERE tenant_id = %s "
            "ORDER BY generation, number",
            (ws,),
        )
        rows = [(r["generation"], r["number"], r["label"]) for r in cur.fetchall()]
    db.commit()
    assert rows == [(0, 1, "first re-run"), (0, 2, "rule change"), (1, 1, "second try")]
    assert editions_repo.list_editions(db, tenant_id=ws) == []
    # a third reset with nothing current writes nothing
    before = _counts(db)
    s = reset_cli.run_reset(db, tenant_id=ws, apply=True)
    assert s["applied"] is False and s["retire"] == [] and _counts(db) == before


def test_another_workspace_is_untouched(db, seeded):
    thesis, _ = seeded
    other = _workspace(db, "other")
    osid = _security(db, "RSTB", "0000000302")
    ot = thesis_in(db, other, osid, "RSTB")
    _publish(db, ot, osid, number=1, label="theirs", first=date(2026, 7, 8), cut=CUT)
    reset_cli.run_reset(db, tenant_id=thesis.tenant_id, apply=True)
    assert [e.label for e in editions_repo.list_editions(db, tenant_id=other)] == ["theirs"]
    assert editions_repo.current_generation(db, tenant_id=other) == 0
    assert editions_repo.resets(db, tenant_id=other) == []


def test_an_unknown_tenant_and_the_data_tenant_are_refused(db):
    before = _counts(db)
    with pytest.raises(reset_cli.ResetRefused, match="no tenant"):
        reset_cli.run_reset(db, tenant_id=uuid.uuid4(), apply=True)
    with pytest.raises(reset_cli.ResetRefused, match="not a user workspace"):
        reset_cli.run_reset(db, tenant_id=DEFAULT_TENANT_ID, apply=True)  # the data tenant
    assert _counts(db) == before


def test_the_reset_row_is_append_only(db, seeded):
    thesis, _ = seeded
    reset_cli.run_reset(db, tenant_id=thesis.tenant_id, apply=True)
    for stmt in ("UPDATE edition_reset SET detail = '{}'", "DELETE FROM edition_reset"):
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            with db.cursor() as cur:
                cur.execute(stmt)
        db.rollback()
    assert _counts(db)["edition_reset"] == 1
    # the fixture's own reset of the table: a TRUNCATE fires no row trigger
    with db.cursor() as cur:
        cur.execute("TRUNCATE edition_reset")
    db.commit()
    assert _counts(db)["edition_reset"] == 0


def test_over_the_wire_a_reset_workspace_reads_edition_0(client, db, seeded):
    thesis, sid = seeded
    sign_in_on(thesis.tenant_id)
    # warm the reads first, so a stale cache would show
    assert client.get("/scoreboard/editions").json()["default"] == 2
    assert client.get("/scoreboard", params={"asof": ASOF, "edition": 1}).status_code == 200

    reset_cli.run_reset(db, tenant_id=thesis.tenant_id, apply=True)
    body = client.get("/scoreboard/editions").json()
    assert body["default"] == 0
    assert [e["number"] for e in body["editions"]] == [0]
    assert client.get("/scoreboard", params={"asof": ASOF}).json()["edition"]["number"] == 0
    for n in (1, 2):  # a retired edition is not reachable by number
        assert client.get("/scoreboard", params={"asof": ASOF, "edition": n}).status_code == 404

    _publish(db, thesis, sid, number=1, label="fresh start", first=date(2026, 7, 10), cut=CUT)
    body = client.get("/scoreboard/editions").json()
    assert body["default"] == 1
    assert [(e["number"], e["label"]) for e in body["editions"]] == [
        (0, "the original record"),
        (1, "fresh start"),
    ]
    assert client.get("/scoreboard", params={"asof": ASOF, "edition": 2}).status_code == 404
