"""Fundamentals ingest: quarterly revenue and share-count series from SEC ``companyfacts``.

One pull returns a name's full XBRL history. Each point is dated at its own filing's public date
(invariant #1), never the period end. Revenue uses one current label (``select_revenue``): native
quarters plus a derived Q4, with impossible rows screened out (``_label_series``). All three share
concepts are stored; the ``share_creep`` detector picks one on read.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.clock import db_now
from db.session import DEFAULT_TENANT_ID
from domain.security import Security
from ingest.edgar import filing_order
from ingest.edgar.acceptance import public_date, resolve_listed_filing
from ingest.edgar.client import EdgarClient
from ingest.edgar.extract import REVENUE_CONCEPTS, companyfacts_url
from ingest.edgar.lineage_facts import ShareBasis, lineage_listings, merge_companyfacts
from securities import cik_lineage
from skips.kinds import REVENUE_Q4_REJECTED, SHARE_ROW_UNREAD
from skips.tally import SkipReporter

# The metric_key the revenue series is stored under. The detector repeats the literal
# (``signals.revenue_acceleration._REVENUE_METRIC``) so it needs no ingest import.
REVENUE_METRIC = "revenue"

# The shares-outstanding metric_keys; the ``share_creep`` detector repeats these literals. The
# ``_xbrl`` suffix keeps them distinct from the ratified ``fact_shares_outstanding`` table.
SHARES_OUT_METRIC = (
    "shares_out_xbrl"  # us-gaap:CommonStockSharesOutstanding (balance-sheet instant)
)
SHARES_OUT_COVER_METRIC = "shares_out_cover_xbrl"  # dei:EntityCommonStockSharesOutstanding (cover)
SHARES_ISSUED_METRIC = "shares_issued_xbrl"  # us-gaap:CommonStockSharesIssued

# (metric_key, taxonomy, concept) — all three stored; the detector's read-side ladder decides which
# expresses a name (the evidence/policy seam: re-ordering the ladder is a code edit, zero re-ingest).
SHARE_CONCEPTS: tuple[tuple[str, str, str], ...] = (
    (SHARES_OUT_METRIC, "us-gaap", "CommonStockSharesOutstanding"),
    (SHARES_OUT_COVER_METRIC, "dei", "EntityCommonStockSharesOutstanding"),
    (SHARES_ISSUED_METRIC, "us-gaap", "CommonStockSharesIssued"),
)

# companyfacts revenue DURATION rows classified by span (end − start). A clean fiscal quarter is ~85-98d; a
# 6/9/12-month YTD/annual is longer. These windows separate a standalone quarter from a cumulative period —
# they are DATA-parse dials (like the extractor's regexes/windows), never call-engine tuning.
_QUARTER_MIN_DAYS = 80
_QUARTER_MAX_DAYS = 100
_YTD9_MIN_DAYS = 250  # ~9 months (the Q1–Q3 cumulative on the Q3 10-Q)
_YTD9_MAX_DAYS = 295
_ANNUAL_MIN_DAYS = 350  # ~12 months (the fiscal-year total on the 10-K)
_ANNUAL_MAX_DAYS = 380

# The data-quality screen's tolerance: two totals within 0.5% are "the same total". A data-parse
# dial like the spans above, never call-engine tuning.
_SAME_TOTAL_TOL = 0.005
# ...and "the year's other quarters are a material share of it" (shape 1's guard): at least 5% of the total.
# Below that, a quarter equal to the year is a year earned in one quarter (a milestone beside a $30K
# quarter), which is real data and kept.
_OTHER_QUARTERS_MIN_SHARE = 0.05

# Why ``_label_series`` rejected a row (``ScreenedRow.reason``).
SCREEN_FY_IN_QUARTER = "fy_total_in_quarter"  # a fiscal-year total filed under a quarter context
SCREEN_YEAR_IN_Q4 = (
    "year_in_q4_context"  # an annual report's Q4-context row standing in for the year
)
SCREEN_RESTATED_FY_Q4 = (
    "q4_restated_fy_basis"  # a derived Q4 whose FY and 9-month sit on different bases
)


@dataclass(frozen=True)
class QuarterPoint:
    """One quarterly metric point and the single filing that made it knowable. ``basis`` is
    'native' (a standalone XBRL quarter) or 'derived' (FY minus 9-month YTD). A restatement of the
    same period is a distinct point with a later ``filed``."""

    metric_key: str
    period_end: date
    value: float
    filed: date
    accession: str
    basis: str
    fiscal_period: str | None
    fiscal_year: int | None
    unit: str = (
        "USD"  # 'USD' (revenue) | 'shares' (the share-count series) — the stored unit column
    )
    # the XBRL concept a revenue point was read from, stored as ``companyfacts:<concept>``: two tags
    # can share one accession, so a card can say which tag's number it used (#6). Dating never reads
    # it.
    concept: str | None = None
    # SEC's trusted acceptance of ``accession`` (``date_revenue_points``); ``None`` = not known, and
    # the point is dated by ``filed``
    accepted: datetime | None = None
    # read from an amendment: filed on the same date as what it amends, it is the later word
    amended: bool = False

    @property
    def valid_from(self) -> date:
        """The stored ``valid_from`` — the PUBLIC date: the acceptance's market-time date (a 10-Q accepted after
        17:30 ET carries the next business day's ``filed``), else ``filed``."""
        return public_date(self.accepted, self.filed)


