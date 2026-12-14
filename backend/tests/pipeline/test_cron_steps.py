"""The scheduled steps' status files reader (``pipeline/cron_steps.py``): pure file reads, fail-open, lenient.

The shell writer (``note_step`` in ``scripts/daily_cron.sh``) is exercised for real in
``tests/pipeline/test_daily_cron_boot.py``; here the reader alone, on files written by hand.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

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


# --- the state, the clock and the edges ----------------------------------------------------------------------

_NOW = datetime(
    2026, 12, 14, 12, 0, tzinfo=timezone.utc
)  # a fixed instant: the reader reads no clock


def _at(step: str, ago: timedelta, *, state: str = "ran", rc: int = 0) -> cron_steps.StepStatus:
    return cron_steps.StepStatus(step=step, rc=rc, at=_NOW - ago, seconds=0, state=state)


def test_the_state_field_is_read_and_defaults_to_ran(tmp_path):
    _write(tmp_path, "onboarding.json", '{"step": "onboarding", "rc": 0, "state": "off"}')
    _write(tmp_path, "backup.json", '{"step": "backup", "rc": 0}')
    _write(tmp_path, "term_mentions.json", '{"step": "term_mentions", "rc": 0, "state": "weird"}')
    by = {s.step: s.state for s in cron_steps.read_steps(tmp_path)}
    assert by == {"onboarding": "off", "backup": "ran", "term_mentions": "ran"}


def test_a_time_is_always_aware_utc(tmp_path):
    _write(tmp_path, "backup.json", '{"step": "backup", "rc": 0, "at": "2026-12-11T03:30:00"}')
    _write(
        tmp_path,
        "signin_prune.json",
        '{"step": "signin_prune", "rc": 0, "at": "2026-12-10T22:30:00-05:00"}',
    )
    by = {s.step: s.at for s in cron_steps.read_steps(tmp_path)}
    assert by["backup"] == datetime(2026, 12, 11, 3, 30, tzinfo=timezone.utc)
    assert by["signin_prune"] == datetime(2026, 12, 11, 3, 30, tzinfo=timezone.utc)
    assert all(at.tzinfo is timezone.utc for at in by.values())


def test_a_deeply_nested_file_is_skipped_not_raised(tmp_path):
    _write(
        tmp_path, "nested.json", "[" * 2000 + "]" * 2000
    )  # under 4 KB, past the parser's recursion
    _write(tmp_path, "backup.json", '{"step": "backup", "rc": 0}')
    assert [s.step for s in cron_steps.read_steps(tmp_path)] == ["backup"]


@pytest.mark.parametrize(
    "step, ago, is_stale",
    [
        ("backup", timedelta(days=3, hours=23), False),  # a long weekend passes
        # a Thursday-night to Monday-night closure is exactly 4 days, and a late wake adds hours: still fresh
        ("backup", timedelta(days=4, hours=12), False),
        ("backup", timedelta(days=5, minutes=1), True),
        ("signin_prune", timedelta(days=6), True),
        ("master_refresh", timedelta(days=8, hours=23), False),
        ("vendor_share_check", timedelta(days=9, minutes=1), True),
        ("onboarding", timedelta(hours=1, minutes=59), False),  # 3 x 1800 s is under the 2 h floor
        ("onboarding", timedelta(hours=2, minutes=1), True),
        ("failure_page", timedelta(days=400), False),  # its age means nothing
        ("backup_boot", timedelta(days=400), False),
        ("not_a_known_step", timedelta(days=400), False),
    ],
)
def test_stale_uses_the_display_thresholds(step, ago, is_stale):
    assert (cron_steps.stale([_at(step, ago)], _NOW) != []) is is_stale


def test_an_off_step_is_never_stale_and_a_longer_interval_widens_onboarding():
    assert cron_steps.stale([_at("master_refresh", timedelta(days=60), state="off")], _NOW) == []
    late = _at("onboarding", timedelta(hours=5))
    assert cron_steps.stale([late], _NOW) == [late]
    assert cron_steps.stale([late], _NOW, onboard_every_s=7200) == []  # 3 x 2 h = 6 h


def test_a_step_with_no_readable_time_is_stale():
    st = cron_steps.StepStatus(step="backup", rc=0, at=None, seconds=0)
    assert cron_steps.stale([st], _NOW) == [st]


def test_a_failed_boot_backup_is_superseded_by_a_LATER_good_nightly_backup():
    boot = _at("backup_boot", timedelta(days=2), rc=1)
    later = _at("backup", timedelta(days=1))
    assert cron_steps.superseded([boot, later]) == {"backup_boot"}
    assert cron_steps.open_failures([boot, later]) == []
    # an EARLIER good nightly backup does not supersede it
    earlier = _at("backup", timedelta(days=3))
    assert cron_steps.open_failures([boot, earlier]) == [boot]
    # a failed nightly backup supersedes nothing
    bad = _at("backup", timedelta(hours=1), rc=1)
    assert cron_steps.open_failures([boot, bad]) == [boot, bad]
    # and the kill switch's off line is not a good backup
    off = _at("backup", timedelta(hours=1), state="off")
    assert cron_steps.open_failures([boot, off]) == [boot]


def test_a_failed_failure_page_is_never_open_and_is_recent_for_seven_days():
    page = _at("failure_page", timedelta(days=6, hours=23), rc=1)
    assert cron_steps.open_failures([page]) == []
    assert cron_steps.failed_alert([page], _NOW) == page
    assert (
        cron_steps.failed_alert([_at("failure_page", timedelta(days=7, hours=1), rc=1)], _NOW)
        is None
    )
    assert (
        cron_steps.failed_alert([_at("failure_page", timedelta(hours=1))], _NOW) is None
    )  # delivered
    assert cron_steps.failed_alert([], _NOW) is None


def test_the_newest_good_backup_is_the_newer_of_the_two_steps():
    nightly = _at("backup", timedelta(days=2))
    boot = _at("backup_boot", timedelta(hours=3))
    assert cron_steps.newest_good_backup([nightly, boot]) == boot
    assert (
        cron_steps.newest_good_backup([nightly, _at("backup_boot", timedelta(hours=3), rc=1)])
        == nightly
    )
    assert cron_steps.newest_good_backup([_at("backup", timedelta(hours=1), rc=1)]) is None
    assert cron_steps.newest_good_backup([_at("signin_prune", timedelta(hours=1))]) is None


def test_a_backup_is_missing_only_when_both_steps_are_failing_or_stale():
    fresh_boot = _at("backup_boot", timedelta(days=1))
    stale_nightly = _at("backup", timedelta(days=6))
    failed_nightly = _at("backup", timedelta(hours=2), rc=1)
    assert cron_steps.backup_missing([stale_nightly, fresh_boot], _NOW) is False
    assert cron_steps.backup_missing([failed_nightly, fresh_boot], _NOW) is False
    assert cron_steps.backup_missing([failed_nightly], _NOW) is True
    assert cron_steps.backup_missing([stale_nightly], _NOW) is True
    # the boot's backup has no cadence of its own: an old good one does not cover a failing nightly
    assert (
        cron_steps.backup_missing([failed_nightly, _at("backup_boot", timedelta(days=40))], _NOW)
        is True
    )
    # no backup status at all (a stack without the cron) says nothing
    assert cron_steps.backup_missing([], _NOW) is False
    assert cron_steps.backup_missing([_at("signin_prune", timedelta(days=40))], _NOW) is False


def test_every_cadence_class_has_a_threshold_rule():
    assert set(cron_steps.CADENCE.values()) == {
        "nightly",
        "interval",
        "weekly",
        "on_failure",
        "boot",
    }
    assert set(cron_steps.STALE_AFTER) == {"nightly", "weekly", "on_failure", "boot"}
    script = (Path(__file__).resolve().parents[2] / "scripts" / "daily_cron.sh").read_text(
        encoding="utf-8"
    )
    m = re.search(r'^ONBOARD_EVERY_S="\$\{ONBOARD_EVERY_S:-(\d+)\}"$', script, re.M)
    assert m and int(m.group(1)) == cron_steps.ONBOARD_EVERY_S_DEFAULT
