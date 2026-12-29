"""The passenger legs after the artifact (the shell sweep, the SPAC radar, the fund radar, the audit's missing
filings, platform extraction):
a leg that raises or reports per-item errors lands on the finished artifact as ``passenger_failures``, the Admin
run row carries it on its own field, and a leg that raised on the previous finished live pass too sends one plain
line. Stubbed legs, the pass's DB-free seams (``test_daily._prime_pass``), artifacts in a tmp dir.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.routers.admin import _admin_run_out
from pipeline import cron_run_log, daily, nightly_issues
from tests.pipeline.test_daily import _ASOF, _prime_pass, _Silent


@pytest.fixture
def runs(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "cron_runs"
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", d)
    return d


@pytest.fixture
def posted(monkeypatch) -> list[tuple[str, str]]:
    """Capture the ops line (``notify.post_text``) with an env webhook set; nothing leaves the box."""
    import notify

    sent: list[tuple[str, str]] = []

    def _post(url, text, **k):
        sent.append((url, text))
        return True, "ok"

    monkeypatch.setattr(notify, "post_text", _post)
    monkeypatch.setattr(
        daily, "get_settings", _with_webhook(daily.get_settings(), "https://hooks.invalid/ops")
    )
    return sent


def _with_webhook(settings, url):
    real = settings

    class _S:
        def __getattr__(self, name):
            return url if name == "slack_webhook_url" else getattr(real, name)

    s = _S()
    return lambda: s


def _live_pass(monkeypatch, runs: Path, *, real_extraction: bool = False):
    """One live pass whose artifact is really written (the primed seams stub it out). The extraction step returns
    a clean (skipped) block unless ``real_extraction``: then the REAL step runs (a test sets its fault).
    """
    monkeypatch.setattr(daily, "write_cron_run_log", cron_run_log.write_cron_run_log)
    from pipeline import nightly_extraction

    if not real_extraction:
        monkeypatch.setattr(
            nightly_extraction,
            "run_nightly_extraction",
            lambda **k: nightly_extraction.skipped_no_live_block(),
        )
    out = daily.run_daily_pass(asof=_ASOF, allow_live=True, notifier=_Silent())
    assert out.log_path is not None
    return out, json.loads(out.log_path.read_text(encoding="utf-8"))


def test_a_clean_pass_writes_no_passenger_block(monkeypatch, runs, posted):
    _prime_pass(monkeypatch)
    _out, doc = _live_pass(monkeypatch, runs)
    assert "passenger_failures" not in doc
    assert _admin_run_out(doc).passenger_failures == []
    assert posted == []


def test_a_pass_killed_in_the_vendor_share_step_does_not_read_its_late_steps_as_done(
    monkeypatch, runs, posted
):
    """The last late step runs after the extraction block: what a kill there leaves on disk must say the late
    steps did not finish, and a pass that ran to the end must say they did."""
    _prime_pass(monkeypatch)
    at_kill: list[dict] = []

    def _vendor(**k):
        (path,) = runs.glob("*.json")
        at_kill.append(json.loads(path.read_text(encoding="utf-8")))
        return daily.ShareEvidenceRun()

    monkeypatch.setattr(daily, "run_vendor_share_evidence", _vendor)
    out, doc = _live_pass(monkeypatch, runs)
    (killed,) = at_kill
    assert "platform_extraction" in killed
    assert not nightly_issues.late_steps_done(killed)
    _, late = nightly_issues.passenger_issues(
        [killed], now=out.started_at + timedelta(days=1), timeout_s=60
    )
    assert late == _ASOF
    assert nightly_issues.late_steps_done(doc)


def test_a_leg_that_raises_is_on_the_artifact_and_the_admin_row_and_pages_nothing_the_first_time(
    monkeypatch, runs, posted
):
    _, calls, _ = _prime_pass(monkeypatch, sweep_raises=True)
    _out, doc = _live_pass(monkeypatch, runs)
    assert calls["spac_radar"] == 1  # the next leg still ran
    assert doc["passenger_failures"] == {
        "legs": [
            {
                "leg": "shell_sweep",
                "raised": True,
                "error": "RuntimeError: shell sweep boom",
                "errors": 0,
                "samples": [],
            }
        ]
    }
    (row,) = _admin_run_out(doc).passenger_failures
    assert row.leg == "shell_sweep" and row.raised and row.error.endswith("shell sweep boom")
    assert _admin_run_out(doc).problems == []  # never a problems line
    assert posted == []  # a first failure never pages


def test_per_item_errors_are_counted_with_a_few_bounded_one_line_samples(monkeypatch, runs, posted):
    _prime_pass(monkeypatch)
    errs = [f"item {i}\nsecond line " + "x" * 500 for i in range(5)]
    monkeypatch.setattr(
        "radar.funds.run_fund_radar", lambda conn, **k: SimpleNamespace(summary="s", errors=errs)
    )
    _out, doc = _live_pass(monkeypatch, runs)
    (leg,) = doc["passenger_failures"]["legs"]
    assert leg["leg"] == "fund_radar" and leg["raised"] is False and leg["error"] is None
    assert leg["errors"] == 5 and len(leg["samples"]) == daily.PASSENGER_SAMPLES
    assert all("\n" not in s and len(s) <= daily.PASSENGER_TEXT_CHARS for s in leg["samples"])
    assert leg["samples"][0].startswith("item 0 second line")
    assert posted == []  # item errors never page


def test_an_extraction_step_reporting_status_error_is_a_failed_leg(monkeypatch, runs, posted):
    """``run_nightly_extraction`` never raises: its fault IS its ``error_block``. The real step, its work-list
    read made to fail (the explicit fault), reports ``status: error`` through its real ``error_block``, and the leg
    is recorded as failed whole, with the block's own error text."""
    from domain.settings import get_settings
    from pipeline import nightly_extraction

    assert get_settings().platform_extraction_max_names != 0  # the step runs (kill switch off)

    def _work_list(conn, **k):
        raise RuntimeError("work list unreadable")

    monkeypatch.setattr(nightly_extraction, "work_list", _work_list)
    _prime_pass(monkeypatch)
    _out, doc = _live_pass(monkeypatch, runs, real_extraction=True)
    assert doc["platform_extraction"]["status"] == "error"
    assert doc["platform_extraction"]["error"] == "the step failed (RuntimeError)"
    legs = {x["leg"]: x for x in doc["passenger_failures"]["legs"]}
    assert legs["platform_extraction"]["raised"] is True
    assert legs["platform_extraction"]["error"] == "the step failed (RuntimeError)"