@dataclass(frozen=True)
class FundamentalsResult:
    """The ingest receipt: ``appended`` = new (security, metric, period_end, filed) versions stored;
    ``skipped`` = already-stored versions (the idempotency counter — a re-run appends ZERO, count-the-table
    guarded); ``screened`` = the revenue rows the data-quality screen rejected (never stored) — carried
    whole, not as a count, so the nightly can print and record WHY (``pipeline.ingest_fundamentals``).
    """

    appended: int
    skipped: int
    screened: tuple[ScreenedRow, ...] = ()
    # the predecessors whose share-denominated rows were held out (share basis not shown 1:1,
    # ``ingest.edgar.lineage_facts.share_basis``)
    held_out: tuple[ShareBasis, ...] = ()


@dataclass(frozen=True)
class ScreenedRow:
    """One revenue row the data-quality screen kept out of the series: reported, never stored.

    ``value`` is what the row would have stored as the quarter; ``reference`` is the figure it was
    judged against (the FY total, or for ``year_in_q4_context`` the 9-month YTD). ``reason`` is one
    of the ``SCREEN_*`` constants.
    """

    reason: str
    period_end: date
    filed: date
    value: float
    reference: float
    accession: str


@dataclass(frozen=True)
class RejectedQ4:
    """A fourth quarter not derived because the year's total is not above its first nine months.
    ``accession``, ``form`` and ``filed`` are the annual report's."""

    period_end: date
    filed: date
    accession: str
    form: str | None
    year_total: float
    nine_months: float


def _span_days(row: dict[str, Any]) -> int | None:
    s, e = row.get("start"), row.get("end")
    if not s or not e:
        return None
    return (date.fromisoformat(e) - date.fromisoformat(s)).days


def _stampable_usd_duration_rows(node: dict[str, Any] | None) -> list[dict[str, Any]]:
    """One concept's USD duration rows that carry every field the knowability stamp needs
    (start/end/val/filed/accn); anything sparse is dropped (honest — an unstampable row is not fabricated
    into one)."""
    rows = node.get("units", {}).get("USD", []) if node else []
    return [
        r
        for r in rows
        if r.get("start")
        and r.get("end")
        and r.get("val") is not None
        and r.get("filed")
        and r.get("accn")
    ]


@dataclass(frozen=True)
class RevenueSelection:
    """``select_revenue``'s answer: the current revenue label (``None`` when no label yields a
    quarter), its sorted points, ``labels`` mapping each label with a quarter to ``(quarters, first
    period end, last period end)``, the chosen label's screened rows, and ``rejected_q4``: the fourth
    quarters left out of the series and not in it from another filing (every label's when none was chosen).
    """

    concept: str | None
    points: list[QuarterPoint]
    labels: dict[str, tuple[int, date, date]] = field(default_factory=dict)
    screened: list[ScreenedRow] = field(default_factory=list)
    rejected_q4: list[RejectedQ4] = field(default_factory=list)


def select_revenue(companyfacts: dict[str, Any]) -> RevenueSelection:
    """Pick the company's current revenue label and its series (pure).

    Among labels that yield a quarter after the screen: the newest last quarter wins; on a tie, drop
    a tag another tied tag dominates (``_dominated``), then the most quarters, then
    ``REVENUE_CONCEPTS`` order. The series is that one label's quarters, never joined with
    another's.
    """
    facts = companyfacts.get("facts", {})
    per: dict[str, tuple[list[QuarterPoint], list[ScreenedRow]]] = {}
    rejected: dict[str, list[RejectedQ4]] = {}
    for tax, concept in REVENUE_CONCEPTS:
        pts, screened = _label_series(
            _stampable_usd_duration_rows(facts.get(tax, {}).get(concept)),
            rejected.setdefault(concept, []),
        )
        if pts:
            per[concept] = (pts, screened)
    if not per:
        return RevenueSelection(
            concept=None, points=[], rejected_q4=[q for qs in rejected.values() for q in qs]
        )
    labels = {
        c: (
            len({(q.period_end, q.filed) for q in p}),
            p[0].period_end,
            max(q.period_end for q in p),
        )
        for c, (p, _s) in per.items()
    }
    newest = max(last for _n, _first, last in labels.values())
    tied = [c for c in per if labels[c][2] == newest]
    # a tie never prefers a PART of revenue over the whole: drop a tag that another tied tag dominates on
    # the filings both carry (``_dominated``); then the longest history, then the list order (``per`` is in
    # REVENUE_CONCEPTS order and ``max`` keeps the first of equal keys)
    whole = [c for c in tied if not any(_dominated(per[c][0], per[o][0]) for o in tied if o != c)]
    current = max(whole or tied, key=lambda c: labels[c][0])
    pts, screened = per[current]
    have = {p.period_end for p in pts}
    return RevenueSelection(
        concept=current,
        points=[replace(p, concept=current) for p in pts],
        labels=labels,
        screened=screened,
        rejected_q4=[q for q in rejected[current] if q.period_end not in have],
    )


