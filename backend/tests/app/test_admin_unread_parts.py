"""``GET /admin/status`` tells "none" from "could not be read".

- A part whose read fails is null and named in ``unread``; the others still answer.
- A damaged row of a run artifact leaves its list and is counted beside it, so a list is never silently short.

Each artifact is written by its real writer, then damaged on disk. Tickers and names are made up.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.company_list_conflicts import conflicts_out, conflicts_unreadable
from app.routers import admin as admin_mod
from app.schemas_api import AdminPriceRepairsOut
from pipeline.cron_run_log import write_cron_run_log
from pipeline.daily import ThesisRunResult
from tests.app.test_admin_master_conflicts import _successor_shape
from tests.app.test_admin_price_feed_api import _deregistered_night

_AT = datetime(2026, 7, 21, 2, 30, tzinfo=timezone.utc)
_SID = "00000000-0000-4000-8000-0000000000a1"


def _status(client) -> dict:
    r = client.get("/admin/status")
    assert r.status_code == 200, r.text
    return r.json()


def _night(**blocks) -> Path:
    """One finished live pass, with ``blocks`` written over its artifact."""
    path = write_cron_run_log(
        [ThesisRunResult(thesis_id=uuid.uuid4(), name="T", recorded=True, edgar_fetches=88)],
        asof=date(2026, 7, 20),
        allow_live=True,
        started_at=_AT,
        finished_at=_AT + timedelta(minutes=40),
        tape_evaluated=True,
        tape_stale_days=5,
    )
    assert path is not None
    _edit(path, lambda doc: doc.update(blocks))
    return path


def _edit(path: Path, change) -> None:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    change(doc)
    Path(path).write_text(json.dumps(doc), encoding="utf-8")


def _boom(*_a, **_k):
    raise RuntimeError("cannot read")


# --- a part whose read fails ---


def test_a_status_whose_every_part_reads_names_none(client, db, cron_runs_dir):
    body = _status(client)
    assert body["unread"] == []
    assert (body["data_tenant_theses"], body["platform_rows_in_workspaces"]) == (0, 0)


@pytest.mark.parametrize(
    ("owner", "name", "part"),
    [
        (admin_mod, "price_repairs_out", "price_repairs"),
        (admin_mod.fundamentals_set_aside_repo, "count_active", "fundamentals_set_aside"),
        (admin_mod.edition_run_log, "latest_edition_run", "editions_nightly"),
        (admin_mod.oauth_store, "count_clients", "oauth_clients"),
        (admin_mod.editions_repo, "newest_cut_notice", "editions_cut"),
        (admin_mod, "latest_master_run", "master_refresh"),
        (admin_mod.extraction_run_log, "latest_extraction_run", "platform_extraction"),
    ],
)
def test_a_failed_part_is_null_and_named(client, db, cron_runs_dir, monkeypatch, owner, name, part):
    monkeypatch.setattr(owner, name, _boom)
    body = _status(client)
    assert body["unread"] == [part] and body[part] is None


def test_a_count_that_could_not_run_is_null_never_zero(client, db, cron_runs_dir, monkeypatch):
    monkeypatch.setattr(admin_mod, "DATA_TENANT_ID", object())  # no query can take it
    body = _status(client)
    assert {"data_tenant_theses", "platform_rows_in_workspaces"} <= set(body["unread"])
    assert body["data_tenant_theses"] is None and body["platform_rows_in_workspaces"] is None


# --- a damaged row of the newest pass ---


def test_a_damaged_passenger_failure_is_counted_on_the_run(client, db, cron_runs_dir):
    good = {"leg": "spac_radar", "raised": True, "error": "OSError", "errors": 0}
    _night(passenger_failures={"legs": [good, "junk"]})
    run = _status(client)["last_run"]
    assert [p["leg"] for p in run["passenger_failures"]] == ["spac_radar"]
    assert run["passenger_failures_unreadable"] == 1


def test_a_damaged_split_basis_row_is_counted(client, db, cron_runs_dir):
    _night(split_evaluated=True, split_defects=["junk"], split_settled=["junk"])
    out = _status(client)["split_defects"]
    assert (out["defects"], out["settled"], out["unreadable"]) == ([], [], 2)


def _closes(**over) -> dict:
    return {
        "evaluated": True,
        "session": "2026-07-20",
        "judged": 3,
        "missing": [],
        "still_missing": [],
        "arrived": [],
        **over,
    }


def test_damaged_missing_close_rows_are_counted_across_the_three_lists(client, db, cron_runs_dir):
    good = {"security_id": _SID, "ticker": "EXMA", "session": "2026-07-17", "lag_h": 20.0}
    _night(missing_closes=_closes(missing=["junk"], still_missing=[{}], arrived=[good, {}]))
    out = _status(client)["missing_closes"]
    assert [a["ticker"] for a in out["arrived"]] == ["EXMA"] and out["unreadable"] == 3


def test_an_earlier_missing_close_this_pass_could_not_read_is_counted(client, db, cron_runs_dir):
    _night(missing_closes=_closes(carried_unreadable=2))
    assert _status(client)["missing_closes"]["unreadable"] == 2


def test_a_damaged_roster_entry_is_counted_with_the_stopped_feeds(client, db, cron_runs_dir):
    path = _night()
    assert _status(client)["tape"]["unreadable"] == 0
    _edit(path, lambda doc: doc["theses"].append("junk"))
    assert _status(client)["tape"]["unreadable"] == 1


def test_a_cross_check_with_damaged_rows_counts_them_and_a_damaged_block_is_loud():
    block = {
        "evaluated": True,
        "session": "2026-07-20",
        "status": "on",
        "judged": 2,
        "compared": 2,
        "disagree": ["junk"],
        "carried": [{"kind": "disagree"}],
        "carried_unreadable": 1,
    }
    out = admin_mod._crosscheck_out({"tape_crosscheck": block})
    assert (out.rows, out.unreadable, out.carried_unreadable) == ([], 2, 1)
    assert out.earlier == 1  # still open, though it cannot be listed

    damaged = admin_mod._crosscheck_out({"tape_crosscheck": "junk"})
    assert damaged.status == "unreadable" and damaged.error and "could not be read" in damaged.line
    assert admin_mod._crosscheck_out({}) is None  # a pass from before the check: nothing to say


# --- Price feed repairs ---


def test_damaged_successor_and_predecessor_rows_are_counted(client, db, cron_runs_dir):
    _night(
        successor_cik={
            "evaluated": True,
            "rows": ["junk", {"security_id": "junk", "theses": []}],
            "links": ["junk"],
        }
    )
    out = _status(client)["price_repairs"]
    assert (out["successor"], out["predecessor"]) == ([], [])
    assert out["successor_unreadable"] == 2 and out["predecessor_unreadable"] == 1


@pytest.mark.parametrize("whole", [False, True])
def test_a_never_priced_row_counts_the_deregistration_evidence_it_lost(client, db, whole):
    _, path = _deregistered_night(db)

    def damage(doc):
        (row,) = doc["theses"][0]["tape_stale"]
        if whole:
            row["deregistered"] = {"form": "15-12G"}  # no date, no accession
        else:
            row["deregistered"]["events"][1] = "junk"

    (before,) = _status(client)["price_repairs"]["unpriceable"]
    assert before["evidence_unreadable"] == 0
    _edit(path, damage)
    (row,) = _status(client)["price_repairs"]["unpriceable"]
    assert row["evidence_unreadable"] == 1
    assert (row["deregistered"] is None) is whole


# --- Company list conflicts ---


def test_a_damaged_conflict_is_counted_and_a_damaged_holder_marks_its_row(db, tmp_path):
    doc, _ = _successor_shape(db, tmp_path)
    assert conflicts_unreadable(doc) == 0
    doc["plan"]["conflicts"][0]["holders"].append("junk")
    doc["plan"]["conflicts"].append("junk")
    (c,), _ = conflicts_out(db, doc, AdminPriceRepairsOut())
    assert c.unreadable == 1 and len(c.holders) == 1 and c.rename_offer is False
    assert conflicts_unreadable(doc) == 1


def test_a_successor_scan_that_did_not_read_is_said_beside_the_conflicts(
    client, db, cron_runs_dir, tmp_path, monkeypatch
):
    _successor_shape(db, tmp_path)
    assert _status(client)["master_refresh"]["successor_scan_unread"] is False
    monkeypatch.setattr(admin_mod, "price_repairs_out", _boom)
    mr = _status(client)["master_refresh"]
    assert mr["successor_scan_unread"] is True
    assert mr["conflicts"] and not any(c["rename_offer"] for c in mr["conflicts"])
