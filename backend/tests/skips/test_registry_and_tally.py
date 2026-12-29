"""The skip registry and the tally (``skips/``): the one list of kinds, and the collector a handler reports to.

Pure: no database. The last tests pin the issue log's derived kinds to the registry and its one writer at the
edge, and that the package sits outside every editions fingerprint path.
"""

from __future__ import annotations

import ast
import uuid
from datetime import date
from pathlib import Path

import pytest

from db import ops_issue
from editions.fingerprint import ENGINE_SOURCES, engine_files
from skips import kinds
from skips.kinds import (
    BLUEPRINT_LINK_NOT_SAVED,
    CASH_PART_UNREAD,
    CORRECT,
    DISCOVERY_NO_ENTRY,
    DISCOVERY_RUNS,
    FILING_DATE_UNREADABLE,
    FILING_LIST_UNREAD,
    FLAG_INPUTS,
    FORM4_OTHER_ISSUER,
    FORM4_ROWS_UNDATED,
    FORM4_UNPARSEABLE,
    FORM4A_SUPERSEDE_UNDATED,
    FUND_SHARES_BACKUP,
    GARDENER_UNFINISHED,
    INDEX_DATE_UNREADABLE,
    KINDS,
    LAGGARD_OTHER_SESSION,
    LOSS,
    MEMBER_LOAD_NOT_STARTED,
    NIGHTLY_ISSUES,
    OPS_ISSUE,
    PRICE_CLOSE_REFUSED,
    PRICE_FILL_UNREAD,
    PRICE_PROTECTED_SCALE,
    PRICE_RANGE_REFUSED,
    PRICE_SCALE_UNREAD,
    PRICE_SESSION_HELD,
    PURITY_EXHIBIT_UNREAD,
    REVENUE_Q4_REJECTED,
    RUN_FILE_UNREAD,
    RUN_REPORT,
    SCHEDULE13_IDENTITY,
    SCHEDULE13_OUTBOUND,
    SCHEDULE13_STAKE_UNREAD,
    SHARE_COUNT_PART_UNREAD,
    SHARE_ROW_UNREAD,
    SPAC_ITEMS_UNREAD,
    SPLIT_PART_UNREAD,
    SURFACES,
    TONES,
    kind_of,
    kinds_showing,
)
from skips.tally import Skip, SkipTally, UnreadInput, clip_reason, is_known, row_name, skip_key

_BACKEND = Path(__file__).resolve().parents[2]
FLAG_KINDS = kinds_showing(FLAG_INPUTS)


def test_the_flag_input_kinds_show_on_their_own_surface_only():
    """Five kinds, each on the company's flags and Admin's list: never the nightly's filing list or Nightly
    issues, so one unread input is counted once."""
    assert {k.key for k in FLAG_KINDS} == {
        "flag_fundamentals_unread",
        "flag_predecessor_unread",
        "flag_feed_stop_unread",
        "flag_split_fix_unread",
        "flag_run_record_unread",
    }
    assert all(k.shows == {FLAG_INPUTS} for k in FLAG_KINDS)


def test_an_unread_input_is_one_row_however_many_flags_need_it():
    sid = uuid.uuid4()
    t: SkipTally[UnreadInput] = SkipTally()
    for reason in ("first words", "other words"):
        t.add(UnreadInput("flag_fundamentals_unread", "a.json", reason, sid))
    t.add(UnreadInput("flag_fundamentals_unread", "a.json", "first words"))
    assert [(u.security_id, u.reason) for u in t.rows()] == [
        (sid, "first words"),
        (None, "first words"),
    ]


def test_every_kind_has_plain_words_a_tone_and_known_surfaces():
    for key, k in KINDS.items():
        assert k.key == key
        assert k.label and k.detail and not k.label[0].islower()
        assert k.tone in TONES
        assert k.shows and k.shows <= set(SURFACES)


def test_each_kind_is_classed_a_loss_or_a_correct_skip():
    assert {k: v.tone for k, v in KINDS.items()} == {
        FORM4_UNPARSEABLE: LOSS,
        SCHEDULE13_IDENTITY: LOSS,
        FILING_DATE_UNREADABLE: LOSS,
        INDEX_DATE_UNREADABLE: LOSS,
        SPAC_ITEMS_UNREAD: LOSS,
        FILING_LIST_UNREAD: LOSS,
        FUND_SHARES_BACKUP: LOSS,
        PRICE_CLOSE_REFUSED: LOSS,
        PRICE_RANGE_REFUSED: LOSS,
        PRICE_FILL_UNREAD: LOSS,
        PRICE_SCALE_UNREAD: LOSS,
        PRICE_PROTECTED_SCALE: LOSS,
        PRICE_SESSION_HELD: LOSS,
        REVENUE_Q4_REJECTED: LOSS,
        SHARE_ROW_UNREAD: LOSS,
        DISCOVERY_NO_ENTRY: LOSS,
        **{k.key: LOSS for k in FLAG_KINDS},
        RUN_FILE_UNREAD: LOSS,
        GARDENER_UNFINISHED: LOSS,
        MEMBER_LOAD_NOT_STARTED: LOSS,
        FORM4_ROWS_UNDATED: LOSS,
        FORM4A_SUPERSEDE_UNDATED: LOSS,
        SCHEDULE13_STAKE_UNREAD: LOSS,
        SHARE_COUNT_PART_UNREAD: LOSS,
        CASH_PART_UNREAD: LOSS,
        SPLIT_PART_UNREAD: LOSS,
        PURITY_EXHIBIT_UNREAD: LOSS,
        BLUEPRINT_LINK_NOT_SAVED: LOSS,
        FORM4_OTHER_ISSUER: CORRECT,
        SCHEDULE13_OUTBOUND: CORRECT,
        LAGGARD_OTHER_SESSION: CORRECT,
    }