def _dominated(part: list[QuarterPoint], whole: list[QuarterPoint]) -> bool:
    """Is tag ``part`` a subset of tag ``whole``? True when they share a (period, filing) and
    ``whole`` reports at least ``part``'s number on every shared one (within 0.5%) and more on at
    least one. A component of revenue cannot exceed the total."""
    # the points are sorted with an amendment last, so it is the filing date's one value
    mine = {(p.period_end, p.filed): p.value for p in part}
    theirs = {(q.period_end, q.filed): q.value for q in whole}
    pairs = [(mine[k], v) for k, v in theirs.items() if k in mine]
    if not pairs:
        return False
    tol = _SAME_TOTAL_TOL
    return all(w >= v - tol * abs(v) for v, w in pairs) and any(
        w > v + tol * abs(v) for v, w in pairs
    )


def extract_revenue_quarters(companyfacts: dict[str, Any]) -> list[QuarterPoint]:
    """Pure, deterministic: a companyfacts dict -> the quarterly revenue points (native quarters + derived
    Q4) of the company's CURRENT revenue label (``select_revenue``), each stamped at its OWN filing. Testable
    offline against a companyfacts fixture (the ``extract_facts`` precedent — the caller owns fetching).
    Never raises on a sparse/odd doc — it yields fewer points."""
    return select_revenue(companyfacts).points


def _quarters_from_rows(rows: list[dict[str, Any]]) -> list[QuarterPoint]:
    """ONE label's stampable USD duration rows -> its quarterly points (``_label_series`` without the
    screened-row report)."""
    return _label_series(rows)[0]


def _near(a: float, b: float) -> bool:
    """Within ``_SAME_TOTAL_TOL`` of each other, relative to the larger magnitude."""
    return abs(a - b) <= _SAME_TOTAL_TOL * max(abs(a), abs(b))


_ANNUAL_FORMS = (
    "10-K",
    "20-F",
    "40-F",
)  # an annual report (incl. /A and 10-KT): where an FY total lives


def _fy_total_in_quarter(
    r: dict[str, Any],
    quarters: list[dict[str, Any]],
    annuals: list[dict[str, Any]],
    ytd9: list[dict[str, Any]],
) -> tuple[str, float] | None:
    """Is quarter-span row ``r`` a fiscal-year total under a quarter context? -> ``(reason,
    reference)`` or ``None``. Either ``r`` equals a containing FY total while the other quarters are
    a material share of it, or an annual report with no FY total carries a year-closing ``r`` at
    least the 9-month YTD. Only rows filed by ``r``'s filing count."""
    val = float(r["val"])
    known = r["filed"]
    for a in annuals:
        a_val = float(a["val"])
        if a["filed"] > known or a_val <= 0:
            continue  # quiet: not yet filed at this row's date, or no positive total to compare with
        if not (a["start"] <= r["start"] and r["end"] <= a["end"]) or not _near(val, a_val):
            continue  # quiet: not the year this row sits in, or not equal to its total
        # the year's other quarters as of r's filing: the latest version of each, by its filing
        latest: dict[str, tuple[tuple[str, bool], float]] = {}
        for q in quarters:
            if (
                q["filed"] <= known
                and q["end"] != r["end"]
                and a["start"] <= q["start"]
                and q["end"] <= a["end"]
            ):
                prior = latest.get(q["end"])
                if prior is None or filing_order.row_rank(q) >= prior[0]:
                    latest[q["end"]] = (filing_order.row_rank(q), float(q["val"]))
        others = sum(v for _f, v in latest.values() if v > 0 and not _near(v, a_val))
        if others >= _OTHER_QUARTERS_MIN_SHARE * a_val:
            return SCREEN_FY_IN_QUARTER, a_val
    if not str(r.get("form", "")).startswith(_ANNUAL_FORMS):
        return None
    if any(
        a["accn"] == r["accn"] and a["start"] <= r["start"] and r["end"] <= a["end"]
        for a in annuals
    ):
        return None  # the filing states the year: shape 1 already judged the row against it
    r_start, r_end = date.fromisoformat(r["start"]), date.fromisoformat(r["end"])
    for y in ytd9:
        if y["filed"] > known:
            continue  # quiet: filed after the row being judged, so not known then
        y_val = float(y["val"])
        gap = (r_start - date.fromisoformat(y["end"])).days
        year = (r_end - date.fromisoformat(y["start"])).days
        if (
            y_val > 0
            and 0 < gap <= 7
            and _ANNUAL_MIN_DAYS <= year <= _ANNUAL_MAX_DAYS
            and val >= y_val
        ):
            return SCREEN_YEAR_IN_Q4, y_val
    return None


