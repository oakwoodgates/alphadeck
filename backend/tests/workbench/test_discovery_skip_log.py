"""The companies discovery found with no company-list entry (``workbench/discovery_skip_log.py``): one file per
run, merged into one row per company. Pure: a tmp dir, made-up companies."""

from __future__ import annotations

import json
from datetime import date

from skips.kinds import DISCOVERY_NO_ENTRY
from skips.tally import MissingCompany, SkipTally
from workbench import discovery_skip_log as log


def _co(found_by: str = "filing search", **kw) -> MissingCompany:
    return MissingCompany(DISCOVERY_NO_ENTRY, found_by, **kw)


def test_one_company_found_twice_is_one_row_and_new_means_the_newest_run(tmp_path):
    old = _co(cik="0000003002", name="Stray Widgets Inc", form="10-K", filed=date(2026, 2, 1))
    assert log.write_missing([old], base_dir=tmp_path)
    again = _co("SPAC radar", cik="0000003002", filed=date(2026, 5, 1), accession="a-2")
    fresh = _co("fund radar", ticker="WGLY", name="Widget Lattice Fund")
    assert log.write_missing([again, fresh], base_dir=tmp_path)

    got = log.read_missing(DISCOVERY_NO_ENTRY, base_dir=tmp_path)
    assert (got.runs, got.unreadable) == (2, 0)
    stray, fund = got.companies
    assert stray.found_by == ("SPAC radar", "filing search") and stray.new is False
    # the newest filing, with the name the older sighting knew
    assert (stray.latest.accession, stray.latest.name) == ("a-2", "Stray Widgets Inc")
    assert stray.last_found == got.newest
    assert fund.latest.company == "ticker:WGLY" and fund.new is True


def test_an_empty_run_is_kept_so_nothing_older_reads_as_new(tmp_path):
    log.write_missing([_co(cik="0000003002")], base_dir=tmp_path)
    log.write_missing([], base_dir=tmp_path)
    got = log.read_missing(DISCOVERY_NO_ENTRY, base_dir=tmp_path)
    assert got.runs == 2 and [c.new for c in got.companies] == [False]


def test_a_file_or_row_that_does_not_read_is_counted(tmp_path):
    log.write_missing([_co(cik="0000003002"), _co(cik="0000003003")], base_dir=tmp_path)
    (path,) = tmp_path.glob("*.json")
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["rows"][1] = ["short row"]
    (tmp_path / "20990101T000000000000Z-x.json").write_text(json.dumps(doc), encoding="utf-8")
    (tmp_path / "20990102T000000000000Z-y.json").write_text("{", encoding="utf-8")
    got = log.read_missing(DISCOVERY_NO_ENTRY, base_dir=tmp_path)
    assert (got.runs, got.unreadable) == (2, 2)
    assert len(got.companies) == 2


def test_a_failed_write_is_reported_never_raised(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("x", encoding="utf-8")
    assert log.write_missing([_co(cik="0000003002")], base_dir=blocked) is False
    assert log.read_missing(DISCOVERY_NO_ENTRY, base_dir=tmp_path / "none").runs == 0


def test_the_tally_keeps_one_row_per_search_and_company():
    t: SkipTally[MissingCompany] = SkipTally()
    t.extend([_co(cik="1"), _co(cik="1", name="again"), _co("SPAC radar", cik="1")])
    assert [r.found_by for r in t] == ["filing search", "SPAC radar"]
