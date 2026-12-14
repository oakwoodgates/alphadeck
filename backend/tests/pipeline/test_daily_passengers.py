"""The passenger legs after the artifact (the shell sweep, the SPAC radar, the fund radar, platform extraction):
a leg that raises or reports per-item errors lands on the finished artifact as ``passenger_failures``, the Admin
run row carries it on its own field, and a leg that raised on the previous finished live pass too sends one plain
line. Stubbed legs, the pass's DB-free seams (``test_daily._prime_pass``), artifacts in a tmp dir.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.routers.admin import _admin_run_out
from pipeline import cron_run_log, daily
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


def _live_pass(monkeypatch, runs: Path, *, extraction_raises: bool = False):
    """One live pass whose artifact is really written (the primed seams stub it out)."""
    monkeypatch.setattr(daily, "write_cron_run_log", cron_run_log.write_cron_run_log)
    from pipeline import nightly_extraction

    def _extract(**k):
        if extraction_raises:
            raise RuntimeError("extraction boom")
        return nightly_extraction.skipped_no_live_block()

    monkeypatch.setattr(nightly_extraction, "run_nightly_extraction", _extract)
    out = daily.run_daily_pass(asof=_ASOF, allow_live=True, notifier=_Silent())
    assert out.log_path is not None
    return out, json.loads(out.log_path.read_text(encoding="utf-8"))


def test_a_clean_pass_writes_no_passenger_block(monkeypatch, runs, posted):
    _prime_pass(monkeypatch)
    _out, doc = _live_pass(monkeypatch, runs)
    assert "passenger_failures" not in doc
    assert _admin_run_out(doc).passenger_failures == []
    assert posted == []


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


def test_a_raising_platform_extraction_step_is_recorded(monkeypatch, runs, posted):
    _prime_pass(monkeypatch)
    _out, doc = _live_pass(monkeypatch, runs, extraction_raises=True)
    legs = {x["leg"]: x for x in doc["passenger_failures"]["legs"]}
    assert legs["platform_extraction"]["raised"] is True
    assert "extraction boom" in legs["platform_extraction"]["error"]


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


def _outcome(path: Path) -> SimpleNamespace:
    return SimpleNamespace(log_path=path, started_at=STARTED, asof=_ASOF)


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