def test_a_correct_skip_is_never_loud():
    """Invariant 7 and WB#3: a filing about another company is quiet everywhere; only a loss reaches Nightly
    issues, and the list orders losses first."""
    for k in KINDS.values():
        assert k.loud_when_new == (k.tone == LOSS)
        if k.tone == CORRECT:
            assert NIGHTLY_ISSUES not in k.shows
    # the nightly's list never carries a discovery kind, and the other way round
    assert not {k.key for k in kinds_showing(RUN_REPORT)} & {
        k.key for k in kinds_showing(DISCOVERY_RUNS)
    }
    tones = [k.tone for k in kinds_showing(RUN_REPORT)]
    assert tones == sorted(tones, key=lambda t: t != LOSS)


def test_an_unknown_kind_is_refused_never_dropped():
    with pytest.raises(ValueError):
        kind_of("not_a_kind")
    with pytest.raises(ValueError):
        SkipTally().add(Skip("not_a_kind", "A-1", uuid.uuid4(), None, "x"))


def test_the_tally_dedups_by_kind_and_accession_and_keeps_the_first():
    sid = uuid.uuid4()
    t = SkipTally()
    rep = t.reporter(security_id=sid, ticker="AAA")
    rep.skip(FORM4_UNPARSEABLE, "A-1", ValueError("bad   xml\nline"), form="4", filed="2026-03-02")
    rep.skip(FORM4_UNPARSEABLE, "A-1", "second report of the same filing")
    rep.skip(FORM4_OTHER_ISSUER, "A-1", "about another issuer", other_cik="0000000001")
    other = SkipTally()
    other.reporter(security_id=uuid.uuid4(), ticker="BBB").skip(FORM4_UNPARSEABLE, "A-2", "x")
    t.extend(other)
    assert [s.key for s in t] == [
        skip_key(FORM4_UNPARSEABLE, "A-1"),
        skip_key(FORM4_OTHER_ISSUER, "A-1"),
        skip_key(FORM4_UNPARSEABLE, "A-2"),
    ]
    first = t.rows()[0]
    assert first.reason == "bad xml line"  # one line, clipped
    assert (first.security_id, first.ticker, first.form, first.filed) == (
        sid,
        "AAA",
        "4",
        date(2026, 3, 2),
    )
    assert len(t) == 3


def test_a_malformed_filed_date_still_records_the_skip():
    t = SkipTally()
    t.reporter(security_id=uuid.uuid4(), ticker=None).skip(
        SCHEDULE13_IDENTITY, "S-1", "x", filed="not a date"
    )
    (row,) = t.rows()
    assert row.filed is None


def test_helpers():
    assert len(clip_reason("x" * 500)) == 200
    assert not is_known(None, FORM4_UNPARSEABLE, "A")
    assert is_known({"form4_unparseable:A"}, FORM4_UNPARSEABLE, "A")
    line = Skip(FORM4_UNPARSEABLE, "A-1", uuid.uuid4(), "AAA", "why", form="4/A").line()
    assert line == "  skip [form4_unparseable]: AAA 4/A A-1: why"


def test_a_row_named_by_ticker_is_one_row_per_company():
    """Two companies can share a ticker. A filing's accession, or words with a CIK, name one row on their own."""
    one, two = uuid.uuid4(), uuid.uuid4()
    words = "close of ZQ01 on 2026-12-16"
    t: SkipTally[Skip] = SkipTally()
    for sid in (one, two, one):
        t.add(Skip(kinds.PRICE_CLOSE_REFUSED, words, sid, "ZQ01", "x"))
    assert [s.security_id for s in t.rows()] == [one, two]
    assert skip_key(FORM4_UNPARSEABLE, row_name("0000000001-26-000001", one)) == (
        "form4_unparseable:0000000001-26-000001"
    )
    assert row_name("SEC filing list of CIK 1", one) == "SEC filing list of CIK 1"
    assert row_name("close of CIK on 2026-12-16", one).endswith(f":{one}")
    # a record from before the name held the company still makes the row known
    for known in ({f"{FORM4_UNPARSEABLE}:{words}"}, {f"{FORM4_UNPARSEABLE}:{words}:{one}"}):
        assert is_known(known, FORM4_UNPARSEABLE, words, one)
    assert not is_known({f"{FORM4_UNPARSEABLE}:{words}:{two}"}, FORM4_UNPARSEABLE, words, one)