def _value_run(row: dict[str, Any], same_period: list[dict[str, Any]]) -> tuple[str, str | None]:
    """For ``row``'s value, among the versions of the same period filed on or before it: ``(the
    filing that established that value, the filing of the version before it)``, using the trailing
    run of near-equal (0.5%) values. The second is ``None`` when the value never materially changed.
    """
    rank = filing_order.row_rank
    hist = sorted((rank(x), float(x["val"])) for x in same_period if rank(x) <= rank(row))
    value = float(row["val"])
    i = len(hist) - 1
    while i > 0 and _near(hist[i - 1][1], value):
        i -= 1
    return hist[i][0][0], (hist[i - 1][0][0] if i > 0 else None)


def _same_basis(a: dict[str, Any], y: dict[str, Any], annuals, ytd9) -> bool:
    """Can FY row ``a`` and 9-month row ``y`` (same fiscal year) be subtracted? Yes when the FY
    total was never materially restated; otherwise only if ``y``'s value was established after the
    FY total's previous value was filed, so the 9-month moved to the new basis too.
    """
    _fy_set, fy_prev = _value_run(
        a, [x for x in annuals if x["start"] == a["start"] and x["end"] == a["end"]]
    )
    if fy_prev is None:
        return True
    y_set, _y_prev = _value_run(
        y, [x for x in ytd9 if x["start"] == y["start"] and x["end"] == y["end"]]
    )
    return y_set > fy_prev


def _label_series(
    rows: list[dict[str, Any]],
    rejected_q4: list[RejectedQ4] | None = None,
) -> tuple[list[QuarterPoint], list[ScreenedRow]]:
    """One label's rows -> (quarterly points, screened rows). Native ~3-month facts plus a
    derived Q4 (FY minus same-year 9-month YTD) where no native quarter ends at the FY end. Screens
    a fiscal-year total under a quarter context and a derived Q4 on two restatement bases. A Q4 of zero or
    less goes to ``rejected_q4``: ``set_aside_fundamentals`` acts on screened rows.
    """
    # companyfacts can repeat a fact: the first wins. A same-date amendment is a point of its own, since
    # the two can become public on different nights (``plan_versions`` settles one night).
    points: dict[tuple[date, date, bool], QuarterPoint] = {}
    screened: list[ScreenedRow] = []
    quarters = [
        r for r in rows if (s := _span_days(r)) and _QUARTER_MIN_DAYS <= s <= _QUARTER_MAX_DAYS
    ]
    annuals = [
        r for r in rows if (s := _span_days(r)) and _ANNUAL_MIN_DAYS <= s <= _ANNUAL_MAX_DAYS
    ]

    ytd9 = [r for r in rows if (s := _span_days(r)) and _YTD9_MIN_DAYS <= s <= _YTD9_MAX_DAYS]

    # (1) native standalone quarters (Q1/Q2/Q3 — each its own filing, so knowability + versioning are per-row)
    for r in quarters:
        e, f = date.fromisoformat(r["end"]), date.fromisoformat(r["filed"])
        hit = _fy_total_in_quarter(r, quarters, annuals, ytd9)
        if hit is not None:
            screened.append(ScreenedRow(hit[0], e, f, float(r["val"]), hit[1], r["accn"]))
            continue  # quiet: kept in ``screened``, which the pass reports
        amended = filing_order.is_amendment(r.get("form"))
        points.setdefault(
            (e, f, amended),
            QuarterPoint(
                metric_key=REVENUE_METRIC,
                period_end=e,
                value=float(r["val"]),
                filed=f,
                accession=r["accn"],
                basis="native",
                fiscal_period=r.get("fp"),
                fiscal_year=r.get("fy"),
                amended=amended,
            ),
        )

    # (2) derived Q4 = FY(12mo) − 9moYTD(same fiscal-year start), only where no native quarter ends at the FY
    # end. Knowability = the LATER of the two filings (always the FY 10-K); provenance = the FY accession.
    native_ends = {e for (e, _f, _a) in points}
    for a in annuals:
        a_end = date.fromisoformat(a["end"])
        if a_end in native_ends:
            continue  # quiet: a native Q4 already exists, never doubled
        a_filed = date.fromisoformat(a["filed"])
        # the 9-month YTD of the SAME fiscal year (same start), knowable by the FY's filing; latest such wins
        cands = [
            y
            for y in ytd9
            if y["start"] == a["start"] and date.fromisoformat(y["filed"]) <= a_filed
        ]
        if not cands:
            continue  # quiet: SEC gives no nine-month total for the year, so no Q4 can be worked out
        y = filing_order.latest(cands)
        # ...and on the FY total's own basis (the same start date alone is not enough)
        if not _same_basis(a, y, annuals, ytd9):
            screened.append(
                ScreenedRow(
                    SCREEN_RESTATED_FY_Q4,
                    a_end,
                    a_filed,
                    float(a["val"]) - float(y["val"]),
                    float(a["val"]),
                    a["accn"],
                )
            )
            continue  # quiet: kept in ``screened``, which the pass reports
        q4_val = float(a["val"]) - float(y["val"])
        if q4_val <= 0:
            # a non-positive derived quarter is a bad pair, not real revenue — decline (no fabrication)
            if rejected_q4 is not None:
                rejected_q4.append(
                    RejectedQ4(
                        a_end, a_filed, a["accn"], a.get("form"), float(a["val"]), float(y["val"])
                    )
                )
            continue
        filed = max(a_filed, date.fromisoformat(y["filed"]))  # the later-of knowability (the 10-K)
        amended = filing_order.is_amendment(a.get("form"))
        points.setdefault(
            (a_end, filed, amended),
            QuarterPoint(
                metric_key=REVENUE_METRIC,
                period_end=a_end,
                value=q4_val,
                filed=filed,
                accession=a["accn"],
                basis="derived",
                fiscal_period="Q4",
                fiscal_year=a.get("fy"),
                amended=amended,
            ),
        )

    return sorted(points.values(), key=lambda p: (p.period_end, p.filed, p.amended)), screened


