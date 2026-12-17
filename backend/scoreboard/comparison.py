"""What each Scoreboard metric is compared against (``docs/SCOREBOARD.md``, "Comparison").

A metric that measures a return gets IWM's return over the same entry and exit bar dates, through
the Track Record's own calculation (``scoreboard.cells``: ``Benchmarks.ret``, ``cell_stats``),
so the two screens cannot disagree on an excess. The other metrics compare the record with itself,
and their text says against what. A cell under the shared ``MIN_N`` is marked too small;
the page hides it.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date

import psycopg

from domain.scopes import DATA_TENANT_ID
from replay.metrics import MetricResult, judged_outcomes, scored_outcomes
from replay.schema import Outcome
from scoreboard.cells import Benchmarks, CellStats, Obs, cell_stats
from scoreboard.prices import PgRealizedPrices
from securities.benchmarks import benchmark_ids

BENCHMARK = "IWM"

VS_IWM = "minus IWM over the same entry and exit dates"

# metric name -> what its number is compared against
COMPARISON: dict[str, str] = {
    "arm_timing_forward_return": VS_IWM,
    "false_arm_rate": VS_IWM,
    "withheld_arm_counterfactual": VS_IWM,
    "early_vs_armed_delta": "relative: the warm entry against the arm entry, to the same exit",
    "grade_confidence_calibration": "relative: core-grade arms against flip-grade arms",
    "name_selection_lift": "relative: the headline against the rest of its basket",
    "exit_by_vs_rollover": "relative: the exit against the window's own peak",
}

# (the name's return, entry bar date, exit bar date); a missing date has no comparison
Span = tuple[float, date | None, date | None]


def read_iwm(
    conn: psycopg.Connection, prices: PgRealizedPrices, spans: Sequence[Span]
) -> Benchmarks:
    """IWM's closes over the spans' dates through the Scoreboard's own price reader (the same as-of and
    ``known_at`` caps as the names' returns). No IWM row or no span reads as no bars."""
    days = [d for _, a, b in spans for d in (a, b) if d is not None]
    sid = benchmark_ids(conn, tenant_id=DATA_TENANT_ID).get(BENCHMARK)
    if sid is None or not days:
        return Benchmarks({})
    closes = prices.closes_between(sid, min(days), max(days))
    return Benchmarks({BENCHMARK: {d: c for d, c in closes if c > 0}})


def vs_iwm(bench: Benchmarks, spans: Iterable[Span]) -> CellStats:
    """The Track Record's cell over these spans against IWM: a span IWM has no bar for is counted in
    ``no_comparison``, never priced from a nearby day."""
    obs = [
        Obs(ret, bench.ret(BENCHMARK, a, b) if a is not None and b is not None else None)
        for ret, a, b in spans
    ]
    return cell_stats(obs, "iwm")


def metric_spans(
    eligible: Sequence[Outcome], metrics: Sequence[MetricResult], prices: PgRealizedPrices
) -> dict[str, list[Span]]:
    """Each return metric's observations as spans, over the population the metric itself scores.
    An outcome's entry bar is the scorer's: the first close on or after the arm date."""

    def outcome_span(o: Outcome) -> Span:
        entry = prices.first_close_on_or_after(o.security_id, o.arm_date) if o.arm_date else None
        return (o.forward_return, entry[0] if entry else None, o.exit_date)

    withheld = next((m for m in metrics if m.name == "withheld_arm_counterfactual"), None)
    return {
        "arm_timing_forward_return": [outcome_span(o) for o in scored_outcomes(list(eligible))],
        "false_arm_rate": [outcome_span(o) for o in judged_outcomes(list(eligible))],
        "withheld_arm_counterfactual": [
            (
                row["withheld_return"],
                _day(row.get("entry_date")),
                _day(row.get("exit_date")),
            )
            for row in (withheld.detail if withheld else [])
        ],
    }


def comparisons(
    conn: psycopg.Connection,
    prices: PgRealizedPrices,
    eligible: Sequence[Outcome],
    metrics: Sequence[MetricResult],
) -> dict[str, CellStats]:
    """Each return metric's cell against IWM, keyed by metric name."""
    spans = metric_spans(eligible, metrics, prices)
    bench = read_iwm(conn, prices, [s for group in spans.values() for s in group])
    return {name: vs_iwm(bench, group) for name, group in spans.items()}


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None
