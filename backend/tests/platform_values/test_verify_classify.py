"""The verify kit's classifier (``platform_values.verify.classify`` / ``compare``), from direct input.

Pure: every row below is a hand-built snapshot entry and answer-key entry, one per class, so each class's rule is
pinned without a database. What is pinned:

- each class (``CLASSES``) from the smallest input that makes it, and the precedence where two could apply (a value
  that differs from the steward's AND was dismissed is AUTO-ON-DISMISSED; a removed flag on a value that matches the
  steward's is MATCH, tagged);
- the answer match: by accession from ``source_ref``, else by ``event_date`` (the row says which); a superseded
  answer is labeled; a correct outranks an approve of the same filing;
- the compare refuses a pair taken for different days, or a snapshot that fetched live; warns on equal code; lists
  the LOUD rows with DIFFERS-AUTO and AUTO-ON-DISMISSED first; the Markdown and the CSV carry every row.
"""

from __future__ import annotations

from typing import Any

import pytest

from platform_values import verify as v
from platform_values.verify import Answer, Dismissal, KeyEntry, Worked

ACC1, ACC2 = "0000000007-26-000001", "0000000007-26-000002"
STEWARD = "steward@example.test"


def ref(acc: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/7/{acc.replace('-', '')}/doc.htm"


def shares(
    kind: str,
    value: float | None,
    *,
    acc: str = ACC1,
    day: str = "2026-06-30",
    flags: tuple[str, ...] = (),
    ads: tuple[Any, Any] = (None, None),
) -> dict[str, Any]:
    return {
        "machine_kind": kind,
        "nothing_reason": None,
        "fact": {
            "fact_type": "shares_outstanding",
            "tier": "auto" if kind == "auto" else "flag",
            "value": value,
            "source": "10-q-cover",
            "source_ref": ref(acc),
            "event_date": day,
            "flags": list(flags),
            "ads_ratio": ads[0],
            "ads_ratio_status": ads[1],
        },
        "would_now": {"action": "apply" if kind == "auto" else "candidate", "reason": None},
    }


def nothing(reason: str = "cover-not-located") -> dict[str, Any]:
    return {"machine_kind": "nothing", "nothing_reason": reason, "fact": None, "would_now": None}


def ent(
    row: dict | None = None,
    *,
    status: str = "ok",
    reads: list[dict] | None = None,
    sid: str = "s1",
    ticker: str = "AAA",
) -> dict[str, Any]:
    return {
        "security_id": sid,
        "ticker": ticker,
        "status": status,
        "error": None if status == "ok" else "not cached",
        "reads": reads or [],
        "values": {"shares_outstanding": row} if row is not None else {},
    }


def answer(
    value: float,
    *,
    acc: str | None = ACC1,
    day: str = "2026-06-30",
    action: str = "approve",
    shown: bool = True,
    at: str = "2026-07-01T10:00:00+00:00",
    ads: tuple[Any, Any] = (None, None),
) -> Answer:
    return Answer(
        decision_id=f"d-{value}-{action}",
        action=action,
        decided_by=STEWARD,
        decided_at=at,
        fact_id=f"f-{value}",
        source_ref=ref(acc) if acc else "steward note",
        accession=acc,
        event_date=day,
        values={"shares": value, "ads_ratio": ads[0], "ads_ratio_status": ads[1]},
        shown=shown,
    )


def cls(a, b, key=None) -> dict[str, Any]:
    return v.classify("shares_outstanding", a, b, key)


# --- each class --------------------------------------------------------------------------------------------------


def test_MATCH_is_exact_by_accession_and_names_how_it_matched():
    r = cls(ent(shares("flag", 100)), ent(shares("auto", 100)), KeyEntry([answer(100)]))
    assert r["class"] == v.MATCH and r["match_by"] == "accession" and not r["loud"]
    assert "flag-to-auto" in r["tags"]  # verified by the answer, so not on the hand-check list


def test_MATCH_has_no_tolerance_and_reads_the_ADS_divisor():
    key = KeyEntry([answer(100, ads=(10, "known"))])
    assert cls(ent(shares("auto", 100)), ent(shares("auto", 100.5)), key)["class"] == v.DIFFERS_AUTO
    # the same count priced 1:1 is not the steward's 10:1 value
    assert cls(ent(shares("auto", 100)), ent(shares("auto", 100)), key)["class"] == v.DIFFERS_AUTO
    got = cls(ent(shares("auto", 100)), ent(shares("auto", 100, ads=(10, "known"))), key)
    assert got["class"] == v.MATCH


def test_MATCH_reads_the_share_basis_and_a_recorded_read_day():
    """0229: the steward's answer's ``count_basis_date`` moves the cap as much as the divisor, so a reading on another
    basis DIFFERS; its ``ads_ratio_read_on`` decides a withheld ratio, so a recorded one must match too (an answer
    saved before 0229 records none and is not judged on it)."""
    based = answer(100, ads=(10, "known"))
    based.values.update(count_basis_date="2026-08-20", ads_ratio_read_on="2026-09-30")
    key = KeyEntry([based])

    def read(**cols):
        row = shares("auto", 100, ads=(10, "known"))
        row["fact"].update(cols)
        return ent(row)

    a = ent(shares("auto", 100))
    same = read(count_basis_date="2026-08-20", ads_ratio_read_on="2026-09-30")
    assert cls(a, same, key)["class"] == v.MATCH
    assert cls(a, read(ads_ratio_read_on="2026-09-30"), key)["class"] == v.DIFFERS_AUTO
    other_day = read(count_basis_date="2026-08-20", ads_ratio_read_on="2026-04-30")
    assert cls(a, other_day, key)["class"] == v.DIFFERS_AUTO
    old = KeyEntry([answer(100, ads=(10, "known"))])  # no read day recorded
    assert cls(a, read(ads_ratio_read_on="2026-04-30"), old)["class"] == v.MATCH


def test_a_reading_with_no_accession_matches_by_event_date():
    b = shares("auto", 100)
    b["fact"]["source_ref"] = "https://example.test/not-an-archive-url"
    r = cls(ent(shares("auto", 100)), ent(b), KeyEntry([answer(100, acc=None)]))
    assert r["class"] == v.MATCH and r["match_by"] == "event_date"
    # two accessions that differ never match on the date alone
    r = cls(ent(shares("auto", 100)), ent(shares("auto", 90, acc=ACC2)), KeyEntry([answer(100)]))
    assert r["match_by"] is None


def test_DIFFERS_AUTO_is_loud_and_names_the_answer():
    r = cls(ent(shares("auto", 100)), ent(shares("auto", 90)), KeyEntry([answer(100)]))
    assert r["class"] == v.DIFFERS_AUTO and r["loud"]
    assert r["answer"]["who"] == STEWARD and r["answer"]["label"] == "shown"


def test_DIFFERS_FLAG_is_acceptable():
    r = cls(ent(shares("flag", 100)), ent(shares("flag", 90)), KeyEntry([answer(100)]))
    assert r["class"] == v.DIFFERS_FLAG and not r["loud"]


def test_AUTO_ON_DISMISSED_outranks_everything_else():
    d = Dismissal("d9", STEWARD, "2026-07-02T00:00:00+00:00", "c9", ref(ACC1), ACC1, "2026-06-30")
    key = KeyEntry([answer(100, shown=False)], dismissals=[d])
    r = cls(ent(shares("flag", 90)), ent(shares("auto", 90)), key)
    assert r["class"] == v.AUTO_ON_DISMISSED and r["loud"]
    # a FLAG on the dismissed filing is not loud for the dismissal
    assert cls(ent(shares("flag", 90)), ent(shares("flag", 90)), key)["class"] == v.DIFFERS_FLAG


def test_NEWER_FILING_AUTO_over_a_shown_steward_value():
    key = KeyEntry([answer(100)])
    r = cls(
        ent(shares("flag", 100)),
        ent(shares("auto", 120, acc=ACC2, day="2026-09-30")),
        key,
    )
    assert r["class"] == v.NEWER_FILING_AUTO and r["loud"]
    # an older or same-day other filing is not "newer"
    r = cls(ent(shares("flag", 1)), ent(shares("auto", 120, acc=ACC2, day="2026-06-30")), key)
    assert r["class"] == v.FLAG_TO_AUTO


def test_a_superseded_answer_is_kept_labeled_and_a_correct_outranks_an_approve():
    approve = answer(100, action="approve", shown=False, at="2026-07-01T00:00:00+00:00")
    correct = answer(110, action="correct", shown=True, at="2026-07-02T00:00:00+00:00")
    r = cls(ent(shares("auto", 1)), ent(shares("auto", 110)), KeyEntry([approve, correct]))
    assert r["class"] == v.MATCH and r["answer"]["action"] == "correct"
    old = answer(100, shown=False)
    r = cls(ent(shares("auto", 1)), ent(shares("auto", 90)), KeyEntry([old]))
    assert r["class"] == v.DIFFERS_AUTO and r["answer"]["label"] == "superseded"


def test_LOST_when_B_reads_nothing_or_raises():
    r = cls(ent(shares("flag", 100)), ent(nothing()))
    assert r["class"] == v.LOST and r["loud"]
    r = cls(ent(shares("flag", 100)), ent(status="error:ValueError"))
    assert r["class"] == v.LOST
    # a value-less FLAG (no number) in B is a lost value too
    r = cls(ent(shares("auto", 100)), ent(shares("flag", None, flags=("no-companyfacts",))))
    assert r["class"] == v.LOST


def test_FLAG_REMOVED_from_A_or_a_worked_candidate_unless_B_matches():
    r = cls(ent(shares("flag", 100, flags=("dual-class",))), ent(shares("flag", 100)))
    assert r["class"] == v.FLAG_REMOVED and r["flags_removed"] == ["dual-class"] and r["loud"]
    worked = Worked("c1", "dismiss", ACC1, "2026-06-30", ("class-outside-eps", "pinned"))
    r = cls(ent(shares("flag", 100)), ent(shares("flag", 100)), KeyEntry(worked=[worked]))
    assert r["class"] == v.FLAG_REMOVED and r["flags_removed"] == ["class-outside-eps"]
    # removed, but B now equals the steward's verified value: resolved, tagged
    r = cls(
        ent(shares("flag", 100, flags=("dual-class",))),
        ent(shares("auto", 100)),
        KeyEntry([answer(100)]),
    )
    assert r["class"] == v.MATCH and "flags-removed" in r["tags"]


def test_the_transitions_with_no_answer():
    assert cls(ent(shares("flag", 100)), ent(shares("auto", 100)))["class"] == v.FLAG_TO_AUTO
    assert cls(ent(shares("auto", 100)), ent(shares("auto", 90)))["class"] == v.AUTO_TO_AUTO_NEW
    r = cls(ent(shares("auto", 100)), ent(shares("flag", 100, flags=("dual-class",))))
    assert r["class"] == v.AUTO_TO_FLAG and not r["loud"]
    assert cls(ent(shares("flag", 100)), ent(shares("flag", 90)))["class"] == v.MOVED
    assert cls(ent(nothing("a")), ent(nothing("b")))["class"] == v.MOVED
    assert cls(ent(shares("auto", 100)), ent(shares("auto", 100)))["class"] == v.UNCHANGED


def test_NOTHING_TO_AUTO_a_value_applied_where_none_was_is_loud():
    """Rule zero: A had no value and B applies one with no steward answer proving it. It used to fall through to the
    quiet MOVED; it is LOUD, ranked after FLAG-TO-AUTO, and on its own hand-check list."""
    r = cls(ent(nothing("cover-not-located")), ent(shares("auto", 100)))
    assert r["class"] == v.NOTHING_TO_AUTO and r["loud"]
    assert "cover-not-located" in r["why"] and r["answer"] is None
    # A had no row for the type at all: the same
    r = cls(ent(), ent(shares("auto", 100)))
    assert r["class"] == v.NOTHING_TO_AUTO and "no reading" in r["why"]
    # B only flags it: not applied, so not this class
    assert cls(ent(nothing()), ent(shares("flag", 100)))["class"] == v.MOVED
    # a steward answer settles it either way: equal is MATCH, another number is DIFFERS-AUTO
    assert (
        cls(ent(nothing()), ent(shares("auto", 100)), KeyEntry([answer(100)]))["class"] == v.MATCH
    )
    got = cls(ent(nothing()), ent(shares("auto", 90)), KeyEntry([answer(100)]))
    assert got["class"] == v.DIFFERS_AUTO
    # a value-less FLAG in A turned AUTO stays FLAG-TO-AUTO
    flagged = shares("flag", None, flags=("no-companyfacts",))
    assert cls(ent(flagged), ent(shares("auto", 100)))["class"] == v.FLAG_TO_AUTO
    assert v.LOUD_ORDER.index(v.NOTHING_TO_AUTO) == v.LOUD_ORDER.index(v.FLAG_TO_AUTO) + 1
    assert v.NOTHING_TO_AUTO in v.CLASSES


def test_NOTHING_TO_AUTO_in_the_compare_the_markdown_and_the_csv():
    a = snap(
        "main",
        [ent(nothing(), sid="s1", ticker="NEW"), ent(shares("flag", 1), sid="s2", ticker="FLG")],
    )
    b = snap(
        "branch",
        [
            ent(shares("auto", 5), sid="s1", ticker="NEW"),
            ent(shares("auto", 2), sid="s2", ticker="FLG"),
        ],
        code="y",
    )
    rep = v.compare(a, b, {})
    assert [(r["ticker"], r["class"]) for r in rep["loud"]] == [
        ("FLG", v.FLAG_TO_AUTO),
        ("NEW", v.NOTHING_TO_AUTO),
    ]
    assert rep["counts"][v.NOTHING_TO_AUTO] == 1
    md = v.render_markdown(rep)
    assert "## LOUD (2)" in md
    assert (
        "## NOTHING to AUTO: a value applied where none was; check each against its filing by hand (1)"
        in md
    )
    assert "- NEW shares: A nothing -> B 5" in md
    assert "- NOTHING-TO-AUTO: 1" in md
    rows = [line.split(",") for line in v.render_csv(rep).strip().splitlines()]
    new = next(r for r in rows[1:] if r[3] == "NEW" and r[5] == "shares_outstanding")
    assert new[0] == v.NOTHING_TO_AUTO and new[1] == "yes"


def test_INPUTS_DIFFER_is_a_file_both_read_that_changed():
    ra = [{"key": "forms/x/d.htm", "status": "hit", "size": 10, "mtime": 1.0}]
    rb = [{"key": "forms/x/d.htm", "status": "hit", "size": 11, "mtime": 2.0}]
    r = cls(ent(shares("auto", 100), reads=ra), ent(shares("auto", 100), reads=rb))
    assert r["class"] == v.INPUTS_DIFFER and "inputs-differ" in r["tags"]
    # a key only one side read is a code difference, not drift
    extra = rb + [{"key": "forms/x/ex99.htm", "status": "hit", "size": 5, "mtime": 3.0}]
    assert v.drifted_reads({"reads": rb}, {"reads": extra}) == []
    # drift never hides a loud class
    r = cls(ent(shares("flag", 100), reads=ra), ent(shares("auto", 100), reads=rb))
    assert r["class"] == v.FLAG_TO_AUTO and "inputs-differ" in r["tags"]


def test_UNCOMPARABLE_rows_say_why():
    assert "missing from B" in cls(ent(shares("auto", 1)), None)["why"]
    r = cls(ent(shares("auto", 1)), ent(status="not-cached"))
    assert r["class"] == v.UNCOMPARABLE and "not-cached" in r["why"]
    assert cls(ent(status="no-cik"), ent(status="no-cik"))["class"] == v.UNCOMPARABLE
    # A has no comparable result and B applies NOTHING: still UNCOMPARABLE, A's reason first
    for a in (None, ent(status="error:KeyError"), ent(status="not-cached"), ent(status="no-cik")):
        for b in (ent(shares("flag", 1)), ent(nothing()), ent(), ent(status="error:ValueError")):
            r = cls(a, b)
            assert r["class"] == v.UNCOMPARABLE and not r["loud"], (a, b)
            assert ("missing from A" if a is None else "A: ") in r["why"]


def test_UNBASED_AUTO_a_value_applied_where_A_has_no_comparable_result_is_loud():
    """B applies a value and A has no comparable result (missing from A, not cached, no CIK, an error): it used to be
    the quiet UNCOMPARABLE and exit 0; it is LOUD, ranked after NOTHING-TO-AUTO, with A's reason in the why.
    """
    for a, why in (
        (None, "missing from A"),
        (ent(status="error:KeyError"), "A: error:KeyError"),
        (ent(status="not-cached"), "A: not-cached (not cached)"),
        (ent(status="no-cik"), "A: no-cik"),
    ):
        r = cls(a, ent(shares("auto", 1)))
        assert r["class"] == v.UNBASED_AUTO and r["loud"], why
        assert why in r["why"] and "B applies 1" in r["why"]
    # a steward answer still settles it: equal is MATCH, another number is DIFFERS-AUTO, a dismissed filing louder
    assert cls(None, ent(shares("auto", 100)), KeyEntry([answer(100)]))["class"] == v.MATCH
    assert cls(None, ent(shares("auto", 90)), KeyEntry([answer(100)]))["class"] == v.DIFFERS_AUTO
    assert v.LOUD_ORDER.index(v.UNBASED_AUTO) == v.LOUD_ORDER.index(v.NOTHING_TO_AUTO) + 1
    assert v.UNBASED_AUTO in v.CLASSES
    # in the compare: listed LOUD and on its own hand-check list
    a = snap("main", [ent(status="error:KeyError", sid="s1", ticker="ERR")])
    b = snap("branch", [ent(shares("auto", 5), sid="s1", ticker="ERR")], code="y")
    rep = v.compare(a, b, {})
    assert [(r["ticker"], r["class"]) for r in rep["loud"]] == [("ERR", v.UNBASED_AUTO)]
    md = v.render_markdown(rep)
    assert "## UNBASED AUTO: a value applied where A has no comparable result" in md
    assert "- UNBASED-AUTO: 1" in md


def test_cash_compares_cash_burn_and_a_recorded_currency_exactly():
    def cash(c: float, b: float, cur: str | None = "USD") -> dict[str, Any]:
        row = shares("auto", None)
        row["fact"].update(
            fact_type="cash_burn",
            value=None,
            cash_usd=c,
            quarterly_burn_usd=b,
            statement_currency=cur,
        )
        return {
            "security_id": "s1",
            "ticker": "AAA",
            "status": "ok",
            "reads": [],
            "values": {"cash_burn": row},
        }

    ans = Answer("d", "approve", STEWARD, "2026-07-01", "f", ref(ACC1), ACC1, "2026-06-30",
                 {"cash_usd": 10.0, "quarterly_burn_usd": 2.0, "currency": None}, True)  # fmt: skip
    key = KeyEntry([ans])
    assert v.classify("cash_burn", cash(10, 2), cash(10, 2, "EUR"), key)["class"] == v.MATCH
    assert v.classify("cash_burn", cash(10, 2), cash(10, 3), key)["class"] == v.DIFFERS_AUTO


# --- the compare -------------------------------------------------------------------------------------------------


def snap(label: str, companies: list[dict], *, today: str = "2026-11-30", code: str = "x") -> dict:
    return {
        "kind": v.SNAPSHOT_KIND,
        "format": v.SNAPSHOT_FORMAT,
        "label": label,
        "today": today,
        "database": "alphadeck_test@localhost",
        "code": {"extractor": code, "machine": "m"},
        "universe": {"companies": len(companies), "etf_excluded": []},
        "coverage": {"ok": len(companies)},
        "errors": [],
        "live_fetches": 0,
        "companies": companies,
    }


def test_compare_refuses_another_day_and_a_live_snapshot():
    a, b = snap("a", []), snap("b", [], today="2026-11-29")
    with pytest.raises(v.VerifyRefused, match="different days"):
        v.compare(a, b, {})
    b = snap("b", [])
    b["live_fetches"] = 2
    with pytest.raises(v.VerifyRefused, match="live SEC fetches"):
        v.compare(a, b, {})


def test_compare_orders_the_loud_table_and_warns_on_the_same_code():
    a = snap(
        "main",
        [
            ent(shares("flag", 1), sid="s1", ticker="ZZZ"),
            ent(shares("auto", 100), sid="s2", ticker="BBB"),
            ent(shares("flag", 5, flags=("dual-class",)), sid="s3", ticker="AAA"),
            ent(shares("auto", 7), sid="s4", ticker="CCC"),
        ],
    )
    b = snap(
        "branch",
        [
            ent(shares("auto", 2), sid="s1", ticker="ZZZ"),  # FLAG-TO-AUTO
            ent(shares("auto", 90), sid="s2", ticker="BBB"),  # DIFFERS-AUTO
            ent(shares("flag", 5), sid="s3", ticker="AAA"),  # FLAG-REMOVED
            ent(shares("auto", 7), sid="s4", ticker="CCC"),  # MATCH
        ],
        code="y",
    )
    key = {("s2", "shares_outstanding"): KeyEntry([answer(100)]),
           ("s4", "shares_outstanding"): KeyEntry([answer(7)])}  # fmt: skip
    rep = v.compare(a, b, key)
    assert [(r["ticker"], r["class"]) for r in rep["loud"]] == [
        ("BBB", v.DIFFERS_AUTO),
        ("AAA", v.FLAG_REMOVED),
        ("ZZZ", v.FLAG_TO_AUTO),
    ]
    assert rep["counts"][v.MATCH] == 1 and rep["header"]["warnings"] == []
    md, rows_csv = v.render_markdown(rep), v.render_csv(rep)
    assert (
        "## LOUD (3)" in md and "CCC" not in md.split("## Counts per class")[0]
    )  # MATCH: a count only
    assert len(rows_csv.strip().splitlines()) == 1 + 4 * 2  # every company and type, MATCH included
    same = v.compare(a, snap("again", a["companies"]), {})
    assert same["header"]["warnings"] and "SAME" in same["header"]["warnings"][0]


def test_FLAG_TO_AUTO_is_not_shadowed_when_flags_disappear():
    """A flagged candidate whose flags disappear as it becomes AUTO must classify as FLAG-TO-AUTO (and appear on the
    hand-check checklist), while still recording the removed flags."""
    a = snap(
        "main",
        [
            ent(
                shares("flag", 110, flags=("dual-class", "class-outside-eps")),
                sid="s1",
                ticker="CVNA",
            )
        ],
    )
    b = snap("branch", [ent(shares("auto", 72), sid="s1", ticker="CVNA")], code="y")
    rep = v.compare(a, b, {})
    (row,) = [r for r in rep["rows"] if r["fact_type"] == "shares_outstanding"]
    assert row["class"] == v.FLAG_TO_AUTO
    assert row["flags_removed"] == ["class-outside-eps", "dual-class"]
    assert "flags-removed" in row["tags"] and "flag-to-auto" in row["tags"]
    md = v.render_markdown(rep)
    assert "## FLAG to AUTO: check each against its filing by hand (1)" in md
    assert "- CVNA shares:" in md


def test_fractional_and_terminated_ads_ratios_compare_and_render_exactly():
    """W4 fractional ratios store ``ads_ratio=None`` and ``ads_shares_per_ads=0.1``: compare must read the exact
    column (never treat two fractional ratios as equal None), and render ``0.1:1`` instead of ``-:1``.
    """
    b_tenth = shares("flag", 100, ads=(None, "known"))
    b_tenth["fact"]["ads_shares_per_ads"] = 0.1
    b_half = shares("flag", 100, ads=(None, "known"))
    b_half["fact"]["ads_shares_per_ads"] = 0.5
    ans_tenth = Answer(
        "d1",
        "approve",
        STEWARD,
        "2026-07-01T10:00:00+00:00",
        "f1",
        ref(ACC1),
        ACC1,
        "2026-06-30",
        {"shares": 100, "ads_ratio": None, "ads_shares_per_ads": 0.1, "ads_ratio_status": "known"},
        True,
    )
    key = KeyEntry([ans_tenth])
    assert cls(ent(b_half), ent(b_tenth), key)["class"] == v.MATCH
    assert cls(ent(b_tenth), ent(b_half), key)["class"] == v.DIFFERS_FLAG
    assert v.value_text("shares_outstanding", b_tenth["fact"]) == "100 (ADS 0.1:1)"
    b_term = shares("flag", 100, ads=(None, "terminated"))
    b_term["fact"]["ads_ratio_changes_on"] = "2026-02-02"
    assert v.value_text("shares_outstanding", b_term["fact"]) == "100 (ADR ended 2026-02-02)"


def _skipped(row: dict[str, Any], reason: str = "already_on_file") -> dict[str, Any]:
    """The same AUTO reading, but the machine would write nothing now (``would_now`` a skip)."""
    return {**row, "would_now": {"action": "skip", "reason": reason}}


def test_a_value_the_machine_would_not_write_is_neither_UNBASED_nor_NOTHING_TO_AUTO():
    """``would_now`` decides "applies": a B reading already on file (a nightly between the snapshots stored it) writes
    nothing, so it is not a value applied. UNBASED-AUTO and NOTHING-TO-AUTO stay loud only when B would apply.
    """
    b_apply = shares("auto", 30_000_000)
    b_skip = _skipped(shares("auto", 30_000_000))
    for a in (None, ent(status="error:KeyError")):
        assert cls(a, ent(b_apply))["class"] == v.UNBASED_AUTO
        r = cls(a, ent(b_skip))
        assert r["class"] == v.UNCOMPARABLE and not r["loud"], a
    # A found nothing: loud when B would apply, not when it would skip as already on file
    assert cls(ent(nothing()), ent(b_apply))["class"] == v.NOTHING_TO_AUTO
    r = cls(ent(nothing()), ent(b_skip))
    assert r["class"] == v.MOVED and not r["loud"]
    r = cls(ent(), ent(_skipped(shares("auto", 1), "older_than_on_file")))
    assert not r["loud"] and r["class"] != v.NOTHING_TO_AUTO
