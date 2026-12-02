"""Unit tests for ``workbench.triage_store`` (round-trip, concurrent atomic writes, and fail-loud cleanup)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from uuid import uuid4

import pytest

from workbench import triage_store


def test_write_read_delete_round_trip(tmp_path: Path):
    tid = uuid4()
    assert triage_store.read_session(tid, base_dir=tmp_path) is None
    assert triage_store.delete_session(tid, base_dir=tmp_path) is False

    state = {"shortlist": ["TST1", "DEVCO"], "dropped": ["EXMP"]}
    written = triage_store.write_session(tid, 2, state, base_dir=tmp_path)
    assert written["thesis_id"] == str(tid)
    assert written["schema_version"] == 2
    assert written["state"] == state
    assert written["updated_at"]

    loaded = triage_store.read_session(tid, base_dir=tmp_path)
    assert loaded == written

    assert triage_store.delete_session(tid, base_dir=tmp_path) is True
    assert triage_store.read_session(tid, base_dir=tmp_path) is None
    assert triage_store.delete_session(tid, base_dir=tmp_path) is False


def test_concurrent_write_session_produces_valid_json_without_tmp_collisions(tmp_path: Path):
    tid = uuid4()
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def _worker(idx: int) -> None:
        try:
            barrier.wait()
            for step in range(15):
                triage_store.write_session(
                    tid,
                    1,
                    {"worker": idx, "step": step, "tickers": ["TST1", "ACME"]},
                    base_dir=tmp_path,
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # No FileNotFoundError / JSON corruption from colliding fixed temp filenames.
    file_not_found = [e for e in errors if isinstance(e, FileNotFoundError)]
    assert file_not_found == []
    assert errors == []

    loaded = triage_store.read_session(tid, base_dir=tmp_path)
    assert loaded is not None
    assert loaded["thesis_id"] == str(tid)
    assert loaded["state"]["tickers"] == ["TST1", "ACME"]

    # No orphaned temp files remain in the thesis directory.
    session_dir = tmp_path / str(tid)
    leftover_tmps = [p for p in session_dir.iterdir() if p.name.endswith(".tmp")]
    assert leftover_tmps == []
    # File on disk parses cleanly as JSON.
    raw = json.loads((session_dir / "latest.json").read_text(encoding="utf-8"))
    assert raw["thesis_id"] == str(tid)


def test_write_session_cleans_up_temp_file_and_propagates_on_replace_failure(
    tmp_path: Path, monkeypatch
):
    tid = uuid4()

    def _boom_replace(self: Path, target: Path) -> Path:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(Path, "replace", _boom_replace)

    with pytest.raises(OSError, match="simulated replace failure"):
        triage_store.write_session(tid, 1, {"ticker": "DEVCO"}, base_dir=tmp_path)

    session_dir = tmp_path / str(tid)
    assert list(session_dir.iterdir()) == []