# --- the repeat line: _record_passengers over hand-written artifacts -----------------------------------------

STARTED = datetime(2026, 11, 4, 3, 30, tzinfo=timezone.utc)


def _artifact(runs: Path, started: datetime, *, legs=None, mode="live", status="finished") -> Path:
    runs.mkdir(parents=True, exist_ok=True)
    doc = {"status": status, "mode": mode, "asof": "2026-11-03", "started_at": started.isoformat()}
    if legs is not None:
        doc["passenger_failures"] = {"legs": legs}
    path = runs / f"{started.strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _outcome(path: Path, started: datetime = STARTED) -> SimpleNamespace:
    return SimpleNamespace(log_path=path, started_at=started, asof=_ASOF)


def _raised(leg: str) -> dict:
    return {"leg": leg, "raised": True, "error": "E: x", "errors": 0, "samples": []}


def test_the_same_leg_raising_two_passes_running_sends_one_plain_line(runs, posted):
    _artifact(runs, STARTED - timedelta(days=1), legs=[_raised("spac_radar")])
    me = _artifact(runs, STARTED)
    daily._record_passengers(_outcome(me), [_raised("spac_radar"), _raised("fund_radar")])
    assert len(posted) == 1
    url, text = posted[0]
    assert url == "https://hooks.invalid/ops"
    assert "spac_radar" in text and "fund_radar" not in text
    # and this pass's block is on its own artifact
    assert json.loads(me.read_text(encoding="utf-8"))["passenger_failures"]["legs"][0]["leg"] == (
        "spac_radar"
    )


def test_a_line_that_is_not_delivered_is_recorded_by_its_kind(
    runs, posted, monkeypatch, ops_issue_sink
):
    import notify

    monkeypatch.setattr(notify, "post_text", lambda url, text: (False, "Slack answered 404"))
    _artifact(runs, STARTED - timedelta(days=1), legs=[_raised("spac_radar")])
    daily._record_passengers(_outcome(_artifact(runs, STARTED)), [_raised("spac_radar")])
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject, rep.message) == (
        "operator_slack_failed",
        "Repeated step failure line",
        "Slack answered 404",
    )


@pytest.mark.parametrize(
    "previous",
    [
        {"legs": [_raised("fund_radar")]},  # a different leg raised
        {"legs": [{**_raised("spac_radar"), "raised": False, "errors": 2}]},  # item errors only
        {"legs": None},  # no failure at all
        {"legs": [_raised("spac_radar")], "mode": "no-live"},  # not a live pass: skipped...
    ],
)
def test_no_line_unless_the_previous_finished_live_pass_raised_the_same_leg(runs, posted, previous):
    mode = previous.get("mode", "live")
    _artifact(runs, STARTED - timedelta(days=1), legs=previous["legs"], mode=mode)
    me = _artifact(runs, STARTED)
    daily._record_passengers(_outcome(me), [_raised("spac_radar")])
    assert posted == []


