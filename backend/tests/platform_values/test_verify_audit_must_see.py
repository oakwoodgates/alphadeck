"""MUST SEE: the audit's layer on top of its loudness (``platform_values.audit.must_see``, ``attention``). PURE.

What is pinned, from direct inputs:

- the HARD CONSTRAINT: ``material_key`` of representative rows is the key the code gave before must-see existed
  (the hex below was computed on dd95a3a6), so the steward's keeps still match; must-see changes no severity and no
  loudness;
- the continuity test of ``split-listed-at-acceptance`` (``split_continuity``): 119,439,307 after 120,161,818 with
  a 40-times reverse split passes; 148,089,758 after 142,289,365 with an 8-for-1 forward split passes; no earlier
  count, an earlier count accepted after the listing, a 2-for-1 split, or a ratio outside [0.5, 2] does not; the
  earlier count is the CURRENT version of its period (a steward correction beats the original it supersedes);
- the settle needs a SECOND NUMBER (``settle_split_listed``): the two real cases settle only with an agreeing
  Massive.com reading; a 4x offering then a 1-for-5 reverse split (10,000,000 then 8,000,000 post-split, x0.8 of the
  earlier count) passes continuity but stays must-see with a reading that differs and with none;
- the must-see rules: ``DIFFERS``, an unsettled split, another HIGH finding, a statements gap over 5%, a
  ``vendor-gap`` (even on a settled row); a ``steward-check`` UNCONFIRMED alone is quiet;
- "Needs a reader": a class sum the extractor cannot weigh, ``first-of-multi-class``, and the printed-counts
  ``value-not-in-passage``, each named; never when something is must-see;
- the DIFFERS detail with equal counts names what differs, and the detail is no part of the key;
- the report: MUST SEE first, then Needs a reader, then the settled and quiet sections; no LOUD table (each loud
  value is listed once); the header adds up.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID

from domain.splits import ListedSplit
from platform_values import audit as au
from platform_values import vendor_check as vc

F = au.Finding
TODAY = date(2026, 7, 23)
ACCEPTED = datetime(2026, 2, 10, 21, 0, tzinfo=timezone.utc)
LISTED = datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc)
IN_FORCE = date(2026, 3, 2)
REF = "https://www.sec.gov/Archives/edgar/data/7/000000000726000001/a.htm"


def _row(value: float = 120_161_818, **kw) -> au.AuditRow:
    base = dict(
        security_id=UUID(int=1),
        ticker="ACME",
        fact_id=UUID(int=2),
        value=value,
        valid_from=date(2025, 12, 31),
        source="annual-cover",
        source_ref=None,
        ratified_by="steward@example.test",
        ads_ratio=None,
        ads_ratio_status=None,
    )
    base.update(kw)
    return au.AuditRow(**base)


def _keyed(findings, steward_key: str = "", **kw) -> au.AuditRow:
    r = _row(**kw)
    r.findings = list(findings)
    r.steward_key = steward_key
    return r


def _split(ratio_from, ratio_to, first_listed_at=LISTED) -> ListedSplit:
    return ListedSplit(
        IN_FORCE, IN_FORCE, ratio_from, ratio_to, "confirmed", first_listed_at=first_listed_at
    )


def _prior(shares: float, accepted: datetime, on: date = date(2025, 9, 30), **kw) -> dict:
    return {"shares": shares, "valid_from": on, "filing_accepted": accepted, **kw}


def _vendor(value: float, splits, weighted=None, read_on: date = date(2026, 7, 1)):
    """``vendor_check.compare_row`` over the audited count (no basis, accepted when the split was listed) and a
    reading of ``weighted`` (None: no reading)."""
    fact = {"shares": value, "valid_from": date(2025, 12, 31), "filing_accepted": ACCEPTED}
    reading = (
        None
        if weighted is None
        else {"read_on": read_on, "listed": True, "weighted_shares": Decimal(weighted)}
    )
    return vc.compare_row(fact, list(splits), reading, today=TODAY, threshold_pct=1.0), reading


# --- the HARD CONSTRAINT: the key is unchanged ------------------------------------------------------------------


def test_the_material_key_of_representative_rows_is_the_key_from_before_must_see():
    """The keys below were computed by ``material_key`` on dd95a3a6 (before must-see): 90 kept rows on prod match on
    them. Must-see reads the rows; it never feeds the key."""
    differs = _keyed(
        [
            F(au.STEWARD_CHECK, au.HIGH, "x"),
            F("split-listed-at-acceptance", au.HIGH, "y"),
            F("stale-18m", au.NORMAL, "z"),
            F("single-source-auto", au.INFO, "i"),
        ],
        "DIFFERS|0000000007-26-000001|120161818.0|1.0",
    )
    unconfirmed = _keyed(
        [F(au.STEWARD_CHECK, au.NORMAL, "x"), F("class-sum-unweighted", au.NORMAL, "c")],
        "UNCONFIRMED|none|no cover found",
    )
    machine = _keyed(
        [
            F("ads-one-unproven", au.HIGH, "q"),
            F("statement-disagrees", au.NORMAL, "s", gap_pct=12.0),
            F("no-statement-crosscheck", au.NORMAL, "n"),
        ],
        ratified_by="auto",
    )
    assert differs.material_key() == "20f88928ba78"
    assert unconfirmed.material_key() == "206e4fa47db5"
    assert machine.material_key() == "ac08923853df"
    # settling the split changes neither the key, the severity nor the loudness: only the attention
    before = (differs.material_key(), [f.severity for f in differs.findings], differs.loud)
    differs.steward_check = au.CONFIRMED  # so only the split can make it must-see
    differs.findings[0] = F(au.STEWARD_CHECK, au.INFO, "x")
    assert differs.attention == au.MUST_SEE
    key = differs.material_key()
    differs.split_settled = [
        au.split_continuity(
            120_161_818, _split(40, 1), [_prior(119_439_307, LISTED.replace(month=1))]
        )
    ]
    assert differs.material_key() == key and differs.loud
    assert differs.attention == au.SETTLED
    assert before[0] == "20f88928ba78" and before[2]


def test_a_gap_is_no_part_of_a_findings_identity():
    assert F("statement-disagrees", au.NORMAL, "d", gap_pct=1.0) == F(
        "statement-disagrees", au.NORMAL, "d"
    )
    assert hash(F("a", au.NORMAL, "d", gap_pct=9.0)) == hash(F("a", au.NORMAL, "d"))


# --- the continuity test ---------------------------------------------------------------------------------------


def test_a_count_continuous_with_an_earlier_one_before_a_large_split_settles():
    before_listing = datetime(2025, 11, 12, 20, 0, tzinfo=timezone.utc)
    reverse = _split(40, 1)  # one new share for 40 old: a count moves x1/40
    assert reverse.factor == 40
    got = au.split_continuity(120_161_818, reverse, [_prior(119_439_307, before_listing)])
    assert got is not None and (got.prior_value, got.value, got.split_factor) == (
        119_439_307,
        120_161_818,
        40,
    )
    text = got.text()
    assert "119,439,307" in text and "120,161,818" in text and "x0.025" in text
    forward = _split(1, 8)  # eight new shares for one old: a count moves x8
    assert forward.factor == 0.125
    got = au.split_continuity(142_289_365, forward, [_prior(148_089_758, before_listing)])
    assert got is not None and "x8" in got.text()


def test_no_earlier_count_a_small_split_or_a_jump_does_not_settle():
    before_listing = datetime(2025, 11, 12, 20, 0, tzinfo=timezone.utc)
    after_listing = datetime(2026, 2, 5, 20, 0, tzinfo=timezone.utc)
    assert au.split_continuity(120_161_818, _split(40, 1), []) is None
    # the only earlier count was accepted after the split was listed: it may be post-split itself
    assert (
        au.split_continuity(120_161_818, _split(40, 1), [_prior(119_439_307, after_listing)])
        is None
    )
    # a 2-for-1: a post-split count sits within [0.5, 2] of a pre-split one, so continuity proves nothing
    assert (
        au.split_continuity(120_161_818, _split(1, 2), [_prior(119_439_307, before_listing)])
        is None
    )
    # the count jumped: it may be post-split
    assert (
        au.split_continuity(3_004_045, _split(40, 1), [_prior(119_439_307, before_listing)]) is None
    )
    # a split whose first listing is unknown is never settled
    assert (
        au.split_continuity(120_161_818, _split(40, 1, None), [_prior(119_439_307, before_listing)])
        is None
    )
    # the bounds are inclusive: x2 and x0.5 settle; the factor bound is inclusive at 5 and 1/5
    assert au.split_continuity(200, _split(5, 1), [_prior(100, before_listing)]) is not None
    assert au.split_continuity(50, _split(1, 5), [_prior(100, before_listing)]) is not None
    assert au.split_continuity(201, _split(5, 1), [_prior(100, before_listing)]) is None
    assert au.split_continuity(100, _split(4, 1), [_prior(100, before_listing)]) is None


def test_the_newest_earlier_count_is_the_one_compared():
    older = _prior(3_000_000, datetime(2024, 3, 1, tzinfo=timezone.utc), date(2023, 12, 31))
    newer = _prior(119_439_307, datetime(2025, 11, 12, tzinfo=timezone.utc))
    got = au.split_continuity(120_161_818, _split(40, 1), [older, newer])
    assert got is not None and got.prior_value == 119_439_307
    # the other way round, the newest earlier count is the jump: not settled
    assert au.split_continuity(3_000_000, _split(40, 1), [older, newer]) is None


def _split_row(priors, splits, weighted=None, value: float = 120_161_818):
    row = _row(value, filing_accepted=ACCEPTED, ratified_by="auto")
    row.findings = au.audit_value(
        row,
        text=None,
        companyfacts=None,
        companyfacts_known=False,
        annual=False,
        has_f6=False,
        exchange=None,
        note=None,
        decision=None,
        has_candidate=False,
        today=TODAY,
        splits=splits,
    )
    check, reading = _vendor(value, splits, weighted)
    row.split_settled = au.settle_split_listed(row, splits, priors, vendor=check, reading=reading)
    return row


EARLIER = datetime(2025, 11, 12, tzinfo=timezone.utc)


def test_a_settled_split_finding_stays_HIGH_and_loud_and_is_quiet():
    """The two real cases settle only with an agreeing Massive.com reading (the count scaled by the split as the cap
    scales it: 120,161,818 / 40 = 3,004,045.45; 142,289,365 x 8 = 1,138,314,920)."""
    earlier = [_prior(119_439_307, EARLIER)]
    settled = _split_row(earlier, [_split(40, 1)], weighted=3_004_045)
    no_reading = _split_row(earlier, [_split(40, 1)])
    open_ = _split_row([], [_split(40, 1)], weighted=3_004_045)
    small = _split_row(earlier, [_split(1, 2)], weighted=60_080_909)
    for r in (settled, no_reading, open_, small):
        hit = next(f for f in r.findings if f.check == "split-listed-at-acceptance")
        assert hit.severity == au.HIGH and r.loud and r.high
    assert settled.material_key() == open_.material_key()  # the evidence is no part of the key
    assert settled.attention == au.SETTLED and not settled.must_see[0]
    text = settled.split_settled[0].text()
    assert "119,439,307" in text and "Massive.com's 3,004,045" in text and "agrees" in text
    assert no_reading.attention == au.MUST_SEE  # continuity alone never settles
    assert open_.attention == au.MUST_SEE and "do not both settle" in open_.must_see[1]
    assert small.attention == au.MUST_SEE
    forward = _split_row(
        [_prior(148_089_758, EARLIER)], [_split(1, 8)], weighted=1_138_314_920, value=142_289_365
    )
    assert forward.attention == au.SETTLED
    assert _split_row(
        [_prior(148_089_758, EARLIER)], [_split(1, 8)], value=142_289_365
    ).attention == (au.MUST_SEE)
    # two splits listed at the acceptance: settled only when each one is
    both = _split_row(earlier, [_split(40, 1), _split(1, 2)], weighted=1_502_023)
    assert both.split_settled is None and both.attention == au.MUST_SEE


def test_an_offering_then_a_reverse_split_passes_continuity_and_stays_must_see():
    """10,000,000 shares, a 4x offering (40,000,000), then a 1-for-5 reverse split: 8,000,000 post-split, x0.8 of the
    earlier count, so continuity alone would call it pre-split. Massive.com's 8,000,000 is on today's basis; the
    count scaled as pre-split is 1,600,000: the comparison differs and the finding stays must-see. With no reading
    it stays must-see too."""
    earlier = [_prior(10_000_000, EARLIER)]
    assert au.split_continuity(8_000_000, _split(5, 1), earlier) is not None  # continuity is fooled
    differs = _split_row(earlier, [_split(5, 1)], weighted=8_000_000, value=8_000_000)
    assert differs.split_settled is None and differs.attention == au.MUST_SEE
    none = _split_row(earlier, [_split(5, 1)], value=8_000_000)
    assert none.split_settled is None and none.attention == au.MUST_SEE
    # a reading taken before the split took effect is not comparable: never a second number
    early = _split_row(earlier, [_split(5, 1)], weighted=1_600_000, value=8_000_000)
    assert early.split_settled is not None  # control: read after the split, it agrees
    check, reading = _vendor(8_000_000, [_split(5, 1)], 1_600_000, read_on=date(2026, 2, 20))
    assert check.kind == vc.KIND_READING_PREDATES_CHANGE
    row = _split_row(earlier, [_split(5, 1)], value=8_000_000)
    assert (
        au.settle_split_listed(row, [_split(5, 1)], earlier, vendor=check, reading=reading) is None
    )


def test_a_settled_row_with_a_vendor_gap_is_must_see():
    settled = _split_row([_prior(119_439_307, EARLIER)], [_split(40, 1)], weighted=3_004_045)
    assert settled.attention == au.SETTLED
    settled.findings.append(F(au.VENDOR_GAP, au.NORMAL, "gap", gap_pct=-90.0))
    assert settled.attention == au.MUST_SEE and "Massive.com" in settled.must_see[1]


def test_the_earlier_count_is_the_current_version_of_its_period():
    """A steward correction supersedes the original of the same period: the correction is compared, and on a tie of
    acceptance and date the newest write wins."""
    original = _prior(
        3_000_000, EARLIER, id="a", recorded_at=datetime(2025, 11, 13, tzinfo=timezone.utc)
    )
    corrected = _prior(
        119_439_307, EARLIER, id="b", recorded_at=datetime(2025, 12, 1, tzinfo=timezone.utc)
    )
    aside = _prior(
        1, EARLIER, id="c", recorded_at=datetime(2025, 12, 5, tzinfo=timezone.utc), set_aside=True
    )
    audited = _prior(120_161_818, ACCEPTED, date(2025, 12, 31), id="me", recorded_at=ACCEPTED)
    current = au.current_priors([corrected, original, aside, audited], "me")
    assert [p["id"] for p in current] == ["b"]
    assert au.split_continuity(120_161_818, _split(40, 1), current).prior_value == 119_439_307
    # the tie itself, with both versions handed in: the newest write wins, whatever the order
    for pair in ([original, corrected], [corrected, original]):
        assert au.split_continuity(120_161_818, _split(40, 1), pair).prior_value == 119_439_307


# --- the must-see rules ----------------------------------------------------------------------------------------


def _cf(on: str, value: float) -> dict:
    return {
        "facts": {
            "ifrs-full": {
                "NumberOfSharesOutstanding": {"units": {"shares": [{"end": on, "val": value}]}}
            }
        }
    }


def _statement_row(value: float, statement: float) -> au.AuditRow:
    row = _row(value, ratified_by="auto")
    row.findings = au.audit_value(
        row,
        text=None,
        companyfacts=_cf("2025-12-31", statement),
        companyfacts_known=True,
        annual=True,
        has_f6=False,
        exchange=None,
        note=None,
        decision=None,
        has_candidate=False,
        today=TODAY,
    )
    return row


def test_a_statements_gap_over_five_percent_is_must_see_and_under_is_quiet():
    far = _statement_row(106_000_001, 100_000_001)
    near = _statement_row(101_000_001, 100_000_001)
    for r in (far, near):
        (f,) = [f for f in r.findings if f.check == "statement-disagrees"]
        assert f.severity == au.NORMAL and r.loud
    assert next(f for f in far.findings if f.check == "statement-disagrees").gap_pct > 5
    assert far.attention == au.MUST_SEE and "+6.0%" in far.must_see[1]
    assert near.attention == au.QUIET and near.must_see == (False, "")
    assert au.STATEMENT_GAP_MUST_SEE_PCT == 5.0
    # a statements gap that was not measured counts as over
    unmeasured = _keyed([F("statements-recheck-disagrees", au.NORMAL, "n")], ratified_by="auto")
    assert unmeasured.attention == au.MUST_SEE


def test_differs_and_a_high_finding_are_must_see_and_unconfirmed_alone_is_quiet():
    differs = _keyed([F(au.STEWARD_CHECK, au.HIGH, "x")], "DIFFERS|a|1|1")
    differs.steward_check = au.DIFFERS
    assert differs.attention == au.MUST_SEE and "other figures" in differs.must_see[1]
    ads = _keyed([F("ads-one-unproven", au.HIGH, "q")], ratified_by="auto")
    assert ads.attention == au.MUST_SEE and "ADS ratio of 1" in ads.must_see[1]
    plain_ads = _keyed([F("ads-one-unproven", au.NORMAL, "q")], ratified_by="auto")
    assert plain_ads.attention == au.QUIET
    unconfirmed = _keyed([F(au.STEWARD_CHECK, au.NORMAL, "x")], "UNCONFIRMED|none|why")
    unconfirmed.steward_check = au.UNCONFIRMED
    unconfirmed.extractor = {"kind": "flag", "reason": "no cover", "fact": None}
    assert unconfirmed.loud and unconfirmed.attention == au.QUIET
    # a kept value and a quiet one have no attention
    unconfirmed.kept = {"flag_id": "f"}
    assert unconfirmed.attention is None
    assert _keyed([F("single-source-auto", au.INFO, "i")]).attention is None


def test_needs_a_reader_names_why_and_never_outranks_must_see():
    review = _keyed(
        [F(au.STEWARD_CHECK, au.NORMAL, "x"), F("class-sum-unweighted", au.NORMAL, "c")],
        "UNCONFIRMED|none|w",
    )
    review.steward_check = au.UNCONFIRMED
    review.extractor = {"kind": "flag", "reason": "class-economics-unread", "fact": None}
    assert review.attention == au.NEEDS_READER and not review.must_see[0]
    assert au.needs_reader(review) == [
        "a class sum the extractor cannot weigh, never checked against the filing's words"
    ]
    # the extractor reaches a value: not this reason (an older reading, say): quiet
    review.extractor = {"kind": "flag", "reason": None, "fact": {"value": 5, "source_ref": REF}}
    assert review.attention == au.QUIET
    # a must-see reason wins
    review.extractor = {"kind": "flag", "reason": "w", "fact": None}
    review.findings.append(F("ads-one-unproven", au.HIGH, "q"))
    assert review.attention == au.MUST_SEE
    # one class of several
    first = _keyed(
        [F("first-of-multi-class", au.NORMAL, "the value is the first of 2")], ratified_by="auto"
    )
    assert first.attention == au.NEEDS_READER
    assert au.needs_reader(first) == ["the value is one class of a cover that prints several"]
    # the printed-counts value-not-in-passage, not its other variants
    printed = _keyed(
        [F("value-not-in-passage", au.NORMAL, "the cover prints 1,000, 2,000, not 5,000")],
        ratified_by="auto",
    )
    assert (
        printed.attention == au.NEEDS_READER
        and "neither one of them" in au.needs_reader(printed)[0]
    )
    chosen = _keyed(
        [
            F(
                "value-not-in-passage",
                au.NORMAL,
                "companyfacts' count was CHOSEN over the cover: ...",
            )
        ],
        ratified_by="auto",
    )
    assert chosen.attention == au.QUIET


# --- the DIFFERS detail ----------------------------------------------------------------------------------------


def _reading(value: float, **fact) -> dict:
    base = {
        "value": value,
        "source_ref": REF,
        "event_date": "2025-12-31",
        "flags": ["x-flag"],
        "note": "",
    }
    return {"kind": "flag", "reason": None, "fact": {**base, **fact}}


def test_differs_with_the_same_count_names_what_differs_and_the_detail_is_not_keyed():
    steward = {"shares": 64_000_000, "valid_from": date(2025, 12, 31), "source_ref": REF}
    ads = _reading(64_000_000, ads_ratio_status="known", ads_ratio=5, ads_shares_per_ads=5)
    cls, f, material = au.steward_check(steward, ads)
    assert cls == au.DIFFERS and f.severity == au.HIGH
    assert f.detail.count("64,000,000") == 1, f.detail
    assert (
        "the ADS status or ratio differs" in f.detail
        and "ADS 5:1" in f.detail
        and "no ADS ratio" in f.detail
    )
    basis = _reading(64_000_000, count_basis_date="2026-03-02")
    cls, f2, material2 = au.steward_check(steward, basis)
    assert (
        cls == au.DIFFERS and "the share basis differs" in f2.detail and "2026-03-02" in f2.detail
    )
    # another count keeps the two-number detail
    cls, f3, _ = au.steward_check(steward, _reading(65_000_000))
    assert cls == au.DIFFERS and "65,000,000" in f3.detail and "64,000,000" in f3.detail
    # the detail is no part of the key: the same class and reading, another detail, the same key
    a = _keyed([f], material)
    b = _keyed([F(au.STEWARD_CHECK, au.HIGH, "a wholly different detail")], material)
    assert a.material_key() == b.material_key()
    assert material == f"{au.DIFFERS}|0000000007-26-000001|64000000.0|5.0"


# --- the report ------------------------------------------------------------------------------------------------


def test_the_report_lists_must_see_first_and_its_header_adds_up():
    must = _keyed([F("ads-one-unproven", au.HIGH, "q")], ratified_by="auto", ticker="MUST")
    quiet = _keyed([F("stale-18m", au.NORMAL, "old")], ratified_by="auto", ticker="QUIET")
    settled = _split_row([_prior(119_439_307, EARLIER)], [_split(40, 1)], weighted=3_004_045)
    settled.ticker = "SETTLED"
    review = _keyed(
        [F(au.STEWARD_CHECK, au.NORMAL, "x"), F("class-sum-unweighted", au.NORMAL, "c")],
        "UNCONFIRMED|none|w",
        ticker="REVIEW",
    )
    review.steward_check = au.UNCONFIRMED
    review.extractor = {"kind": "flag", "reason": "class-economics-unread", "fact": None}
    rows = [must, quiet, settled, review]
    counts = {"values": 4, "loud_values": sum(r.loud for r in rows), **au.attention_counts(rows)}
    assert counts == {
        "values": 4,
        "loud_values": 4,
        "must_see_values": 1,
        "quiet_values": 2,
        "settled_values": 1,
        "needs_reader_values": 1,
    }
    assert (
        counts["must_see_values"] + counts["quiet_values"] + counts["needs_reader_values"]
        == counts["loud_values"]
    )
    rep = au.AuditReport(today=TODAY, rows=rows, database="t", cache_dir="c", counts=counts)
    md = au.render_markdown(rep)
    assert (
        "MUST SEE (may show a wrong number): 1; quiet: 2 (of which a split settled as pre-split: 1)"
        in md
    )
    order = [
        md.index("## MUST SEE"),
        md.index("## Needs a reader"),
        md.index("## Quiet: a split settled"),
        md.index("## Quiet: loud, nothing"),
    ]
    assert order == sorted(order)
    assert "## LOUD (" not in md
    # each loud value is listed once among the attention sections (the steward-check tables follow, as before)
    sections = md.split("## Steward values")[0]
    for t in ("MUST", "QUIET", "SETTLED", "REVIEW"):
        assert sections.count(f"| {t} |") == 1, t
    assert "needs a reader (no machine evidence either way): 1" in md
    must_table = md.split("## MUST SEE")[1].split("## Needs a reader")[0]
    assert "MUST" in must_table and "QUIET" not in must_table and "REVIEW" not in must_table
    assert "119,439,307" in md.split("## Quiet: a split settled")[1].split("## Quiet: loud")[0]
    csv = au.render_csv(rep)
    assert csv.splitlines()[0].endswith(
        "attention,must_see_reason,needs_reader_reason,split_settled"
    )
    assert len(csv.splitlines()) == 5  # every row
    doc = au.to_json(rep)
    by = {r["ticker"]: r for r in doc["rows"]}
    assert by["MUST"]["attention"] == au.MUST_SEE and by["MUST"]["must_see"]
    assert by["SETTLED"]["split_settled"][0]["split_factor"] == "40"
    assert by["REVIEW"]["attention"] == au.NEEDS_READER and by["REVIEW"]["needs_reader"]