def report_rejected_q4(rejected: Iterable[RejectedQ4], skips: SkipReporter) -> None:
    """One row per annual report on ``skips``, naming each fourth quarter it could not give. A quarter two
    reports reject is the earliest one's. A year with no revenue at all is not listed."""
    first: dict[date, RejectedQ4] = {}
    for q in sorted(rejected, key=lambda q: (q.filed, q.accession)):
        if q.year_total == 0 and q.nine_months == 0:
            continue  # quiet: no revenue all year, so no fourth quarter is missing
        first.setdefault(q.period_end, q)
    by_report: dict[str, list[RejectedQ4]] = {}
    for q in sorted(first.values(), key=lambda q: q.period_end, reverse=True):
        by_report.setdefault(q.accession, []).append(q)
    for accession, quarters in by_report.items():
        skips.skip(
            REVENUE_Q4_REJECTED,
            accession,
            "; ".join(
                f"quarter ending {q.period_end}: {q.year_total:,.0f} for the year, "
                f"{q.nine_months:,.0f} for its first nine months"
                for q in quarters
            ),
            form=quarters[0].form,
            filed=quarters[0].filed,
        )


_SHARE_ROW_NEEDS = {
    "end": "period end",
    "val": "count",
    "filed": "filing date",
    "accn": "accession number",
}


def extract_share_points(
    companyfacts: dict[str, Any], skips: SkipReporter | None = None
) -> list[QuarterPoint]:
    """A companyfacts dict -> the instant points for all three ``SHARE_CONCEPTS`` (pure), each
    'native' and dated at its own filing. Rows missing end/val/filed/accn go to ``skips``; degenerate
    values are kept as-is, since the ``share_creep`` detector screens them. One point per (metric,
    end, filed), an amendment's when there is one: these series are dated by filing date alone."""
    facts = companyfacts.get("facts", {})
    points: dict[tuple[str, date, date], QuarterPoint] = {}
    for metric_key, tax, concept in SHARE_CONCEPTS:
        node = facts.get(tax, {}).get(concept)
        rows = node.get("units", {}).get("shares", []) if node else []
        for r in rows:
            if not (r.get("end") and r.get("val") is not None and r.get("filed") and r.get("accn")):
                if skips is not None:
                    lacks = [w for k, w in _SHARE_ROW_NEEDS.items() if r.get(k) in (None, "")]
                    skips.skip(
                        SHARE_ROW_UNREAD,
                        str(
                            r.get("accn")
                            or f"{concept} of {skips.company}, {r.get('end') or 'no period end'}"
                        ),
                        f"{concept} for {r.get('end') or 'no stated date'}: no {', no '.join(lacks)}",
                        form=r.get("form"),
                        filed=r.get("filed"),
                    )
                continue
            e, f = date.fromisoformat(r["end"]), date.fromisoformat(r["filed"])
            key = (metric_key, e, f)
            amended = filing_order.is_amendment(r.get("form"))
            if key in points and (points[key].amended or not amended):
                continue  # quiet: the filing date's point is already chosen
            points[key] = QuarterPoint(
                metric_key=metric_key,
                period_end=e,
                value=float(r["val"]),
                filed=f,
                accession=r["accn"],
                basis="native",
                fiscal_period=r.get("fp"),
                fiscal_year=r.get("fy"),
                unit="shares",
                amended=amended,
            )
    return sorted(points.values(), key=lambda p: (p.metric_key, p.period_end, p.filed))