def test_a_running_artifact_between_is_read_past_to_the_finished_live_one(runs, posted):
    _artifact(runs, STARTED - timedelta(days=2), legs=[_raised("shell_sweep")])
    _artifact(runs, STARTED - timedelta(days=1), status="running")
    me = _artifact(runs, STARTED)
    daily._record_passengers(_outcome(me), [_raised("shell_sweep")])
    assert len(posted) == 1 and "shell_sweep" in posted[0][1]


def test_no_webhook_logs_the_line_and_never_raises(runs, monkeypatch, caplog):
    import notify

    monkeypatch.setattr(
        notify, "post_text", lambda *a, **k: pytest.fail("no webhook: nothing is posted")
    )
    monkeypatch.setattr(daily, "get_settings", _with_webhook(daily.get_settings(), None))
    _artifact(runs, STARTED - timedelta(days=1), legs=[_raised("fund_radar")])
    me = _artifact(runs, STARTED)
    with caplog.at_level("WARNING"):
        daily._record_passengers(_outcome(me), [_raised("fund_radar")])
    assert "two passes running: fund_radar" in caplog.text


def _nights(runs: Path, n: int, legs=("spac_radar",)) -> list[dict]:
    """``n`` consecutive passes in which ``legs`` raise, each recorded by the real ``_record_passengers`` on its
    own finished artifact (so each night reads the blocks the earlier nights actually wrote)."""
    docs = []
    for i in range(n):
        started = STARTED + timedelta(days=i)
        path = _artifact(runs, started)
        daily._record_passengers(_outcome(path, started), [_raised(x) for x in legs])
        docs.append(json.loads(path.read_text(encoding="utf-8")))
    return docs


@pytest.mark.parametrize("nights", [3, 5])
def test_a_leg_that_keeps_raising_sends_exactly_one_line(runs, posted, nights):
    docs = _nights(runs, nights)
    assert len(posted) == 1 and "spac_radar" in posted[0][1]
    flags = [d["passenger_failures"]["legs"][0].get("repeat_paged", False) for d in docs]
    assert flags == [False, True] + [False] * (nights - 2)  # sent on the second night only


def test_a_leg_that_recovers_and_raises_twice_again_sends_again(runs, posted):
    _nights(runs, 2)  # one line
    clean = _artifact(runs, STARTED + timedelta(days=2))  # a clean night: no block
    daily._record_passengers(_outcome(clean, STARTED + timedelta(days=2)), [])
    for i in (3, 4):
        started = STARTED + timedelta(days=i)
        path = _artifact(runs, started)
        daily._record_passengers(_outcome(path, started), [_raised("spac_radar")])
    assert len(posted) == 2


def test_the_audit_filings_step_is_on_the_artifact_and_a_failed_fetch_is_a_failed_leg(
    monkeypatch, runs, posted
):
    """The audit's missing filings (``pipeline/audit_submissions.py``): its block goes on the finished artifact, and a
    fetch that failed is a passenger failure (Admin's Nightly issues), counted with its text; the extraction step
    still runs after it."""
    from pipeline import audit_submissions

    _prime_pass(monkeypatch)
    block = {
        "status": "ok",
        "max_per_night": audit_submissions.MAX_FETCHES_PER_NIGHT,
        "wanted": 2,
        "fetched": 1,
        "failed": 1,
        "left": 0,
        "unparsed": 0,
        "errors": ["0000000007-26-000001: RuntimeError: SEC is down"],
        "admin_line": "audit filings: 1 fetched, 1 failed, 0 left for tomorrow",
    }
    monkeypatch.setattr(audit_submissions, "run", lambda **k: dict(block))
    _out, doc = _live_pass(monkeypatch, runs)
    assert doc["audit_submissions"]["fetched"] == 1 and doc["audit_submissions"]["failed"] == 1
    assert "platform_extraction" in doc  # the extraction step still ran, last
    (leg,) = doc["passenger_failures"]["legs"]
    assert (leg["leg"], leg["raised"], leg["errors"]) == ("audit_submissions", False, 1)
    assert leg["samples"] == ["0000000007-26-000001: RuntimeError: SEC is down"]
    assert posted == []  # a failed fetch never pages


