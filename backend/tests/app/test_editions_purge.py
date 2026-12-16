"""The editions PURGE (0243, ``editions.purge``): the store's one delete, pinned limit by limit.

It deletes only one named workspace's retired editions (with their child rows), after ``--apply`` and a
confirmation naming the workspace again, and leaves an ``edition_purge`` row. Every test counts the
tables: current editions, another workspace and ``calls`` keep every row; a refusal writes nothing.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

from calls.assembler import assemble_call
from domain.config import DEFAULT_CONFIG
from domain.scopes import DATA_TENANT_ID
from editions import purge as purge_cli
from editions import reset as reset_cli
from editions.run import main as editions_main
from repositories import calls_repo, editions_repo
from tests.app.test_editions_reset import CUT, _publish, _security, _workspace, thesis_in
from tests.calls.factories import insider_event

BACKEND = Path(__file__).resolve().parents[2]
CHILD = ("edition_event", "edition_entry", "edition_call", "edition_outcome", "edition_cause")


def _counts(db) -> dict[str, int]:
    c = purge_cli._counts(db)
    db.commit()
    return c


def _tenant_rows(db, tenant_id) -> dict[str, int]:
    out = {}
    with db.cursor() as cur:
        for t in ("edition", *CHILD, "edition_reset", "calls"):
            cur.execute(f"SELECT count(*) AS n FROM {t} WHERE tenant_id = %s", (tenant_id,))
            out[t] = cur.fetchone()["n"]
    db.commit()
    return out


def _call(db, thesis, sid) -> None:
    ev = insider_event(security_id=sid, liveness=120).model_copy(update={"asof": date(2026, 7, 8)})
    calls_repo.append(
        db, assemble_call(thesis, [ev], date(2026, 7, 8), DEFAULT_CONFIG), thesis.tenant_id
    )
    db.commit()


@pytest.fixture
def retired(db):
    """Two retired editions (generation 0) and one current one (generation 1), plus a call of record."""
    sid = _security(db, "PRGA", "0000000401")
    thesis = thesis_in(db, _workspace(db, "purge-mine"), sid, "PRGA")
    _call(db, thesis, sid)
    _publish(db, thesis, sid, number=1, label="old one", first=date(2026, 7, 8), cut=CUT)
    _publish(
        db, thesis, sid, number=2, label="old two", first=date(2026, 7, 9), cut=CUT + timedelta(1)
    )
    reset_cli.run_reset(db, tenant_id=thesis.tenant_id, apply=True)
    _publish(db, thesis, sid, number=1, label="current", first=date(2026, 7, 10), cut=CUT)
    return thesis, sid


def test_a_dry_run_lists_what_would_go_and_writes_nothing(db, retired):
    thesis, _ = retired
    before = _counts(db)
    s = purge_cli.run_purge(db, tenant_id=thesis.tenant_id)
    assert s["applied"] is False and s["generation"] == 1
    assert [(e["generation"], e["number"], e["label"], e["pages"]) for e in s["purge"]] == [
        (0, 1, "old one", 1),
        (0, 2, "old two", 1),
    ]
    assert s["rows"]["edition"] == 2 and s["rows"]["edition_call"] == 2
    assert s["rows"]["edition_entry"] == 2 and s["rows"]["edition_event"] == 2
    assert _counts(db) == before


def test_no_confirmation_means_no_write(db, retired):
    thesis, _ = retired
    before = _counts(db)
    for confirm in (None, uuid.uuid4()):
        with pytest.raises(purge_cli.PurgeRefused, match="confirm-workspace"):
            purge_cli.run_purge(db, tenant_id=thesis.tenant_id, apply=True, confirm=confirm)
    assert _counts(db) == before
    with pytest.raises(SystemExit) as exc:  # the CLI refuses before it takes a lock or a connection
        editions_main(["purge", "--workspace", str(thesis.tenant_id), "--apply"])
    assert exc.value.code == 2
    assert _counts(db) == before


def test_purge_deletes_only_the_retired_editions_and_records_it(db, retired):
    thesis, _ = retired
    ws = thesis.tenant_id
    before, mine = _counts(db), _tenant_rows(db, ws)
    s = purge_cli.run_purge(db, tenant_id=ws, apply=True, confirm=ws)
    after, mine_after = _counts(db), _tenant_rows(db, ws)
    assert s["applied"] is True
    for t, n in s["rows"].items():
        assert before[t] - after[t] == n == mine[t] - mine_after[t], t
    assert after["edition"] == before["edition"] - 2
    assert after["calls"] == before["calls"] == mine_after["calls"] == 1  # calls untouched
    assert after["edition_reset"] == before["edition_reset"]  # the reset's own record stays
    assert after["data_repair"] == before["data_repair"]
    assert after["edition_purge"] == before["edition_purge"] + 1
    # the current edition survives whole and is still what every read serves
    eds = editions_repo.list_editions(db, tenant_id=ws)
    assert [(e.number, e.label, e.generation) for e in eds] == [(1, "current", 1)]
    assert mine_after["edition"] == 1 and mine_after["edition_call"] == 1
    with db.cursor() as cur:
        cur.execute("SELECT generation, at, detail FROM edition_purge WHERE tenant_id = %s", (ws,))
        rec = cur.fetchone()
    db.commit()
    assert rec["generation"] == 1 and rec["at"] is not None
    assert [e["label"] for e in rec["detail"]["editions"]] == ["old one", "old two"]
    assert rec["detail"]["rows"] == s["rows"]
    # a second purge finds nothing and writes nothing
    again_before = _counts(db)
    s2 = purge_cli.run_purge(db, tenant_id=ws, apply=True, confirm=ws)
    assert s2["applied"] is False and s2["purge"] == [] and _counts(db) == again_before


def test_another_workspace_is_untouched(db, retired):
    thesis, _ = retired
    other = _workspace(db, "purge-other")
    osid = _security(db, "PRGB", "0000000402")
    ot = thesis_in(db, other, osid, "PRGB")
    _call(db, ot, osid)
    _publish(db, ot, osid, number=1, label="theirs, retired", first=date(2026, 7, 8), cut=CUT)
    reset_cli.run_reset(db, tenant_id=other, apply=True)  # their edition is retired too
    theirs = _tenant_rows(db, other)
    purge_cli.run_purge(db, tenant_id=thesis.tenant_id, apply=True, confirm=thesis.tenant_id)
    assert _tenant_rows(db, other) == theirs
    assert theirs["edition"] == 1 and theirs["calls"] == 1


def test_the_data_tenant_is_refused_by_purge_and_reset(db):
    before = _counts(db)
    with pytest.raises(purge_cli.PurgeRefused, match="not a user workspace"):
        purge_cli.run_purge(db, tenant_id=DATA_TENANT_ID, apply=True, confirm=DATA_TENANT_ID)
    with pytest.raises(purge_cli.PurgeRefused, match="no tenant"):
        purge_cli.run_purge(db, tenant_id=uuid.uuid4())
    with pytest.raises(reset_cli.ResetRefused, match="not a user workspace"):
        reset_cli.run_reset(db, tenant_id=DATA_TENANT_ID, apply=True)
    assert _counts(db) == before


def test_the_database_refuses_any_other_delete_of_an_edition(db, retired):
    thesis, _ = retired
    ws = thesis.tenant_id
    before = _counts(db)
    # a current edition: refused even with the purge's own setting in force
    with pytest.raises(Exception, match="current generation"):
        with db.cursor() as cur:
            cur.execute("SELECT set_config('alphadeck.edition_purge', %s, true)", (str(ws),))
            cur.execute("DELETE FROM edition WHERE tenant_id = %s AND generation = 1", (ws,))
    db.rollback()
    # a retired edition, outside the purge: refused
    with pytest.raises(Exception, match="operator's purge"):
        with db.cursor() as cur:
            cur.execute("DELETE FROM edition WHERE tenant_id = %s AND generation = 0", (ws,))
    db.rollback()
    # the purge's setting names one workspace: another workspace's rows stay refused
    with pytest.raises(Exception, match="operator's purge"):
        with db.cursor() as cur:
            cur.execute(
                "SELECT set_config('alphadeck.edition_purge', %s, true)", (str(uuid.uuid4()),)
            )
            cur.execute("DELETE FROM edition WHERE tenant_id = %s AND generation = 0", (ws,))
    db.rollback()
    assert _counts(db) == before


def test_the_purge_record_is_permanent(db, retired):
    thesis, _ = retired
    purge_cli.run_purge(db, tenant_id=thesis.tenant_id, apply=True, confirm=thesis.tenant_id)
    for stmt in ("UPDATE edition_purge SET detail = '{}'", "DELETE FROM edition_purge"):
        with pytest.raises(Exception):
            with db.cursor() as cur:
                cur.execute(stmt)
        db.rollback()
    assert _counts(db)["edition_purge"] == 1


# --- no other module deletes from the editions store or the calls log --------------------------------

_STORE = r"(?:edition\w*|calls)\b"
_DELETE = re.compile(r"\bDELETE\s+FROM\s+(?:ONLY\s+)?\"?" + _STORE, re.IGNORECASE)
_TRUNCATE = re.compile(r"\bTRUNCATE\b[^;\"']*?\b" + _STORE, re.IGNORECASE)
_THE_PURGE = BACKEND / "editions" / "purge.py"


def _shipped_sources() -> list[Path]:
    roots = [BACKEND, BACKEND.parent / "scripts"]
    out = []
    for root in roots:
        for p in root.rglob("*"):
            if p.suffix not in (".py", ".sql", ".sh") or not p.is_file():
                continue
            rel = p.relative_to(BACKEND.parent).as_posix()
            if "/.venv/" in f"/{rel}" or rel.startswith("backend/tests/"):
                continue
            out.append(p)
    return out


def test_only_the_purge_deletes_from_the_editions_store():
    """A textual guard beside the 0243 trigger: the trigger covers ``edition`` rows; this covers the
    child tables, ``edition_reset``/``edition_purge`` and ``calls``, in every shipped module."""
    sources = _shipped_sources()
    assert _THE_PURGE in sources and len(sources) > 100
    offenders = []
    for p in sources:
        text = p.read_text(encoding="utf-8", errors="replace")
        for rx in (_DELETE, _TRUNCATE):
            for m in rx.finditer(text):
                if p != _THE_PURGE:
                    offenders.append(f"{p.relative_to(BACKEND.parent).as_posix()}: {m.group(0)}")
    assert offenders == []
    purge_text = _THE_PURGE.read_text(encoding="utf-8")
    assert [m.group(0) for m in _DELETE.finditer(purge_text)] == ["DELETE FROM edition"]