# The metric whose stored value on a filing follows the CURRENT label (see the module docstring): a label
# switch can leave an old-label number on a filing the current label reports differently. The share series
# are stored per concept under their own metric_keys and never switch, so they keep plain skip-on-key.
_LABEL_FOLLOWING_METRICS = frozenset({REVENUE_METRIC})


@dataclass(frozen=True)
class HeldFiling:
    """What the store holds for one (metric_key, period_end, filed): how many versions, the value the as-of
    read picks on that filing (the latest-recorded one), and that version's id — what a re-parse names in
    ``supersedes`` (migration 0060; ``None`` only for a version planned but not yet stored)."""

    versions: int
    value: float
    latest_id: UUID | None = None


@dataclass(frozen=True)
class PlannedVersion:
    """One version ``plan_versions`` would append: the point and — for a label-switch supersession — the
    value the filing held before and the id of the version it replaces (``supersedes``, migration 0060;
    both ``None`` for a plain new filing). No stamp: ``recorded_at`` is the writer's honest transaction time
    (``append_planned``), never a property of the plan.
    """

    point: QuarterPoint
    supersedes_value: float | None = None
    supersedes: UUID | None = None


def held_versions(
    conn: psycopg.Connection, security_id: UUID, tenant_id: UUID = DEFAULT_TENANT_ID
) -> dict[tuple[str, date, date], HeldFiling]:
    """The (metric_key, period_end, filed=valid_from) filings already stored for this security, each with
    its version count, the value the read picks there and that version's id (``recorded_at, id`` order — the
    as-of pick within one filing). The idempotency map: a re-ingest skips what is held, so the append-only
    table never silently grows (count-the-table)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, metric_key, period_end, valid_from, value FROM fact_fundamentals "
            "WHERE tenant_id = %s AND security_id = %s ORDER BY recorded_at, id",
            (tenant_id, security_id),
        )
        held: dict[tuple[str, date, date], HeldFiling] = {}
        for r in cur.fetchall():
            key = (r["metric_key"], r["period_end"], r["valid_from"])
            prior = held.get(key)
            held[key] = HeldFiling((prior.versions if prior else 0) + 1, float(r["value"]), r["id"])
        return held


def fundamentals_row(
    security_id: UUID, q: QuarterPoint, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> dict[str, Any]:
    """One quarter as its ``fact_fundamentals`` column values — everything EXCEPT ``recorded_at``, which is
    the writer's transaction-time stamp (``append_planned``), never a property of the quarter."""
    return {
        "tenant_id": tenant_id,
        "security_id": security_id,
        "metric_key": q.metric_key,
        "period_end": q.period_end,
        "fiscal_period": q.fiscal_period,
        "fiscal_year": q.fiscal_year,
        "value": q.value,
        "unit": q.unit,
        "basis": q.basis,
        "accession": q.accession,
        # a revenue row names its XBRL tag (``select_revenue`` stamps ``concept``) — two tags can share one
        # accession, so the accession alone cannot say which tag's number a card cites (#6)
        "source": f"companyfacts:{q.concept}" if q.concept else "companyfacts",
        # KNOWABILITY: the PUBLIC date — the acceptance's market-time date when known, else the
        # filing date — never the period end, never today
        "valid_from": q.valid_from,
        "accepted": q.accepted,
    }


_MIN_UTC = datetime.min.replace(tzinfo=timezone.utc)


def _acceptance_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return _MIN_UTC
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def plan_versions(
    held: dict[tuple[str, date, date], HeldFiling], quarters: Iterable[QuarterPoint]
) -> tuple[list[PlannedVersion], int]:
    """Which of ``quarters`` to append over ``held`` -> (versions, skipped count). Pure.

    Points public on one day collapse to the latest filing, an amendment over its original. One
    not held is appended; a same number or a share filing is skipped. A revenue filing held with a
    different number is superseded, unless ``quarters`` reports the held number later.
    """
    held = dict(held)
    quarters = list(quarters)
    # (metric, period_end) -> every (filed, value) the incoming series reports for it
    reported: dict[tuple[str, date], list[tuple[date, float]]] = {}
    for q in quarters:
        reported.setdefault((q.metric_key, q.period_end), []).append((q.filed, q.value))
    # Collapse incoming points that land on the same public-date storage key (metric, period_end, valid_from):
    # keep the latest filing (by filed, amendment, accepted, input
    # order) and count collapsed earlier duplicates as skipped.
    by_key: dict[
        tuple[str, date, date], tuple[tuple[date, bool, datetime, int], int, QuarterPoint]
    ] = {}
    for idx, q in enumerate(quarters):
        key = (q.metric_key, q.period_end, q.valid_from)
        rank = (q.filed, q.amended, _acceptance_utc(q.accepted), idx)
        prev = by_key.get(key)
        if prev is None or rank > prev[0]:
            by_key[key] = (rank, idx, q)
    deduped = [q for _rank, _idx, q in sorted(by_key.values(), key=lambda x: x[1])]
    out: list[PlannedVersion] = []
    skipped = len(quarters) - len(deduped)
    for q in deduped:
        # the stored filing key: its PUBLIC date (``valid_from``; a stored filing keeps its stored
        # dating, ``carry_stored_acceptance``)
        key = (q.metric_key, q.period_end, q.valid_from)
        prior = held.get(key)
        if prior is None:
            out.append(PlannedVersion(q))
            held[key] = HeldFiling(1, q.value)
        elif prior.value == q.value or q.metric_key not in _LABEL_FOLLOWING_METRICS:
            skipped += 1
        elif any(
            f > q.filed and v == prior.value for f, v in reported[(q.metric_key, q.period_end)]
        ):
            skipped += (
                1  # the held number IS the current label's, filed later under it — keep its date
            )
        else:
            out.append(PlannedVersion(q, supersedes_value=prior.value, supersedes=prior.latest_id))
            held[key] = HeldFiling(prior.versions + 1, q.value)
    return out, skipped


