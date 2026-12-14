"""The ``fundamentals_newly_missing`` data flag (``pipeline/fundamentals_failures.newly_missing``): a company whose
newest listing is a 404 after a clean listing inside the walk. Up while that is true, down when it reads clean or
fails, never for a company that was a 404 on every listing. Direct-input: artifacts built by the real ``assess`` and
``build_run_payload`` from hand-built results, no database."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from domain import data_flags as m
from pipeline import cron_run_log
from pipeline import data_flags as df
from pipeline import fundamentals_failures as ff
from tests.pipeline.test_fundamentals_failures import (
    ASOF,
    _absent,
    _clean,
    _fail,
    _run,
    _write,
)


def test_clean_then_absent_raises_the_flag_and_it_stays_while_absent():
    a = uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _clean(a), 0)
    _run(docs, _absent(a), 1)
    got = ff.newly_missing(docs)
    assert got == {a: ff.NewlyMissing(since=ASOF + timedelta(days=1), last_clean=ASOF)}
    # still absent on later nights: still up, and since stays the first 404 night (not only one night's row)
    _run(docs, _absent(a), 2)
    _run(docs, _absent(a), 3)
    assert ff.newly_missing(docs)[a] == ff.NewlyMissing(
        since=ASOF + timedelta(days=1), last_clean=ASOF
    )


def test_it_clears_when_the_company_reads_clean_or_fails():
    a, b = uuid.uuid4(), uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _clean(a) + _clean(b, "BBB"), 0)
    _run(docs, _absent(a) + _absent(b, "BBB"), 1)
    assert set(ff.newly_missing(docs)) == {a, b}
    _run(docs, _clean(a) + _fail(b, "BBB"), 2)
    assert ff.newly_missing(docs) == {}
    assert set(ff.last_failures(docs)) == {b}  # the refresh-failed flag took over


def test_a_company_absent_on_every_listing_or_after_a_failure_gets_no_flag():
    a, b = uuid.uuid4(), uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _absent(a), 0)
    _run(docs, _absent(a) + _fail(b, "BBB"), 1)
    _run(docs, _absent(a) + _absent(b, "BBB"), 2)
    assert ff.newly_missing(docs) == {}


def test_a_pass_that_did_not_list_the_company_says_nothing():
    a, other = uuid.uuid4(), uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _clean(a), 0)
    _run(docs, _absent(a), 1)
    _run(docs, _clean(other, "ZZZ"), 2)  # a catch-up that did not walk the company
    assert set(ff.newly_missing(docs)) == {a}


def test_the_flag_drops_once_the_clean_listing_ages_out_of_the_walk():
    a = uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _clean(a), 0)
    for night in range(1, 21):
        _run(docs, _absent(a), night)
    assert set(ff.newly_missing(docs)) == {a}  # the full history: derivable
    assert (
        ff.newly_missing(docs[:20]) == {}
    )  # the newest 20 only: the clean listing is out, nothing is invented


def test_the_flag_text_says_the_fundamentals_may_be_stale_since_the_clean_as_of():
    f = df.newly_missing_flag(
        ff.NewlyMissing(since=date(2026, 11, 4), last_clean=date(2026, 11, 3))
    )
    assert f is not None and f.kind == "fundamentals_newly_missing" and f.level == "in_doubt"
    assert f.columns == () and f.since == date(2026, 11, 4)
    assert "may be stale since 2026-11-03" in f.reason and "404" in f.reason
    assert f.label == "SEC fundamentals newly missing"
    assert df.newly_missing_flag(None) is None


def test_member_flags_adds_it_only_when_given_and_it_marks_no_row():
    sid = uuid.uuid4()
    missing = ff.NewlyMissing(since=date(2026, 11, 4), last_clean=date(2026, 11, 3))
    base = dict(bars=[], split_rows=[], asof=date(2026, 11, 5), stale_days=10)
    with_it = df.member_flags(sid, "AAA", newly_missing=missing, **base)
    without = df.member_flags(sid, "AAA", **base)
    assert "fundamentals_newly_missing" in [f.kind for f in with_it.flags]
    assert "fundamentals_newly_missing" not in [f.kind for f in without.flags]
    assert with_it.marked == without.marked


def test_the_kind_is_listed_with_its_label():
    assert m.FUNDAMENTALS_NEWLY_MISSING in m.KINDS
    assert m.KIND_LABEL[m.FUNDAMENTALS_NEWLY_MISSING] == "SEC fundamentals newly missing"


def test_artifact_reads_carry_it_from_the_files_on_disk(tmp_path, monkeypatch):
    run_dir = tmp_path / "cron_runs"
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", run_dir)
    a = uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _clean(a), 0)
    _run(docs, _absent(a), 1)
    for d in docs:
        _write(run_dir, d)
    reads = df.artifact_reads()
    assert set(reads.newly_missing) == {a}
    assert reads.refresh_failures == {}
    assert reads.newly_missing[a].last_clean == ASOF


def test_no_facts_lists_only_companies_absent_on_every_listing():
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _absent(a) + _clean(b, "BBB") + _fail(c, "CCC"), 0)
    _run(docs, _absent(a) + _absent(b, "BBB") + _absent(c, "CCC"), 1)
    assert ff.no_facts(docs) == [a]
    # once the clean listing ages out of the walk, the company reads as having none (nothing older is read)
    assert set(ff.no_facts(docs[:1])) == {a, b, c}


def test_clean_then_failed_then_404_is_newly_missing():
    a = uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _clean(a), 0)
    _run(docs, _fail(a), 1)
    _run(docs, _absent(a), 2)
    assert ff.newly_missing(docs) == {
        a: ff.NewlyMissing(since=ASOF + timedelta(days=2), last_clean=ASOF)
    }


def test_past_the_walk_stored_rows_keep_it_newly_missing_and_out_of_no_facts():
    a, b = uuid.uuid4(), uuid.uuid4()
    docs: list[dict] = []
    _run(docs, _absent(a) + _absent(b, "BBB"), 0)
    _run(docs, _absent(a) + _absent(b, "BBB"), 1)
    got = ff.newly_missing(docs, stored={a})
    assert got == {a: ff.NewlyMissing(since=ASOF, last_clean=None, beyond_walk=True)}
    assert ff.no_facts(docs, stored={a}) == [b]
    assert sorted(map(str, ff.no_facts(docs))) == sorted([str(a), str(b)])


def test_the_beyond_walk_flag_text_says_at_least_since_and_stored():
    f = df.newly_missing_flag(
        ff.NewlyMissing(since=date(2026, 11, 4), last_clean=None, beyond_walk=True)
    )
    assert f is not None and "every recent pass, since at least the 2026-11-04 pass" in f.reason
    assert "fundamentals are stored for it" in f.reason and "may be stale" in f.reason
