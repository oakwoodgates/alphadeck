"""B2 — one pass's shared view of the run history (``cron_run_log.RunLogs``).

Every baseline reader of the nightly pass used to re-glob and re-parse the whole artifact directory. The pass
now builds one lazy, memoized, newest-first view and hands it to each reader. These tests pin the promise that
makes that safe: on a directory holding finished, partial, no-live, running, unreadable and non-object
artifacts, every reader answers the same with the shared view as with its own fresh read, and one pass's
readers parse each file at most once. DB-free: pure file reads under ``tmp_path``.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from ingest.massive_reference import MassiveRef
from pipeline import cron_run_log, massive_evidence, missing_closes
from pipeline.cron_run_log import (
    RunLogs,
    list_run_logs,
    previous_called_off,
    previous_ingest_skips,
    previous_name_errors,
    previous_settle_audit_end,
    previous_split_defects,
    previous_split_reads,
    previous_stale_tapes,
)
from pipeline.insider_amendment_scan import BLOCK as AMEND_BLOCK
from pipeline.insider_amendment_scan import previous_amendment_keys
from pipeline.insider_hold_scan import BLOCK as HOLD_BLOCK
from pipeline.insider_hold_scan import previous_hold_keys
from pipeline.self_audit import COULD_NOT_RUN, SETTLE_CHECK
from pipeline.successor_cik import previous_successor_keys

_T1, _T2 = str(uuid.uuid4()), str(uuid.uuid4())
_S = [str(uuid.uuid4()) for _ in range(6)]
_BASE = datetime(2026, 12, 1, 3, 30, tzinfo=timezone.utc)


def _name(i: int) -> str:
    return (_BASE + timedelta(days=i)).strftime("%Y%m%dT%H%M%SZ") + ".json"


def _thesis(tid: str, sid: str, *, skipped: bool = False, read_on: date | None = None) -> dict:
    """One per-thesis entry carrying every per-thesis inventory the carried readers walk."""
    if skipped:
        return {"id": tid, "skipped": "on-time row stood"}
    stale = {"security_id": sid, "kind": "price", "label": f"X{sid[:4]}"}
    if read_on is not None:
        stale["massive_ref"] = MassiveRef(
            f"X{sid[:3].upper()}", read_on=read_on, listed=False
        ).to_json()
    return {
        "id": tid,
        "tape_stale": [stale],
        "name_errors": [{"security_id": sid, "leg": "form4"}],
        "ingest_skips": [{"kind": "form4", "accession": f"acc-{sid[:6]}"}],
    }


def _pass(i: int, sid: str, *, mode: str = "live", catch_up: bool = False, theses=None) -> dict:
    """A FINISHED pass that evaluated every monitor, each inventory keyed on ``sid``."""
    day = (_BASE + timedelta(days=i)).date()
    return {
        "status": "finished",
        "started_at": (_BASE + timedelta(days=i)).isoformat(),
        "finished_at": (_BASE + timedelta(days=i, minutes=20)).isoformat(),
        "asof": day.isoformat(),
        "mode": mode,
        "catch_up": catch_up,
        "theses": theses if theses is not None else [_thesis(_T1, sid, read_on=day)],
        "tape_evaluated": True,
        "name_errors_evaluated": True,
        "ingest_skips_evaluated": True,
        "split_reads": {sid: {"reasons": {"divide_back": i}}},
        "split_evaluated": True,
        "split_defects": [{"security_id": sid, "kind": "island"}],
        "split_detect": {"called_off_evaluated": True, "called_off": [{"key": f"{sid}:co"}]},
        "missing_closes": {
            "evaluated": True,
            "missing": [
                {
                    "security_id": sid,
                    "session": day.isoformat(),
                    "first_seen_at": (_BASE + timedelta(days=i)).isoformat(),
                    "reason": "no_bar",
                }
            ],
        },
        "successor_cik": {
            "evaluated": True,
            "rows": [{"security_id": sid, "key": f"succ:{sid}", "theses": [{"id": _T1}]}],
        },
        AMEND_BLOCK: {"evaluated": True, "pending": [{"key": f"amend:{sid}"}]},
        HOLD_BLOCK: {"evaluated": True, "keys": [f"hold:{sid}"]},
        "audit": [{"check": SETTLE_CHECK, "ok": True, "detail": ""}],
    }


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    """Oldest to newest: two full live passes, a no-live pass, a partial catch-up (one thesis skipped, the
    other covered), a pass whose settle check could not run, an unreadable file, a non-object file and a
    RUNNING start artifact carrying every evaluated flag (which no reader may count)."""
    docs = {
        0: _pass(0, _S[0], theses=[_thesis(_T1, _S[0]), _thesis(_T2, _S[1])]),
        1: _pass(
            1, _S[1], theses=[_thesis(_T1, _S[1], read_on=date(2026, 12, 2)), _thesis(_T2, _S[2])]
        ),
        2: _pass(2, _S[2], mode="no-live"),
        3: _pass(
            3, _S[3], catch_up=True, theses=[_thesis(_T1, _S[3]), _thesis(_T2, "", skipped=True)]
        ),
        4: {
            **_pass(
                4,
                _S[4],
                theses=[_thesis(_T1, _S[4], read_on=date(2026, 12, 5)), _thesis(_T2, _S[4])],
            ),
            "audit": [{"check": SETTLE_CHECK, "ok": False, "detail": f"{COULD_NOT_RUN}: boom"}],
        },
        7: {**_pass(7, _S[5]), "status": "running", "finished_at": None},
    }
    for i, doc in docs.items():
        (tmp_path / _name(i)).write_text(json.dumps(doc), encoding="utf-8")
    (tmp_path / _name(5)).write_text("{ not json", encoding="utf-8")
    (tmp_path / _name(6)).write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    (tmp_path / ".ignored.json.tmp").write_text("{}", encoding="utf-8")  # never a *.json artifact
    return tmp_path


_READERS = {
    "split_reads": previous_split_reads,
    "ingest_skips": previous_ingest_skips,
    "stale_tapes": previous_stale_tapes,
    "name_errors": previous_name_errors,
    "split_defects": previous_split_defects,
    "called_off": previous_called_off,
    "settle_audit_end": previous_settle_audit_end,
    "successor_keys": previous_successor_keys,
    "amendment_keys": previous_amendment_keys,
    "hold_keys": previous_hold_keys,
}


def _payload_readers(source) -> dict:
    """The two pass readers that take the history as payloads: the missing-close blocks and the carried
    Massive.com reads (``run_missing_closes`` / ``run_massive_reference``'s inputs)."""
    return {
        "missing_close_blocks": missing_closes.evaluated_blocks(source),
        "massive_refs": massive_evidence.carried_refs(source),
    }


def test_the_view_lists_exactly_what_list_run_logs_lists(run_dir):
    view = RunLogs(base_dir=run_dir)
    assert list(view) == list_run_logs(base_dir=run_dir)
    assert len(view) == len(list_run_logs(base_dir=run_dir)) == 6  # unreadable + non-object skipped
    assert view[0]["status"] == "running" and view[-1]["started_at"] == _BASE.isoformat()
    assert list(view) == list(view)  # re-iterable, same order
    assert list(RunLogs(base_dir=run_dir / "absent")) == []  # a missing dir is an empty history


@pytest.mark.parametrize("name", sorted(_READERS))
def test_each_reader_answers_the_same_with_the_shared_view(run_dir, name):
    reader = _READERS[name]
    fresh = reader(base_dir=run_dir)
    assert reader(runs=RunLogs(base_dir=run_dir)) == fresh
    # and through a view other readers walked first (the pass's order), not only a fresh one
    shared = RunLogs(base_dir=run_dir)
    for other in _READERS.values():
        other(runs=shared)
    assert reader(runs=shared) == fresh


def test_the_answers_are_real_not_vacuous(run_dir):
    """The fixture exercises each reader's filters: the running artifact, the no-live pass and the catch-up
    are skipped or carried exactly as their rules say, so an equality above compares real answers.
    """
    runs = RunLogs(base_dir=run_dir)
    assert previous_split_reads(runs=runs) == {_S[4]: {"divide_back": 4}}  # not the running pass's
    assert previous_split_defects(runs=runs) == {f"island:{_S[4]}"}
    assert previous_called_off(runs=runs) == {f"{_S[4]}:co"}
    # the carried inventory: pass 4 is full-roster, so the look-back ends there
    assert previous_name_errors(runs=runs) == {f"{_S[4]}:form4"}
    assert previous_hold_keys(runs=runs) == {f"hold:{_S[4]}"}
    # pass 4's settle check could not run, so the window starts at pass 3's end
    assert previous_settle_audit_end(runs=runs) == _BASE + timedelta(days=3, minutes=20)


def test_the_payload_readers_answer_the_same_with_the_shared_view(run_dir):
    fresh = _payload_readers(list_run_logs(base_dir=run_dir))
    shared = RunLogs(base_dir=run_dir)
    for reader in _READERS.values():
        reader(runs=shared)
    assert _payload_readers(shared) == fresh
    assert fresh["missing_close_blocks"] and fresh["massive_refs"]  # not vacuous


def test_a_carried_catch_up_reads_the_same(tmp_path):
    """A newest partial catch-up: the skipped thesis is carried from an older pass, so the walk goes past the
    first qualifying artifact; the shared view gives the same carried answers."""
    docs = {
        0: _pass(0, _S[0], theses=[_thesis(_T1, _S[0]), _thesis(_T2, _S[1])]),
        1: _pass(
            1, _S[2], catch_up=True, theses=[_thesis(_T1, _S[2]), _thesis(_T2, "", skipped=True)]
        ),
    }
    for i, doc in docs.items():
        (tmp_path / _name(i)).write_text(json.dumps(doc), encoding="utf-8")
    for reader in (previous_stale_tapes, previous_name_errors, previous_ingest_skips):
        assert reader(runs=RunLogs(base_dir=tmp_path)) == reader(base_dir=tmp_path)
    assert previous_name_errors(runs=RunLogs(base_dir=tmp_path)) == {
        f"{_S[2]}:form4",
        f"{_S[1]}:form4",  # carried from pass 0 for the thesis the catch-up skipped
    }


def test_one_pass_parses_each_file_at_most_once(run_dir, monkeypatch):
    """Every reader of one pass, in the pass's order, over ONE view: no artifact is read twice. The same
    readers each reading fresh (the old wiring) read every file about a dozen times."""
    reads: dict[str, int] = {}
    real = Path.read_text

    def _counting(self, *a, **k):
        if self.parent == run_dir:
            reads[self.name] = reads.get(self.name, 0) + 1
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", _counting)

    runs = RunLogs(base_dir=run_dir)
    for reader in _READERS.values():
        reader(runs=runs)
    _payload_readers(runs)
    assert reads and max(reads.values()) == 1
    assert runs.parsed == len(list(run_dir.glob("*.json"))) == 8

    reads.clear()
    for reader in _READERS.values():
        reader(base_dir=run_dir)
    _payload_readers(list_run_logs(base_dir=run_dir))
    assert min(reads.values()) > 1  # the fresh reads re-parse (what the view removes)


def test_a_reader_that_stops_early_parses_only_what_it_walked(run_dir):
    """Lazy: the first-match readers stop at the newest qualifying artifact, so the view parses the files
    down to it and no further."""
    runs = RunLogs(base_dir=run_dir)
    assert previous_hold_keys(runs=runs) == {f"hold:{_S[4]}"}
    # newest first: the running pass, the non-object file, the unreadable one, then pass 4 (the match)
    assert runs.parsed == 4


def test_the_pass_wires_every_reader_to_one_view(monkeypatch, tmp_path):
    """Through ``run_daily_pass``: every baseline reader and both payload readers get the SAME ``RunLogs``,
    and across the whole pass each artifact file is parsed at most once."""
    from pipeline import daily
    from tests.pipeline.test_daily import _FakeLock, _prime_pass, _Silent

    for i, doc in {0: _pass(0, _S[0]), 1: _pass(1, _S[1])}.items():
        (tmp_path / _name(i)).write_text(json.dumps(doc), encoding="utf-8")
    _prime_pass(monkeypatch)
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", tmp_path)
    monkeypatch.setattr(daily, "acquire_pass_lock", lambda **kw: _FakeLock())
    monkeypatch.setattr(daily, "run_daily", lambda conn, **k: [])

    seen: dict[str, object] = {}

    def _capture(name, result):
        def _leg(**kw):
            source = kw.get("previous") or kw.get("payloads")
            seen[name] = source.keywords["runs"] if hasattr(source, "keywords") else source()
            if "previous" in kw:
                kw["previous"]()
            else:
                list(kw["payloads"]())
            return result

        return _leg

    from pipeline.insider_amendment_scan import AmendmentScan
    from pipeline.insider_hold_scan import HoldScan
    from pipeline.massive_evidence import ReferenceRun
    from pipeline.missing_closes import MissingCloses
    from pipeline.split_basis import SplitScan
    from pipeline.successor_cik import SuccessorScan

    monkeypatch.setattr(daily, "run_split_scan", _capture("split_scan", SplitScan()))
    monkeypatch.setattr(daily, "run_missing_closes", _capture("missing_closes", MissingCloses()))
    monkeypatch.setattr(
        daily, "run_massive_reference", _capture("massive_reference", ReferenceRun(status="off"))
    )
    monkeypatch.setattr(
        daily, "run_successor_scan", _capture("successor", SuccessorScan(evaluated=True))
    )
    monkeypatch.setattr(
        daily, "run_amendment_scan", _capture("amendments", AmendmentScan(evaluated=True))
    )
    monkeypatch.setattr(daily, "run_hold_scan", _capture("holds", HoldScan(evaluated=True)))

    def _called_off(result, **kw):
        seen["called_off"] = kw["previous"].keywords["runs"]
        kw["previous"]()

    monkeypatch.setattr(daily, "check_called_off", _called_off)

    reads: dict[str, int] = {}
    real = Path.read_text

    def _counting(self, *a, **k):
        if self.parent == tmp_path:
            reads[self.name] = reads.get(self.name, 0) + 1
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", _counting)
    daily.run_daily_pass(asof=date(2026, 12, 3), allow_live=True, notifier=_Silent())

    views = list(seen.values())
    assert len(seen) == 7 and all(isinstance(v, RunLogs) for v in views)
    assert all(v is views[0] for v in views)  # ONE view for the pass
    assert (
        reads.get(_name(0)) == 1 and reads.get(_name(1)) == 1
    )  # each earlier artifact parsed once