def test_the_issue_log_kinds_are_derived_from_the_registry():
    """``db.ops_issue.KINDS`` holds exactly the registry's kinds routed to the issue log, under its own area, and
    no skip kind collides with an issue kind of another meaning."""
    routed = {k.key for k in kinds_showing(OPS_ISSUE)}
    assert set(ops_issue.SKIP_KINDS) == routed
    for key in routed:
        assert ops_issue.KINDS[key].area == kinds.OPS_AREA
        assert ops_issue.KINDS[key].label == KINDS[key].label
    assert kinds.OPS_AREA in ops_issue.AREAS
    others = set(ops_issue.KINDS) - set(ops_issue.SKIP_KINDS)
    assert not others & set(KINDS)


def test_report_skips_writes_one_event_per_routed_kind_never_a_filing(monkeypatch, ops_issue_sink):
    spec = ops_issue.IssueKind(kinds.OPS_AREA, False, KINDS[FORM4_UNPARSEABLE].label)
    monkeypatch.setitem(ops_issue.SKIP_KINDS, FORM4_UNPARSEABLE, spec)
    monkeypatch.setitem(ops_issue.KINDS, FORM4_UNPARSEABLE, spec)
    sid = uuid.uuid4()
    rows = [
        Skip(FORM4_UNPARSEABLE, "A-1", sid, "AAA", "x"),
        Skip(FORM4_UNPARSEABLE, "A-2", sid, "AAA", "x"),
        Skip(FORM4_OTHER_ISSUER, "A-3", sid, "AAA", "x"),  # not routed here: ignored
    ]
    ops_issue.report_skips(rows)
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.area, rep.message, rep.security_id) == (
        FORM4_UNPARSEABLE,
        kinds.OPS_AREA,
        "2 skipped",
        None,
    )


def test_a_kind_not_routed_to_the_issue_log_is_ignored(ops_issue_sink):
    ops_issue.report_skips([Skip(FORM4_UNPARSEABLE, "A-1", uuid.uuid4(), None, "x")])
    assert ops_issue_sink.reports == []


def test_parts_is_one_skip_per_filing_naming_each_part_and_none_for_a_whole_read():
    t: SkipTally[Skip] = SkipTally()
    rep = t.reporter(security_id=None, ticker="AAA")
    rep.parts(CASH_PART_UNREAD, "A-0", [])
    assert len(t) == 0
    rep.parts(CASH_PART_UNREAD, "A-1", ["one thing", "another", "one thing"], form="20-F")
    (row,) = t.rows()
    assert (row.accession, row.form, row.reason) == ("A-1", "20-F", "2 x one thing; another")


def test_report_filings_writes_one_event_per_filing_naming_it(ops_issue_sink):
    sid = uuid.uuid4()
    acc = "0000000000-26-000001"
    ops_issue.report_filings(
        [
            Skip(
                CASH_PART_UNREAD, acc, sid, "AAA", "a cash flow figure at 2026-06-30", form="10-Q"
            ),
            Skip(CASH_PART_UNREAD, "0000000000-26-000002", sid, "AAA", "x"),
            Skip(FORM4_OTHER_ISSUER, "A-3", sid, "AAA", "x"),  # not routed here: ignored
        ]
    )
    first, second = ops_issue_sink.reports
    assert (first.kind, str(first.security_id), first.message) == (
        CASH_PART_UNREAD,
        str(sid),
        f"10-Q {acc}: a cash flow figure at 2026-06-30",
    )
    assert first.dedupe_key != second.dedupe_key


def test_the_package_is_outside_every_fingerprint_path_and_imports_only_the_stdlib():
    """A new or changed kind never moves the editions fingerprint, and any layer can import the package."""
    hashed = {p.resolve() for p in engine_files()}
    pkg = _BACKEND / "skips"
    files = sorted(pkg.glob("*.py"))
    assert files and not any(f.resolve() in hashed for f in files)
    assert not any(src == "skips" or src.startswith("skips/") for src in ENGINE_SOURCES)
    for f in files:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                top = node.module.split(".")[0]
                assert top in {
                    "__future__",
                    "collections",
                    "dataclasses",
                    "datetime",
                    "typing",
                    "uuid",
                    "skips",
                }
            if isinstance(node, ast.Import):
                assert all(
                    a.name.split(".")[0] in {"collections", "dataclasses", "re"} for a in node.names
                )
