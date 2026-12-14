"""Admin's standing "Nightly issues" block on ``GET /admin/status`` (``pipeline/nightly_issues.py``): each item up while
it is true and gone when it is not, the whole block null when nothing is, and the status read never failing on an old,
malformed or missing artifact or a bad ``ALPHADECK_CRON_AT``. Hand-built artifacts in the conftest-redirected run home;
DB-backed for the company list (skips without Postgres)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from db.session import DEFAULT_TENANT_ID
from domain.settings import get_settings
from pipeline import nightly_issues


def _art(run_dir: Path, n: int, asof: str, **fields) -> None:
    """One finished live artifact, the ``n``-th (later ``n`` = newer)."""
    run_dir.mkdir(parents=True, exist_ok=True)
    started = datetime(2099, 1, 1, 3, 30, tzinfo=timezone.utc) + timedelta(days=n)
    doc = {
        "status": "finished",
        "mode": "live",
        "asof": asof,
        "started_at": started.isoformat(),
        **fields,
    }
    (run_dir / f"{started:%Y%m%dT%H%M%SZ}.json").write_text(json.dumps(doc), encoding="utf-8")


def _issues(client) -> dict | None:
    r = client.get("/admin/status")
    assert r.status_code == 200, r.text
    return r.json()["nightly_issues"]


def _security(db, ticker: str, cik: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, "2020-01-01"),
        )
    db.commit()
    return sid


def test_quiet_on_an_empty_directory_an_old_artifact_and_a_malformed_one(client, cron_runs_dir):
    assert _issues(client) is None  # no directory at all
    cron_runs_dir.mkdir(parents=True)
    assert _issues(client) is None  # an empty directory
    # an artifact from before these fields existed: no fundamentals keys, no passenger block
    _art(cron_runs_dir, 1, "2099-01-01", theses=[{"id": "t", "name": "n"}])
    assert _issues(client) is None
    # malformed: a file that is not JSON, and one whose fields are the wrong shapes
    (cron_runs_dir / "20990110T033000Z.json").write_text("{not json", encoding="utf-8")
    _art(
        cron_runs_dir,
        2,
        "garbage",
        fundamentals_evaluated="yes",
        fundamentals_failures="nope",
        fundamentals_clean=[None, 3],
        fundamentals_absent={"a": 1},
        passenger_failures={"legs": [None, {"leg": None}, "x"]},
        theses="nope",
    )
    r = client.get("/admin/status")
    assert r.status_code == 200, r.text


def test_a_failing_passenger_leg_counts_its_passes_running_and_clears(client, cron_runs_dir):
    leg = {"leg": "fund_radar", "raised": True, "error": "RuntimeError: x", "errors": 0}
    _art(cron_runs_dir, 1, "2099-01-01", passenger_failures={"legs": [leg]})
    _art(cron_runs_dir, 2, "2099-01-02")  # a clean pass ends the run
    _art(cron_runs_dir, 3, "2099-01-03", passenger_failures={"legs": [leg]})
    items = {**leg, "raised": False, "error": None, "errors": 4, "samples": ["first", "second"]}
    _art(
        cron_runs_dir,
        4,
        "2099-01-04",
        passenger_failures={"legs": [leg, {**items, "leg": "shell_sweep"}]},
    )
    got = _issues(client)
    by = {p["leg"]: p for p in got["passenger_failures"]}
    assert by["fund_radar"]["passes"] == 2 and by["fund_radar"]["since"] == "2099-01-03"
    assert by["fund_radar"]["raised"] is True and by["fund_radar"]["sample"] == "RuntimeError: x"
    assert by["shell_sweep"] == {
        "leg": "shell_sweep",
        "raised": False,
        "errors": 4,
        "passes": 1,
        "since": "2099-01-04",
        "sample": "first",
    }
    assert got["asof"] == "2099-01-04"
    _art(cron_runs_dir, 5, "2099-01-05")  # the newest pass is clean: the block goes quiet
    assert _issues(client) is None


def test_thesis_errors_are_a_count_and_an_asof_never_a_card_name(client, cron_runs_dir):
    theses = [
        {"id": "a", "name": "Private Card Alpha", "fundamentals_error": "boom"},
        {"id": "b", "name": "Private Card Beta", "fundamentals_error": None},
    ]
    _art(cron_runs_dir, 1, "2099-01-01", fundamentals_evaluated=True, theses=theses)
    got = _issues(client)
    assert got["thesis_fundamentals_errors"] == 1
    assert got["thesis_fundamentals_errors_asof"] == "2099-01-01"
    assert "Private Card" not in json.dumps(got)


def test_not_evaluated_says_since_which_asof_and_an_old_artifact_says_nothing(
    client, cron_runs_dir
):
    _art(cron_runs_dir, 1, "2099-01-01")  # before the key: says nothing
    _art(cron_runs_dir, 2, "2099-01-02", fundamentals_evaluated=False)
    _art(cron_runs_dir, 3, "2099-01-03", fundamentals_evaluated=False)
    assert _issues(client)["fundamentals_not_evaluated_since"] == "2099-01-02"
    _art(cron_runs_dir, 4, "2099-01-04", fundamentals_evaluated=True)
    assert _issues(client) is None


def test_the_flagged_companies_carry_ticker_cik_since_and_error(client, db, cron_runs_dir):
    bad = _security(db, "FAIL", "0000000101")
    gone = _security(db, "GONE", "0000000102")
    never = _security(db, "NONE", "0000000103")
    _art(
        cron_runs_dir,
        1,
        "2099-01-01",
        fundamentals_evaluated=True,
        fundamentals_clean=[str(gone)],
        fundamentals_absent=[str(never)],
    )
    _art(
        cron_runs_dir,
        2,
        "2099-01-02",
        fundamentals_evaluated=True,
        fundamentals_failures=[
            {"security_id": str(bad), "ticker": "FAIL", "cik": None, "error": "HTTP 503"}
        ],
        fundamentals_absent=[str(gone), str(never)],
    )
    got = _issues(client)
    (f,) = got["refresh_failed"]
    assert (f["ticker"], f["cik"], f["since"], f["error"]) == (
        "FAIL",
        "0000000101",
        "2099-01-02",
        "HTTP 503",
    )
    (m,) = got["newly_missing"]
    assert (m["ticker"], m["cik"], m["since"], m["last_clean"]) == (
        "GONE",
        "0000000102",
        "2099-01-02",
        "2099-01-01",
    )
    # absent on every listing: a fact about the company, never in this block
    assert str(never) not in json.dumps(got)


def test_a_bad_cron_time_loads_the_page_and_says_the_sidecar_falls_back(client, monkeypatch):
    for bad in ("25:99", "half past ten", "7:30", "22:30:00"):
        monkeypatch.setattr(get_settings(), "cron_run_at", bad)
        got = _issues(client)
        assert got["cron_at_fallback"] is True and got["cron_at_configured"] == bad
    monkeypatch.setattr(get_settings(), "cron_run_at", "21:15")
    assert _issues(client) is None


def test_the_fallback_rule_and_time_are_the_sidecars_own():
    src = (Path(__file__).resolve().parents[2] / "scripts" / "daily_cron.sh").read_text(
        encoding="utf-8"
    )
    assert "[01][0-9]:[0-5][0-9] | 2[0-3]:[0-5][0-9])" in src
    assert f"  RUN_AT={nightly_issues.FALLBACK_RUN_AT}\n" in src
    for good in ("00:00", "09:05", "22:30", "23:59"):
        assert not nightly_issues.run_at_falls_back(good)
    for bad in ("24:00", "9:05", " 22:30", "22:60", "", None):
        assert nightly_issues.run_at_falls_back(bad)


def test_the_newest_non_session_no_op_shows_for_a_week(client, cron_runs_dir):
    now = datetime.now(timezone.utc)
    path = nightly_issues.non_session_path()
    assert path.parent == cron_runs_dir.parent  # beside, not inside, the artifacts
    nightly_issues.record_non_session(
        datetime(2099, 1, 3).date(), shape="catch-up", why="a weekend", now=now - timedelta(hours=1)
    )
    got = _issues(client)["non_session"]
    assert got["asof"] == "2099-01-03" and got["shape"] == "catch-up"
    path.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "asof": "2099-01-03",
                        "at": (now - timedelta(days=8)).isoformat(),
                        "shape": "scheduled",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert _issues(client) is None
    path.write_text("not json", encoding="utf-8")
    assert _issues(client) is None


def test_companies_with_no_sec_fundamentals_are_a_quiet_count_outside_the_block(
    client, db, cron_runs_dir
):
    r = client.get("/admin/status").json()
    assert r["fundamentals_no_sec_facts"] is None  # none: null, never a zero line
    never = _security(db, "NONE", "0000000201")
    gone = _security(db, "GONE", "0000000202")
    _art(
        cron_runs_dir,
        1,
        "2099-01-01",
        fundamentals_evaluated=True,
        fundamentals_absent=[str(never)],
        fundamentals_clean=[str(gone)],
    )
    _art(
        cron_runs_dir,
        2,
        "2099-01-02",
        fundamentals_evaluated=True,
        fundamentals_absent=[str(never), str(gone)],
    )
    r = client.get("/admin/status").json()
    facts = r["fundamentals_no_sec_facts"]
    assert facts["count"] == 1
    assert facts["companies"] == [
        {"security_id": str(never), "ticker": "NONE", "cik": "0000000201"}
    ]
    # the newly missing one is an issue, not this fact
    assert [c["ticker"] for c in r["nightly_issues"]["newly_missing"]] == ["GONE"]
