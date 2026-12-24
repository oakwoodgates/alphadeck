"""The run-loader reader (``workbench/run_loader``) — pure unit, no DB, no HTTP. Lists saved discovery-run
artifacts (Build Studio ``v2`` and the retired Workbench's ``v1``) and reads one back as a plain dict, with the
traversal guard proven directly (no HTTP-routing noise). The counterpart to ``test_draft_run_log`` (the writer).
"""

from __future__ import annotations

import json
from uuid import uuid4

from workbench.draft_run_log import write_build_discovery_run_log
from workbench.run_loader import list_build_runs, read_build_run


def _write_v1(
    base, tid, run_id, *, placements=1, segments=1, written_at="2026-07-06T12:00:00+00:00"
):
    """An artifact in the retired Workbench draft's shape (``draft`` payload, no ``format``)."""
    d = base / str(tid)
    d.mkdir(parents=True, exist_ok=True)
    draft = {
        "thesis_id": str(tid),
        "segments": [{"label": f"L{i}", "descriptor": None} for i in range(segments)],
        "placements": [{"name": f"C{i}"} for i in range(placements)],
    }
    payload = {"written_at": written_at, "job_id": run_id.split("-")[-1], "draft": draft}
    (d / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")
    return draft


def test_v1_runs_list_newest_first_with_summary_fields(tmp_path):
    tid = uuid4()
    _write_v1(tmp_path, tid, "20260706T100000Z-a", placements=2, segments=1)
    _write_v1(tmp_path, tid, "20260706T120000Z-b", placements=5, segments=3)
    runs = list_build_runs(tid, base_dir=tmp_path)
    # filenames are UTC-timestamp-prefixed → newest first
    assert [r["run_id"] for r in runs] == ["20260706T120000Z-b", "20260706T100000Z-a"]
    assert runs[0]["format"] == "v1" and runs[0]["candidate_count"] == 5
    assert runs[0]["job_id"] == "b" and runs[0]["written_at"] == "2026-07-06T12:00:00+00:00"


def test_list_is_empty_for_a_missing_dir(tmp_path):
    assert list_build_runs(uuid4(), base_dir=tmp_path) == []


def test_a_file_that_cannot_be_read_is_listed_as_such_only_on_request(tmp_path):
    tid = uuid4()
    _write_v1(tmp_path, tid, "20260706T100000Z-a")
    damaged = {
        "20260706T110000Z-bad": "{not json",
        "20260706T120000Z-list": "[]",
        "20260706T130000Z-other": '{"format": "something else"}',
    }
    for run_id, text in damaged.items():
        (tmp_path / str(tid) / f"{run_id}.json").write_text(text, encoding="utf-8")
    readable = list_build_runs(tid, base_dir=tmp_path)
    assert [r["run_id"] for r in readable] == ["20260706T100000Z-a"]  # skipped, not fatal
    runs = list_build_runs(tid, base_dir=tmp_path, include_unreadable=True)
    assert [r["run_id"] for r in runs] == [*sorted(damaged, reverse=True), "20260706T100000Z-a"]
    assert {r["format"] for r in runs[:3]} == {"unreadable"} and runs[3] == readable[0]
    assert all(read_build_run(tid, run_id, base_dir=tmp_path) is None for run_id in damaged)


def test_read_returns_a_v1_run_with_its_draft(tmp_path):
    tid = uuid4()
    draft = _write_v1(tmp_path, tid, "20260706T100000Z-a", placements=2)
    got = read_build_run(tid, "20260706T100000Z-a", base_dir=tmp_path)
    assert got is not None and got["format"] == "v1" and got["draft"] == draft


def test_read_of_an_unknown_id_is_none(tmp_path):
    tid = uuid4()
    _write_v1(tmp_path, tid, "20260706T100000Z-a")
    assert read_build_run(tid, "nope", base_dir=tmp_path) is None


def test_read_traversal_is_none(tmp_path):
    # a saved run in the thesis dir, plus a "secret" OUTSIDE it — a traversal run_id must never reach it.
    tid = uuid4()
    _write_v1(tmp_path, tid, "20260706T100000Z-a")
    (tmp_path / "secret.json").write_text(
        json.dumps({"draft": {"thesis_id": "x", "placements": []}}), encoding="utf-8"
    )
    assert read_build_run(tid, "../secret", base_dir=tmp_path) is None
    assert read_build_run(tid, "../../etc/passwd", base_dir=tmp_path) is None


def test_the_loader_lists_and_reads_v1_and_v2_together(tmp_path):
    from domain.enums import TermTier
    from domain.thesis import TermSetEntry, Thesis

    tid = uuid4()
    _write_v1(tmp_path, tid, "20260706T100000Z-v1a", placements=3, segments=2)

    thesis = Thesis(
        id=tid,
        name="Crypto Infra",
        narrative="Crypto infrastructure",
        term_set=[TermSetEntry(term="staking", tier=TermTier.SIGNAL)],
    )
    v2_path = write_build_discovery_run_log(
        thesis,
        job_id="v2job",
        terms=thesis.term_set,
        candidates=[{"security_id": str(uuid4()), "ticker": "COIN", "state": "inbox"}],
        report={"tier1_count": 1},
        scope_segment="Custody",
        base_dir=tmp_path,
    )
    assert v2_path is not None
    v2_id = v2_path.stem

    all_runs = list_build_runs(tid, base_dir=tmp_path)
    assert [r["run_id"] for r in all_runs] == [v2_id, "20260706T100000Z-v1a"]
    assert all_runs[0]["format"] == "v2"
    assert all_runs[0]["candidate_count"] == 1
    assert all_runs[0]["term_count"] == 1
    assert all_runs[0]["scope_segment"] == "Custody"
    assert all_runs[1]["format"] == "v1"
    assert all_runs[1]["candidate_count"] == 3
    assert all_runs[1]["scope_segment"] is None

    v2_data = read_build_run(tid, v2_id, base_dir=tmp_path)
    assert v2_data is not None and v2_data["format"] == "v2"
    v1_data = read_build_run(tid, "20260706T100000Z-v1a", base_dir=tmp_path)
    assert v1_data is not None and v1_data["format"] == "v1"
