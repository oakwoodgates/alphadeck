"""The scheduled steps' status files reader (``pipeline/cron_steps.py``): pure file reads, fail-open, lenient.

The shell writer (``note_step`` in ``scripts/daily_cron.sh``) is exercised for real in
``tests/pipeline/test_daily_cron_boot.py``; here the reader alone, on files written by hand.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from pipeline import cron_steps


def _write(d: Path, name: str, text: str) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(text, encoding="utf-8")


def test_well_formed_files_are_read_sorted_by_step(tmp_path):
    _write(
        tmp_path,
        "signin_prune.json",
        '{"step": "signin_prune", "rc": 0, "at": "2026-12-11T03:41:07Z", "seconds": 2}\n',
    )
    _write(
        tmp_path,
        "backup.json",
        '{"step": "backup", "rc": 124, "at": "2026-12-11T03:30:00Z", "seconds": 300}\n',
    )
    steps = cron_steps.read_steps(tmp_path)
    assert [(s.step, s.rc, s.seconds) for s in steps] == [
        ("backup", 124, 300),
        ("signin_prune", 0, 2),
    ]
    assert steps[1].at == datetime(2026, 12, 11, 3, 41, 7, tzinfo=timezone.utc)
    assert [s.step for s in cron_steps.failing(steps)] == ["backup"]


def test_a_malformed_or_half_written_file_is_skipped_never_raised(tmp_path):
    _write(
        tmp_path,
        "backup.json",
        '{"step": "backup", "rc": 0, "at": "2026-12-11T03:30:00Z", "seconds": 1}',
    )
    _write(tmp_path, "half.json", '{"step": "half", "rc": ')  # cut off mid-write
    _write(tmp_path, "empty.json", "")
    _write(tmp_path, "list.json", "[1, 2]")
    _write(tmp_path, "norc.json", '{"step": "norc", "at": "x"}')
    _write(tmp_path, "boolrc.json", '{"step": "boolrc", "rc": true}')
    _write(tmp_path, "strrc.json", '{"step": "strrc", "rc": "1"}')
    _write(tmp_path, "renamed.json", '{"step": "other", "rc": 1}')  # its name is not its step
    _write(tmp_path, "Bad-Name.json", '{"step": "Bad-Name", "rc": 1}')
    _write(tmp_path, ".backup.AbC123", '{"step": "backup", "rc": 9}')  # a temp file in flight
    _write(tmp_path, ".hidden.json", '{"step": "hidden", "rc": 9}')
    _write(tmp_path, "big.json", '{"step": "big", "rc": 1, "pad": "' + "x" * 5000 + '"}')
    (tmp_path / "bytes.json").write_bytes(b"\xff\xfe\x00junk")
    assert [(s.step, s.rc) for s in cron_steps.read_steps(tmp_path)] == [("backup", 0)]


def test_lenient_on_the_optional_fields(tmp_path):
    _write(
        tmp_path, "warm_dashboards.json", '{"step": "warm_dashboards", "rc": 1, "at": "not a time"}'
    )
    _write(tmp_path, "onboarding.json", '{"step": "onboarding", "rc": 0, "seconds": -4}')
    by = {s.step: s for s in cron_steps.read_steps(tmp_path)}
    assert by["warm_dashboards"].at is None and by["warm_dashboards"].seconds == 0
    assert by["onboarding"].at is None and by["onboarding"].seconds == 0


def test_a_missing_directory_is_an_empty_list(tmp_path):
    assert cron_steps.read_steps(tmp_path / "nowhere") == []
    assert cron_steps.read_steps(str(tmp_path / "nowhere")) == []
    assert cron_steps.failing([]) == []


def test_a_file_where_the_directory_should_be_is_an_empty_list(tmp_path):
    f = tmp_path / "cron_steps"
    f.write_text("x", encoding="utf-8")
    assert cron_steps.read_steps(f) == []


def test_the_default_sits_beside_the_nightlys_run_artifacts():
    from pipeline import cron_run_log

    src = Path(cron_run_log.__file__).read_text(encoding="utf-8")
    assert '_DEFAULT_CRON_RUNS = Path(__file__).resolve().parents[2] / "data" / "cron_runs"' in src
    runs = Path(cron_run_log.__file__).resolve().parents[2] / "data" / "cron_runs"
    assert cron_steps._DEFAULT_STEPS_DIR == runs.parent / "cron_steps"


def _st(step: str, rc: int) -> cron_steps.StepStatus:
    return cron_steps.StepStatus(step=step, rc=rc, at=None, seconds=0)


def test_a_refusal_code_is_not_a_failure_and_is_listed_as_refused():
    steps = [
        _st("master_refresh", 75),
        _st("term_mentions", 75),
        _st("editions_nightly", 75),
        _st("vendor_share_check", 75),
        _st("vendor_share_check", 1),  # a stop OR a crash: stays a failure
        _st("signin_prune", 75),  # no refusal code for this step
        _st("master_refresh", 124),
        _st("backup", 0),
    ]
    assert [(s.step, s.rc) for s in cron_steps.failing(steps)] == [
        ("vendor_share_check", 1),
        ("signin_prune", 75),
        ("master_refresh", 124),
    ]
    assert [(s.step, s.rc) for s in cron_steps.refused(steps)] == [
        ("master_refresh", 75),
        ("term_mentions", 75),
        ("editions_nightly", 75),
        ("vendor_share_check", 75),
    ]


def test_every_refusal_code_is_one_the_script_logs_as_refused():
    """Each table entry is pinned to the script's own ``case`` arm that logs it as a refusal, not a failure."""
    script = (Path(__file__).resolve().parents[2] / "scripts" / "daily_cron.sh").read_text(
        encoding="utf-8"
    )
    arm = {
        "editions_nightly": '75) echo "daily-cron: editions nightly REFUSED',
        "master_refresh": '75) echo "master-refresh: REFUSED',
        "term_mentions": '75) echo "term-mentions: REFUSED or STOPPED',
        "vendor_share_check": '75) echo "vendor-share-check: refused or stopped',
    }
    assert set(cron_steps.REFUSAL_CODES) == set(arm)
    for step, codes in cron_steps.REFUSAL_CODES.items():
        assert codes == frozenset({75}) and arm[step] in script, step