def test_the_audit_filings_step_reporting_status_error_is_a_failed_leg(monkeypatch, runs, posted):
    from pipeline import audit_submissions

    _prime_pass(monkeypatch)
    monkeypatch.setattr(
        audit_submissions,
        "run",
        lambda **k: {"status": "error", "error": "RuntimeError: database down", "errors": []},
    )
    _out, doc = _live_pass(monkeypatch, runs)
    legs = {x["leg"]: x for x in doc["passenger_failures"]["legs"]}
    assert legs["audit_submissions"]["raised"] is True
    assert legs["audit_submissions"]["error"] == "RuntimeError: database down"


def test_an_early_stop_of_the_audit_filings_step_is_on_the_record_and_never_moves_the_exit(
    monkeypatch, runs, posted
):
    """A stop (the pass's time bound near, or failed fetches in a row) is on the artifact's block and is a
    passenger entry with what was left, so Nightly issues shows it; the pass's exit code is unchanged (0 here: a
    pass over no theses)."""
    from pipeline import audit_submissions
    from tests.pipeline.test_daily import _tonight

    _prime_pass(monkeypatch)
    block = {
        "status": "ok",
        "wanted": 25,
        "fetched": 0,
        "failed": 0,
        "too_large": 0,
        "left": 25,
        "unparsed": 0,
        "stopped": "the pass's time bound is near",
        "errors": [],
        "admin_line": "audit filings: stopped",
    }
    seen: dict = {}

    def _stopped(**k):
        seen.update(k)
        return dict(block)

    monkeypatch.setattr(audit_submissions, "run", _stopped)
    out, doc = _live_pass(monkeypatch, runs)
    assert seen["pass_started_at"] == out.started_at  # the step is handed the pass's start
    assert doc["audit_submissions"]["stopped"] == "the pass's time bound is near"
    (leg,) = doc["passenger_failures"]["legs"]
    assert leg["leg"] == "audit_submissions" and leg["raised"] is False
    assert leg["samples"] == ["stopped early (the pass's time bound is near); 25 left for tomorrow"]
    monkeypatch.setattr(daily, "run_daily_pass", lambda **kw: out)
    _tonight(monkeypatch, _ASOF)
    try:
        daily.main(["--asof", _ASOF.isoformat()])
        code = 0
    except SystemExit as exc:
        code = int(exc.code or 0)
    assert code == 0


def test_the_flag_input_check_is_on_the_artifact_and_a_failed_check_is_a_failed_leg(
    monkeypatch, runs, posted
):
    from pipeline import flag_inputs

    _prime_pass(monkeypatch)
    block = flag_inputs.build_block([], None)
    monkeypatch.setattr(flag_inputs, "run", lambda **k: dict(block))
    _out, doc = _live_pass(monkeypatch, runs)
    assert doc[flag_inputs.BLOCK_KEY] == block and "passenger_failures" not in doc

    failed = {"evaluated": False, "error": "RuntimeError: database down"}
    monkeypatch.setattr(flag_inputs, "run", lambda **k: dict(failed))
    _out, doc = _live_pass(monkeypatch, runs)
    (leg,) = doc["passenger_failures"]["legs"]
    assert (leg["leg"], leg["raised"], leg["error"]) == ("flag_inputs", True, failed["error"])


def test_run_daily_nows_own_result_carries_the_failed_side_steps(monkeypatch, runs, posted):
    from pipeline import bounded_pass

    _prime_pass(monkeypatch, sweep_raises=True)
    out, doc = _live_pass(monkeypatch, runs)
    monkeypatch.setattr(daily, "run_daily_pass", lambda **k: out)
    got = bounded_pass.pass_payload()
    assert got["passenger_failures"] == doc["passenger_failures"]
    assert [r.leg for r in _admin_run_out(got).passenger_failures] == ["shell_sweep"]
    out.passenger_failures = None
    assert "passenger_failures" not in bounded_pass.pass_payload()


@pytest.mark.parametrize(
    "asof, days",
    [
        ("2026-12-16", 3),  # Wednesday: Monday to Wednesday
        ("2026-12-14", 5),  # Monday: back to Thursday
        ("2026-12-28", 6),  # the Monday after a Friday holiday: back to Wednesday
    ],
)
def test_the_radars_read_back_three_sessions(asof, days):
    assert daily.radar_days(date.fromisoformat(asof)) == days


def test_the_pass_hands_both_radars_the_session_window(monkeypatch, runs, posted):
    _prime_pass(monkeypatch)
    seen: list[int] = []

    def radar(conn, **k):
        seen.append(k["days"])
        return SimpleNamespace(summary="s", errors=[], skips=())

    monkeypatch.setattr("radar.spac.run_spac_radar", radar)
    monkeypatch.setattr("radar.funds.run_fund_radar", radar)
    _live_pass(monkeypatch, runs)
    assert seen == [daily.radar_days(_ASOF)] * 2
