"""Admin's standing "Nightly issues" block on ``GET /admin/status`` (``pipeline/nightly_issues.py``): each item up while
it is true and gone when it is not, the whole block null when nothing is, and the status read never failing on an old,
malformed or missing artifact or a bad ``ALPHADECK_CRON_AT``. Hand-built artifacts in the conftest-redirected run home;
DB-backed for the company list (needs the tests' Postgres)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from db.session import DEFAULT_TENANT_ID
from domain.settings import get_settings
from pipeline import nightly_issues


def _art(
    run_dir: Path, n: int, asof: str, *, late_done: bool = True, started=None, **fields
) -> None:
    """One finished live artifact, the ``n``-th (later ``n`` = newer). ``late_done`` = the late steps finished (the
    platform-extraction block every live pass adds after them is present)."""
    run_dir.mkdir(parents=True, exist_ok=True)
    started = started or datetime(2099, 1, 1, 3, 30, tzinfo=timezone.utc) + timedelta(days=n)
    if late_done:
        fields.setdefault("platform_extraction", {"status": "ok"})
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
        fundamentals_skipped=[None, "x"],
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
    run = [{"id": "a"}, {"id": "b"}]
    _art(cron_runs_dir, 1, "2099-01-01", theses=run)  # before the key: says nothing
    _art(cron_runs_dir, 2, "2099-01-02", fundamentals_evaluated=False, theses=run)
    _art(cron_runs_dir, 3, "2099-01-03", fundamentals_evaluated=False, theses=run)
    assert _issues(client)["fundamentals_not_evaluated_since"] == "2099-01-02"
    # a retry that evaluated but skipped both theses does not clear it
    skipped = [{"id": "a", "skipped": True}, {"id": "b", "skipped": True}]
    _art(cron_runs_dir, 4, "2099-01-03", fundamentals_evaluated=True, theses=skipped)
    assert _issues(client)["fundamentals_not_evaluated_since"] == "2099-01-02"
    # nor does one that evaluated but whose ingest of both raised
    raised = [{"id": t, "error": "ingest: boom"} for t in "ab"]
    _art(cron_runs_dir, 5, "2099-01-03", fundamentals_evaluated=True, theses=raised)
    assert _issues(client)["fundamentals_not_evaluated_since"] == "2099-01-02"
    _art(cron_runs_dir, 6, "2099-01-04", fundamentals_evaluated=True, theses=run)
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


def test_a_skipped_refresh_is_listed_with_who_held_it_until_a_later_pass_reaches_it(
    client, db, cron_runs_dir
):
    held = _security(db, "HELD", "0000000104")
    unlisted = uuid.uuid4()
    row = {"ticker": None, "cik": None, "held_by": "another writer holds this company"}
    _art(
        cron_runs_dir,
        1,
        "2099-01-01",
        fundamentals_evaluated=True,
        fundamentals_skipped=[
            {**row, "security_id": str(held)},
            {**row, "security_id": str(unlisted), "ticker": "GONE", "cik": "0000000105"},
        ],
    )
    got = _issues(client)
    assert [(c["ticker"], c["cik"], c["since"], c["error"]) for c in got["refresh_skipped"]] == [
        ("GONE", "0000000105", "2099-01-01", "another writer holds this company"),
        ("HELD", "0000000104", "2099-01-01", "another writer holds this company"),
    ]
    assert got["refresh_failed"] == [] and got["newly_missing"] == []
    # the Issues tab's Cron health line counts them
    opened = client.get("/admin/issues").json()["open"]
    (line,) = [i for i in opened if i["kind"] == "cron_health"]
    assert "Nightly issues: 2 items" in line["label"]
    _art(
        cron_runs_dir,
        2,
        "2099-01-02",
        fundamentals_evaluated=True,
        fundamentals_clean=[str(held), str(unlisted)],
    )
    assert _issues(client) is None


def test_a_bad_cron_time_loads_the_page_and_says_the_sidecar_falls_back(client, monkeypatch):
    for bad in ("25:99", "half past ten", "7:30", "22:30:00"):
        monkeypatch.setattr(get_settings(), "cron_run_at", bad)
        got = _issues(client)
        assert got["cron_at_fallback"] is True and got["cron_at_configured"] == bad
    # a long, multi-line value is cut to one line of at most 40 characters
    monkeypatch.setattr(get_settings(), "cron_run_at", "x" * 5_000 + "\nsecond")
    got = _issues(client)["cron_at_configured"]
    assert len(got) <= 40 and "\n" not in got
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
    got = _issues(client)  # a damaged record is a failed read, never "none"
    assert got["read_error"] is True and got["non_session"] is None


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
        {"security_id": str(never), "ticker": "NONE", "cik": "0000000201", "decided": None}
    ]
    # the newly missing one is an issue, not this fact
    assert [c["ticker"] for c in r["nightly_issues"]["newly_missing"]] == ["GONE"]


def test_a_retry_that_skips_failing_theses_keeps_their_count_until_they_run_clean(
    client, cron_runs_dir
):
    on_time = [
        {"id": "a", "name": "n", "fundamentals_error": "boom"},
        {"id": "b", "name": "n", "fundamentals_error": "boom"},
        {"id": "c", "name": "n", "fundamentals_error": None},
    ]
    _art(cron_runs_dir, 1, "2099-01-01", fundamentals_evaluated=True, theses=on_time)
    retry = [
        {"id": "a", "name": "n", "skipped": True},
        {"id": "b", "name": "n", "skipped": True},
        {"id": "c", "name": "n", "fundamentals_error": None},
    ]
    _art(cron_runs_dir, 2, "2099-01-01", fundamentals_evaluated=True, theses=retry)
    got = _issues(client)
    assert got["thesis_fundamentals_errors"] == 2
    assert got["thesis_fundamentals_errors_asof"] == "2099-01-01"
    assert '"a"' not in json.dumps(got) and "theses" not in got
    # an ingest that raised never reached the step, so it clears nothing
    raised = [{"id": t, "name": "n", "error": "ingest: boom"} for t in "abc"]
    _art(cron_runs_dir, 3, "2099-01-01", fundamentals_evaluated=True, theses=raised)
    assert _issues(client)["thesis_fundamentals_errors"] == 2
    clean = [{"id": t, "name": "n", "fundamentals_error": None} for t in "abc"]
    _art(cron_runs_dir, 4, "2099-01-02", fundamentals_evaluated=True, theses=clean)
    assert _issues(client) is None


def test_late_steps_unfinished_past_the_run_timeout_and_quiet_inside_it(
    client, cron_runs_dir, monkeypatch
):
    leg = {"leg": "fund_radar", "raised": True, "error": "boom", "errors": 0}
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(get_settings(), "cron_run_timeout_s", 3600)
    _art(
        cron_runs_dir,
        1,
        "2099-01-01",
        started=now - timedelta(days=3),
        passenger_failures={"legs": [leg]},
    )
    _art(
        cron_runs_dir,
        2,
        "2099-01-02",
        started=now - timedelta(days=2),
        passenger_failures={"legs": [leg]},
    )
    # the newest pass: its late steps have not finished, ten minutes in (inside the bound): nothing said, and the
    # leg keeps the count of the passes before it
    _art(cron_runs_dir, 3, "2099-01-03", started=now - timedelta(minutes=10), late_done=False)
    got = _issues(client)
    assert got["late_steps_unfinished_asof"] is None
    (p,) = got["passenger_failures"]
    assert p["passes"] == 2 and got["asof"] == "2099-01-03"
    # past the bound: the late steps did not finish
    monkeypatch.setattr(get_settings(), "cron_run_timeout_s", 60)
    got = _issues(client)
    assert got["late_steps_unfinished_asof"] == "2099-01-03"
    assert got["passenger_failures"][0]["passes"] == 2


def test_one_part_that_cannot_be_read_marks_read_error_and_the_rest_still_shows(
    client, cron_runs_dir, monkeypatch
):
    leg = {"leg": "fund_radar", "raised": True, "error": "boom", "errors": 0}
    _art(cron_runs_dir, 1, "2099-01-01", passenger_failures={"legs": [leg]})

    def _boom(*a, **k):
        raise RuntimeError("synthetic read failure")

    monkeypatch.setattr(nightly_issues, "thesis_errors", _boom)
    got = _issues(client)
    assert got["read_error"] is True
    assert [p["leg"] for p in got["passenger_failures"]] == ["fund_radar"]
    # with nothing else true, a read error alone still shows the block (never "nothing wrong")
    (cron_runs_dir / next(iter(sorted(p.name for p in cron_runs_dir.iterdir())))).unlink()
    got = _issues(client)
    assert got is not None and got["read_error"] is True


def _stored_row(db, sid: uuid.UUID) -> None:
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO fact_fundamentals (tenant_id, security_id, metric_key, period_end, value, basis, "
            "accession, valid_from) VALUES (%s, %s, 'revenue', '2098-09-30', 1000000, 'native', "
            "'0000000000-98-000001', '2098-11-01')",
            (DEFAULT_TENANT_ID, sid),
        )
    db.commit()


def test_a_404_on_every_listing_with_stored_rows_stays_newly_missing_not_the_quiet_fact(
    client, db, cron_runs_dir
):
    kept = _security(
        db, "KEPT", "0000000301"
    )  # had fundamentals: its clean read is older than the walk
    never = _security(db, "NEVR", "0000000302")  # never had any
    _stored_row(db, kept)
    for n in (1, 2):
        _art(
            cron_runs_dir,
            n,
            f"2099-01-0{n}",
            fundamentals_evaluated=True,
            fundamentals_absent=[str(kept), str(never)],
        )
    r = client.get("/admin/status").json()
    (m,) = r["nightly_issues"]["newly_missing"]
    assert m["ticker"] == "KEPT" and m["beyond_walk"] is True
    assert m["since"] == "2099-01-01" and m["last_clean"] is None
    facts = r["fundamentals_no_sec_facts"]
    assert facts["count"] == 1 and facts["companies"][0]["ticker"] == "NEVR"


def _decide(db, sid: uuid.UUID, reason: str) -> dict:
    from repositories import stale_company_repo

    row = stale_company_repo.append(
        db, security_id=sid, action="reason", reason=reason, decided_by="steward@example.test"
    )
    db.commit()
    return row


def _reopen(db, sid: uuid.UUID, decision: dict) -> None:
    from repositories import stale_company_repo

    stale_company_repo.append(
        db,
        security_id=sid,
        action="reopen",
        revokes=decision["id"],
        decided_by="steward@example.test",
    )
    db.commit()


def _missing_now(cron_runs_dir, *sids: uuid.UUID) -> None:
    _art(
        cron_runs_dir,
        1,
        "2099-01-01",
        fundamentals_evaluated=True,
        fundamentals_clean=[str(s) for s in sids],
    )
    _art(
        cron_runs_dir,
        2,
        "2099-01-02",
        fundamentals_evaluated=True,
        fundamentals_absent=[str(s) for s in sids],
    )


def test_a_company_the_steward_decided_gone_is_quiet_with_its_reason_and_reopen_brings_it_back(
    client, db, cron_runs_dir
):
    gone = _security(db, "GONE", "0000000401")
    open_ = _security(db, "OPEN", "0000000402")
    temp = _security(db, "TEMP", "0000000403")
    _missing_now(cron_runs_dir, gone, open_, temp)
    decision = _decide(db, gone, "deregistered")
    _decide(db, temp, "late_filer")  # a temporary reason keeps the flag
    r = client.get("/admin/status").json()
    assert sorted(c["ticker"] for c in r["nightly_issues"]["newly_missing"]) == ["OPEN", "TEMP"]
    (quiet,) = r["fundamentals_no_sec_facts"]["companies"]
    assert quiet["ticker"] == "GONE" and quiet["decided"] == "deregistered"
    assert r["nightly_issues"]["read_error"] is False
    _reopen(db, gone, decision)
    r = client.get("/admin/status").json()
    assert sorted(c["ticker"] for c in r["nightly_issues"]["newly_missing"]) == [
        "GONE",
        "OPEN",
        "TEMP",
    ]
    assert r["fundamentals_no_sec_facts"] is None


def test_a_failed_decisions_read_keeps_the_flag_and_says_read_error(
    client, db, cron_runs_dir, monkeypatch
):
    from pipeline import data_flags as flags_reader

    gone = _security(db, "GONE", "0000000501")
    _missing_now(cron_runs_dir, gone)
    _decide(db, gone, "delisted")

    def _boom(*a, **k):
        raise RuntimeError("synthetic decisions read failure")

    monkeypatch.setattr(flags_reader, "permanent_decisions", _boom)
    r = client.get("/admin/status").json()
    assert [c["ticker"] for c in r["nightly_issues"]["newly_missing"]] == ["GONE"]
    assert r["nightly_issues"]["read_error"] is True


def test_a_failed_split_source_is_a_line_until_a_clean_pass(client, cron_runs_dir):
    block = {"evaluated": True, "polygon": "failed: HTTP 503", "called_off_error": None}
    _art(cron_runs_dir, 1, "2099-01-01", split_detect=block)
    (step,) = _issues(client)["failed_steps"]
    assert (step["step"], step["detail"], step["passes"]) == ("split_list", "HTTP 503", 1)
    _art(cron_runs_dir, 2, "2099-01-02", split_detect={**block, "polygon": "on"})
    assert _issues(client) is None


def test_a_failed_scan_is_a_line_that_says_what_the_night_lost(client, cron_runs_dir):
    _art(
        cron_runs_dir,
        1,
        "2099-01-01",
        insider_holds={"evaluated": False, "error": "OperationalError: refused by db:5432"},
        failed_steps={"split_jumps": "KeyError: 'x'"},
    )
    steps = {s["step"]: s for s in _issues(client)["failed_steps"]}
    assert set(steps) == {"insider_hold_scan", "split_jumps"}
    assert "the Insiders tab still lists them" in steps["insider_hold_scan"]["what"]
    assert steps["split_jumps"]["detail"] == "KeyError"
    assert steps["insider_hold_scan"]["detail"] == "OperationalError"
    assert "db:5432" not in client.get("/admin/status").text
    _art(cron_runs_dir, 2, "2099-01-02", insider_holds={"evaluated": True, "error": None})
    assert _issues(client) is None
