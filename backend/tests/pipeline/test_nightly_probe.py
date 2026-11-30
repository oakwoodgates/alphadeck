"""W0/M12: ``nightly_state`` over the real session calendar, the real ``pg_locks`` read and a real cron run log.

The probes run on the test database (the ``db`` fixture); the lock is a real ``acquire_pass_lock`` session. The
run log is a real directory of artifacts in ``tmp_path`` (the shape ``already_ran_live`` reads), never a mock.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

import pytest

from agent_tools.window import (
    REASON_CATCH_UP,
    REASON_NONE,
    REASON_RUNNING,
    REASON_SCHEDULED,
    REASON_UNKNOWN,
    nightly_state,
)
from pipeline import nightly_probe
from pipeline.run_lock import PassAlreadyRunning, acquire_pass_lock

NY = ZoneInfo("America/New_York")
RUN_AT = time(22, 30)


def _at(y: int, m: int, d: int, hh: int = 22, mm: int = 30) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=NY)


def _finished_live_pass(run_dir, asof: date) -> None:
    """A finished live artifact for ``asof`` that started at 22:31 market time that night."""
    started = datetime(asof.year, asof.month, asof.day, 22, 31, tzinfo=NY).astimezone(timezone.utc)
    doc = {
        "asof": asof.isoformat(),
        "mode": "live",
        "status": "finished",
        "started_at": started.isoformat(),
        "theses": [{"name": "Thesis 01", "recorded": False}],
    }
    (run_dir / f"{started.strftime('%Y%m%dT%H%M%SZ')}.json").write_text(
        json.dumps(doc), encoding="utf-8"
    )


def _state(now, run_dir, *, lock: bool | None):
    owed = nightly_probe.catch_up_owed(now, base_dir=run_dir)
    return nightly_state(
        now, market_tz="America/New_York", run_at=RUN_AT, lock_held=lock, catch_up_owed=owed
    )


def test_sunday_with_the_lock_held_reads_true_pass_running(db, tmp_path):
    _finished_live_pass(tmp_path, date(2026, 11, 27))
    held = acquire_pass_lock(holder="test")
    try:
        assert nightly_probe.lock_held() is True
        s = _state(_at(2026, 11, 29), tmp_path, lock=nightly_probe.lock_held())
    finally:
        held.release()
    assert s.note and s.nightly_window is True and s.reason == REASON_RUNNING


def test_thanksgiving_with_no_lock_and_nothing_owed_reads_false(db, tmp_path):
    _finished_live_pass(tmp_path, date(2026, 11, 25))  # Wednesday ran; Thursday is a market holiday
    s = _state(_at(2026, 11, 26), tmp_path, lock=nightly_probe.lock_held())
    assert s.note and s.nightly_window is False and s.reason == REASON_NONE


def test_a_monday_session_night_inside_the_window_reads_true_scheduled(db, tmp_path):
    _finished_live_pass(tmp_path, date(2026, 11, 27))
    s = _state(_at(2026, 11, 30), tmp_path, lock=nightly_probe.lock_held())
    assert s.nightly_window is True and s.reason == REASON_SCHEDULED
    # the scheduled interval is RUN_AT - 15 min .. RUN_AT + 60 min: 22:15 and 23:29 are in, 23:30 is out of the hours
    assert (
        nightly_state(
            _at(2026, 11, 30, 22, 15),
            market_tz="America/New_York",
            run_at=RUN_AT,
            lock_held=False,
            catch_up_owed=False,
        ).reason
        == REASON_SCHEDULED
    )
    assert (
        nightly_state(
            _at(2026, 11, 30, 23, 29),
            market_tz="America/New_York",
            run_at=RUN_AT,
            lock_held=False,
            catch_up_owed=False,
        ).reason
        == REASON_SCHEDULED
    )
    assert (
        nightly_state(
            _at(2026, 11, 30, 23, 30),
            market_tz="America/New_York",
            run_at=RUN_AT,
            lock_held=False,
            catch_up_owed=False,
        ).note
        is False
    )


def test_a_catch_up_owed_reads_true(db, tmp_path):
    # Thanksgiving night, but Wednesday's pass never finished: the cron would run it
    s = _state(_at(2026, 11, 26), tmp_path, lock=nightly_probe.lock_held())
    assert s.nightly_window is True and s.reason == REASON_CATCH_UP


def test_a_running_artifact_does_not_satisfy_the_catch_up(db, tmp_path):
    started = datetime(2026, 11, 25, 22, 31, tzinfo=NY).astimezone(timezone.utc)
    doc = {
        "asof": "2026-11-25",
        "mode": "live",
        "status": "running",
        "started_at": started.isoformat(),
    }
    (tmp_path / "x.json").write_text(json.dumps(doc), encoding="utf-8")
    assert nightly_probe.catch_up_owed(_at(2026, 11, 26), base_dir=tmp_path) is True


@pytest.mark.parametrize("lock,owed", [(None, False), (False, None), (None, None)])
def test_a_probe_failure_reads_true_unknown(lock, owed):
    s = nightly_state(
        _at(2026, 11, 29),
        market_tz="America/New_York",
        run_at=RUN_AT,
        lock_held=lock,
        catch_up_owed=owed,
    )
    assert s.note and s.nightly_window is True and s.reason == REASON_UNKNOWN


def test_outside_the_hours_there_is_no_note():
    s = nightly_state(
        _at(2026, 11, 30, 12, 0),
        market_tz="America/New_York",
        run_at=RUN_AT,
        lock_held=False,
        catch_up_owed=False,
    )
    assert s.note is False


def test_the_probe_never_takes_the_lock(db):
    held = acquire_pass_lock(holder="test")
    try:
        assert nightly_probe.lock_held() is True
        assert nightly_probe.lock_held() is True
        with pytest.raises(PassAlreadyRunning):  # still held by us, and nobody else took it
            acquire_pass_lock(holder="second")
    finally:
        held.release()
    assert nightly_probe.lock_held() is False
    # a free lock stays free after a probe: the next taker gets it at once
    again = acquire_pass_lock(holder="after-probe")
    again.release()
