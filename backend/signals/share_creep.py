"""Share-count creep: the slow at-the-market dilution risk signal.

ATM sales file no per-sale 8-K, so the drip shows only as shares outstanding rising each quarter.
An ungraded ``DILUTION_RISK`` fires when every step in the trailing window is positive and below
``share_creep_pair_ceiling_pct`` and the cumulative rise clears the floor. The series is the first
concept in ``_CONCEPT_LADDER`` with a fresh consecutive chain. Dated at the newest point's first
knowability. ``detect`` is gated by ``share_creep_enabled``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from db.bitemporal import KNOWABLE_FROM, KNOWABLE_SOURCE
from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Kind, Role
from domain.signal import SignalEvent
from signals.base import Detector, SignalPointInTimeData
from signals.common import entry_signal_is_live, fired_signal, source_provenance
from signals.registry import register_detector

DETECTOR_NAME = "share_creep"

# The fact_fundamentals metric_keys the ingest writes (ingest.fundamentals.SHARES_*_METRIC) — kept
# literals here so the pure detector needs no ingest import (the _REVENUE_METRIC convention), in the
# LADDER order the availability walk tries them.
_CONCEPT_LADDER: tuple[str, ...] = (
    "shares_out_xbrl",
    "shares_out_cover_xbrl",
    "shares_issued_xbrl",
)
_CONCEPT_LABELS: dict[str, str] = {
    "shares_out_xbrl": "balance-sheet series",
    "shares_out_cover_xbrl": "cover-page series",
    "shares_issued_xbrl": "issued-shares series",
}

# Consecutive-quarter matching windows (period_end proximity) — the SAME rationale as
# revenue_acceleration's: ~1 quarter apart within tolerance; a wider gap is NOT a consecutive quarter
# (the chain declines across a hole rather than comparing non-adjacent periods — honest, #9). The
# walk skips sub-quarter extras (irregular dei cover dates), mirroring ``_prior_quarter``.
_QUARTER_MIN_GAP_DAYS = 60
_QUARTER_MAX_GAP_DAYS = 130


@dataclass(frozen=True)
class _P:
    """One as-of share-count instant. ``filed`` is the count's first knowability (the freshness
    anchor) and ``accession`` the filing that first made it knowable, so a comparative re-reported
    unchanged cannot keep a gone-dark series looking fresh."""

    period_end: date
    value: float
    filed: date
    accession: str


def _points(rows: list[dict[str, Any]], metric_key: str) -> list[_P]:
    """The share-count points for one concept, sorted by period_end. Rows of other keys, missing
    value or period_end, or a non-positive count are skipped. The first-knowability keys are read
    strictly, never falling back to ``valid_from``."""
    out: list[_P] = []
    for r in rows:
        if r.get("metric_key") != metric_key:
            continue  # quiet: another concept or metric, read on its own turn
        val, pe = r.get("value"), r.get("period_end")
        if val is None or pe is None:
            continue  # quiet: cannot happen, the table requires both columns
        v = float(val)
        if v <= 0:
            continue  # quiet: zero or less is not a share count
        out.append(
            _P(
                period_end=pe,
                value=v,
                filed=r[KNOWABLE_FROM],
                accession=r[KNOWABLE_SOURCE] or "",
            )
        )
    out.sort(key=lambda p: p.period_end)
    return out


def _prior_point(points: list[_P], e: date) -> _P | None:
    """The immediately-preceding CONSECUTIVE quarterly point before period_end ``e`` (gap within one
    quarter, latest such wins) — revenue_acceleration's ``_prior_quarter`` shape, so sub-quarter
    extras (irregular dei covers) are skipped and a genuine hole declines the chain."""
    best: _P | None = None
    for p in points:
        d = (e - p.period_end).days
        if _QUARTER_MIN_GAP_DAYS <= d <= _QUARTER_MAX_GAP_DAYS and (
            best is None or p.period_end > best.period_end
        ):
            best = p
    return best


def _trailing_chain(points: list[_P], n_pairs: int) -> list[_P] | None:
    """The trailing chain of ``n_pairs`` consecutive QoQ pairs ENDING at the newest point (creep is
    about NOW), or None when the cadence breaks — ascending ``n_pairs + 1`` points."""
    if not points:
        return None
    chain = [points[-1]]
    while len(chain) < n_pairs + 1:
        prev = _prior_point(points, chain[0].period_end)
        if prev is None:
            return None
        chain.insert(0, prev)
    return chain


def score(
    rows: list[dict[str, Any]],
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Pure: the as-of fundamentals rows -> ONE share-creep RISK SignalEvent (or None).

    The ladder walk gates only on availability (a fresh consecutive chain); the verdict then runs on
    that one series, never shopping another concept. Ungated by ``share_creep_enabled``."""
    chain: list[_P] | None = None
    metric_key = ""
    for key in _CONCEPT_LADDER:
        candidate = _trailing_chain(_points(rows, key), cfg.share_creep_window_quarters)
        if candidate is None:
            continue  # quiet: no unbroken run of quarters in this concept; the next is tried
        if not entry_signal_is_live(candidate[-1].filed, cfg.share_creep_liveness_days, asof):
            continue  # quiet: the series has gone dark: a stale concept asserts nothing about today
        chain, metric_key = candidate, key
        break
    if chain is None:
        return None

    pair_pcts = [(b.value / a.value - 1.0) * 100.0 for a, b in zip(chain, chain[1:])]
    if any(p >= cfg.share_creep_pair_ceiling_pct for p in pair_pcts):
        return None  # a split / recap / XBRL scale artifact — a structural event, not ATM creep
    if any(p <= 0.0 for p in pair_pcts):
        return None  # not a persistent drip: a flat or shrinking quarter breaks the run
    cum_pct = (chain[-1].value / chain[0].value - 1.0) * 100.0
    if cum_pct < cfg.share_creep_cum_min_pct:
        return None
    max_pct = max(pair_pcts)

    risk_read = (
        "severe — withholds the Armed call on timing"
        if cfg.share_creep_score >= cfg.risk_block_severity
        else "counter-case input, below the timing-veto threshold"
    )
    n = len(chain) - 1
    label = (
        f"Share count creeping — +{cum_pct:.1f}% over {n} quarters "
        f"({chain[0].value:,.0f} → {chain[-1].value:,.0f} by {chain[-1].period_end}, "
        f"{_CONCEPT_LABELS[metric_key]}); largest single-quarter step +{max_pct:.1f}% — the "
        f"quiet-issuance (ATM-style) dilution shape; {risk_read}"
    )
    provenance = []
    for i, p in enumerate(chain):
        detail: dict[str, Any] = {
            "metric": metric_key,
            "period_end": str(p.period_end),
            "shares": p.value,
            "filed": p.filed.isoformat(),
        }
        if i == len(chain) - 1:  # the anchor carries the computation summary — the work shown (#6)
            detail.update(
                {
                    "cum_pct": round(cum_pct, 4),
                    "max_pair_pct": round(max_pct, 4),
                    "window_quarters": n,
                }
            )
        provenance.append(source_provenance("xbrl", p.accession, detail=detail))
    return fired_signal(
        detector=DETECTOR_NAME,
        security_id=security_id,
        role=Role.RISK_SIGNAL,
        kind=Kind.DILUTION_RISK,
        grade=None,  # a risk is ungraded; and no dearm_grade — this is not a de-arm
        score=cfg.share_creep_score,
        label=label,
        alpha_liveness_days=None,  # matching dilution/insider_sell: freshness is enforced ABOVE
        provenance=provenance,
        asof=chain[-1].filed,
    )


def detect(
    pit: SignalPointInTimeData,
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Risk signal — quarterly share-count creep (ATM detection). Reads ``fact_fundamentals`` via the
    point-in-time view. Returns ``None`` when ``cfg.share_creep_enabled`` is off."""
    if not cfg.share_creep_enabled:
        return None
    return score(pit.fundamentals_facts(security_id), security_id, asof, cfg)


def horizons(cfg: CallConfig) -> dict[str, int | None]:
    """The READ-HORIZON declaration (``signals/horizons.py``): the quarterly XBRL shares series is read UNBOUNDED
    (``None``) — the detector's own liveness/asof filters select from the full as-of tape, so no event-
    time floor may ever be applied to it."""
    return {"fact_fundamentals": None}


DETECTOR = register_detector(Detector(name=DETECTOR_NAME, detect=detect, horizons=horizons))