def append_planned(
    conn: psycopg.Connection,
    security_id: UUID,
    planned: Iterable[PlannedVersion],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> int:
    """Append each planned version and return the count; the caller commits.

    ``recorded_at`` is one database-clock stamp for the batch (``db.clock.db_now``), read only when
    something is new: bookkeeping, never the history axis. Not injectable, so a writer cannot
    backdate it.
    """
    n = 0
    stamp: datetime | None = None
    for v in planned:
        if stamp is None:  # read once, and only when something is new (a no-op re-run asks nothing)
            stamp = db_now(conn)
        row = {**fundamentals_row(security_id, v.point, tenant_id=tenant_id), "recorded_at": stamp}
        if v.supersedes is not None:
            row["supersedes"] = v.supersedes  # a re-parse names the version it replaces
        append_fact(conn, "fact_fundamentals", row)
        n += 1
    return n


# --- A revenue filing dated by its SEC acceptance -------------------------------------------------
#
# A filing submitted after 17:30 ET carries the next business day's filing date, although EDGAR
# disseminated it that evening. A revenue point whose acceptance is trusted (the cached submissions
# index) is dated by the acceptance's market-time date. Share series are not re-dated. A filing
# already stored keeps its stored dating (``carry_stored_acceptance``).


def date_revenue_points(
    points: Iterable[QuarterPoint],
    listings: Mapping[str, tuple[str, str]],
    cache_dir: Path | None = None,
) -> list[QuarterPoint]:
    """PURE but for cached header reads: each REVENUE point whose accession's listed filing date is the point's
    own ``filed`` gets its trusted acceptance (``resolve_listed_filing``); every other point is unchanged. A
    derived Q4 dated by the later of two filings never matches its listing's date unless that IS its filing.
    """
    out: list[QuarterPoint] = []
    for q in points:
        if q.metric_key == REVENUE_METRIC and q.accepted is None:
            at = resolve_listed_filing(listings, q.accession, q.filed, cache_dir).at
            if at is not None:
                q = replace(q, accepted=at)
        out.append(q)
    return out


def stored_acceptance(
    conn: psycopg.Connection, security_id: UUID, tenant_id: UUID = DEFAULT_TENANT_ID
) -> dict[tuple[str, date, str], datetime | None]:
    """``{(metric_key, period_end, accession): the newest acceptance any stored version of that filing carries,
    else None}`` — every stored version, set aside or not (the writers' view, like ``held_versions``).
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT metric_key, period_end, accession, accepted FROM fact_fundamentals "
            "WHERE tenant_id = %s AND security_id = %s ORDER BY recorded_at, id",
            (tenant_id, security_id),
        )
        out: dict[tuple[str, date, str], datetime | None] = {}
        for r in cur.fetchall():
            key = (r["metric_key"], r["period_end"], r["accession"])
            if r["accepted"] is not None or key not in out:
                out[key] = r["accepted"] if r["accepted"] is not None else out.get(key)
        return out


def carry_stored_acceptance(
    points: Iterable[QuarterPoint],
    stored: Mapping[tuple[str, date, str], datetime | None],
) -> list[QuarterPoint]:
    """PURE: a point whose filing is already stored takes the stored dating (its acceptance, or ``None`` for a
    filing stored by its filing date) — so the plan compares it against the filing as stored and never appends a
    second dating of one filing. A new filing keeps what ``date_revenue_points`` resolved."""
    out: list[QuarterPoint] = []
    for q in points:
        key = (q.metric_key, q.period_end, q.accession)
        if key in stored and stored[key] != q.accepted:
            q = replace(q, accepted=stored[key])
        out.append(q)
    return out


def dated_points(
    conn: psycopg.Connection,
    security_id: UUID,
    cik: str | int | None,
    points: Iterable[QuarterPoint],
    *,
    cache_dir: Path | None,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    predecessors: Sequence[str] = (),
) -> list[QuarterPoint]:
    """``date_revenue_points`` from the cached submissions index, then ``carry_stored_acceptance``:
    the dating every fundamentals writer applies before it plans. ``predecessors`` adds each
    predecessor CIK's cached index; the current CIK's listing wins an accession both list.
    """
    listings = lineage_listings(cache_dir, [c for c in (cik, *predecessors) if c])
    dated = date_revenue_points(points, listings, cache_dir)
    return carry_stored_acceptance(dated, stored_acceptance(conn, security_id, tenant_id))


def store_quarters(
    conn: psycopg.Connection,
    security_id: UUID,
    quarters: list[QuarterPoint],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> FundamentalsResult:
    """Append the quarters ``plan_versions`` picks over what is stored; the caller commits.
    Idempotent: a re-run appends nothing."""
    planned, skipped = plan_versions(held_versions(conn, security_id, tenant_id), quarters)
    return FundamentalsResult(
        append_planned(conn, security_id, planned, tenant_id=tenant_id), skipped
    )


def _companyfacts_or_none(client: EdgarClient, cik: str) -> dict[str, Any] | None:
    """A PREDECESSOR's companyfacts, tolerating only the genuinely-absent case (an old registrant with no XBRL:
    data.sec.gov's 404, or a recurring client's ``CachedNotFound`` for it). Anything else stays fail-visible: a
    transient fault must not read as "the predecessor has no history" (the name fails this pass and is retried).
    """
    try:
        return client.get_json(companyfacts_url(cik), f"companyfacts/CIK{int(cik):010d}.json")
    except Exception as exc:  # quiet: a 404 is a predecessor with no XBRL facts; the rest raise
        if getattr(getattr(exc, "response", None), "status_code", None) == 404:
            return None
        raise


def ingest_fundamentals_for_security(
    conn: psycopg.Connection,
    sec: Security,
    *,
    client: EdgarClient,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    predecessor_clients: Mapping[str, EdgarClient] | None = None,
    skips: SkipReporter | None = None,
) -> FundamentalsResult:
    """Fetch a security's companyfacts, extract its revenue and share-count series, and store them.
    A CIK-less security contributes nothing. What the parse left out goes to ``skips``.

    Confirmed predecessor CIKs (``securities.cik_lineage``) are read too, through
    ``predecessor_clients[cik]`` or ``client``, and merged before the parse. A predecessor with no
    companyfacts (404) adds nothing; any other fetch failure fails the name."""
    if not sec.cik:
        return FundamentalsResult(0, 0)
    cf = client.get_json(
        companyfacts_url(sec.cik),
        f"companyfacts/CIK{int(sec.cik):010d}.json",
    )
    preds = cik_lineage.predecessor_ciks(conn, [sec.id]).get(sec.id, ())
    readers = predecessor_clients or {}
    merged = merge_companyfacts(
        cf, [(p, _companyfacts_or_none(readers.get(p, client), p)) for p in preds]
    )
    sel = select_revenue(merged.doc)
    if skips is not None:
        report_rejected_q4(sel.rejected_q4, skips)
    # a revenue filing is dated by its trusted acceptance (the cached submissions index; no request
    # here); a stored filing keeps its stored dating
    points = dated_points(
        conn,
        sec.id,
        sec.cik,
        sel.points + extract_share_points(merged.doc, skips),
        cache_dir=getattr(client, "cache_dir", None),
        tenant_id=tenant_id,
        predecessors=preds,
    )
    res = store_quarters(conn, sec.id, points, tenant_id=tenant_id)
    return FundamentalsResult(
        res.appended, res.skipped, screened=tuple(sel.screened), held_out=merged.held_out
    )


__all__ = [
    "REVENUE_METRIC",
    "SHARES_OUT_METRIC",
    "SHARES_OUT_COVER_METRIC",
    "SHARES_ISSUED_METRIC",
    "SHARE_CONCEPTS",
    "QuarterPoint",
    "FundamentalsResult",
    "RevenueSelection",
    "ScreenedRow",
    "RejectedQ4",
    "report_rejected_q4",
    "SCREEN_FY_IN_QUARTER",
    "SCREEN_YEAR_IN_Q4",
    "SCREEN_RESTATED_FY_Q4",
    "HeldFiling",
    "PlannedVersion",
    "select_revenue",
    "extract_revenue_quarters",
    "extract_share_points",
    "fundamentals_row",
    "held_versions",
    "plan_versions",
    "append_planned",
    "store_quarters",
    "date_revenue_points",
    "stored_acceptance",
    "carry_stored_acceptance",
    "dated_points",
    "ingest_fundamentals_for_security",
]
