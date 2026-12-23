"""Dilution risk signal: the convertible-note overhang, computed once here (invariant #8).

A RISK signal, never an entry trigger: it feeds the counter-case and a confidence haircut, and a
severe overhang withholds the Armed call on timing, never the thesis. Reads parsed convert terms
from ``fact_dilution``; the score scales with the gross overhang against
``cfg.dilution_overhang_severe_pct``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Literal
from uuid import UUID

from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Kind, Role
from domain.signal import SignalEvent
from ingest.edgar.converts import ConvertTerms
from signals.base import Detector, SignalPointInTimeData
from signals.common import fired_signal, source_provenance
from signals.registry import register_detector

DETECTOR_NAME = "dilution_clock"


def _live_converts(
    facts: list[dict[str, Any]], asof: date
) -> tuple[list[tuple[ConvertTerms, str]], float] | None:
    """The live (unmatured) convert terms with their accessions, plus the shares basis, or ``None``
    when there are no live converts or no shares. The basis is the latest non-empty one by effective
    date (accession breaks ties); terms come in that same order so live and replay output match.
    """
    parsed: list[tuple[date, str, ConvertTerms, float | None]] = []
    for f in facts:
        if f.get("instrument_kind") != "convertible_notes":
            continue  # quiet: not a convertible note, the only instrument this overhang counts
        vf = f.get("valid_from")
        if vf is not None and vf > asof:
            continue  # quiet: filed after the as-of, so not knowable yet
        t = ConvertTerms.model_validate(f["terms"])
        if t.maturity_date < asof:  # already matured -> no overhang
            continue  # quiet: already matured -> no overhang
        accession = f["accession"]
        effective_date = vf or t.issued_date or date.min
        raw_shares = f.get("shares_outstanding")
        shares = float(raw_shares) if raw_shares else None
        parsed.append((effective_date, accession, t, shares))
    if not parsed:
        return None
    parsed.sort(key=lambda row: (row[0], row[1]))
    shares_out = next((row[3] for row in reversed(parsed) if row[3] is not None), None)
    if shares_out is None:
        return None
    terms = [(t, accession) for _, accession, t, _ in parsed]
    return terms, shares_out


def _pct(terms: list[tuple[ConvertTerms, str]], shares_out: float) -> float | None:
    """The gross convert overhang as a % of shares outstanding (as-converted share count / shares)."""
    conv_shares = sum(t.principal_total_usd / 1000.0 * t.conversion_rate for t, _ in terms)
    if conv_shares <= 0:
        return None
    return 100.0 * conv_shares / shares_out


OverhangStatus = Literal["measured", "no_data", "none_live", "unmeasured"]


@dataclass(frozen=True)
class OverhangRead:
    """The overhang read every display shares: ``pct`` only when ``measured``. ``no_data`` = no
    convertible-note row on file as of the night (unknown, not zero); ``none_live`` = every note on
    file has matured; ``unmeasured`` = live notes on file with no share basis or conversion figure.
    """

    status: OverhangStatus
    pct: float | None = None


def overhang_read(facts: list[dict[str, Any]], asof: date) -> OverhangRead:
    """The raw convert overhang with why it is missing, the one source shared by the risk veto and
    every dilution display (invariant #8); never backed out of the clamped risk score."""
    on_file = [
        f
        for f in facts
        if f.get("instrument_kind") == "convertible_notes"
        and (f.get("valid_from") is None or f["valid_from"] <= asof)
    ]
    if not on_file:
        return OverhangRead("no_data")
    live = _live_converts(on_file, asof)
    if live is None:
        any_live = any(
            ConvertTerms.model_validate(f["terms"]).maturity_date >= asof for f in on_file
        )
        return OverhangRead("unmeasured" if any_live else "none_live")
    pct = _pct(*live)
    return OverhangRead("unmeasured") if pct is None else OverhangRead("measured", pct)


def overhang_pct(facts: list[dict[str, Any]], asof: date) -> float | None:
    """The raw convert-overhang % (``overhang_read``'s figure); ``None`` when it is not measured,
    never a fake zero."""
    return overhang_read(facts, asof).pct


def score(
    facts: list[dict[str, Any]],
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Pure: score a security's OUTSTANDING convertible-note overhang into a dilution RISK signal."""
    live = _live_converts(facts, asof)
    if live is None:
        return None
    terms, shares_out = live
    pct = _pct(terms, shares_out)
    if pct is None:
        return None

    # Scale against the dedicated dilution severity dial, not the veto threshold, so retuning the
    # veto dial does not rescale this score; a severe overhang scores cfg.dilution_severe_score.
    severity = min(pct / cfg.dilution_overhang_severe_pct, 1.0) * cfg.dilution_severe_score
    signal_score = round(min(severity, 0.95), 4)
    risk_read = (
        "severe overhang — withholds the Armed call on timing"
        if signal_score >= cfg.risk_block_severity
        else "structural overhang, below the Armed-call timing-veto threshold"
    )
    total_principal = sum(t.principal_total_usd for t, _ in terms)
    capped = any(t.capped_call_cost_usd is not None for t, _ in terms)
    cap_price = next((t.cap_price_usd for t, _ in reversed(terms) if t.cap_price_usd), None)
    coupon_zero = all(t.coupon_pct == 0.0 for t, _ in terms)
    due_year = min(t.maturity_date.year for t, _ in terms)
    issued = [t.issued_date for t, _ in terms if t.issued_date]

    offset = f", offset by a capped call (cap ~${cap_price:,.2f})" if capped and cap_price else ""
    label = (
        f"~${total_principal / 1e6:,.1f}M {'zero-coupon ' if coupon_zero else ''}convertible notes "
        f"due {due_year} — ~{pct:.1f}% potential share dilution{offset}; {risk_read}"
    )
    return fired_signal(
        detector=DETECTOR_NAME,
        security_id=security_id,
        role=Role.RISK_SIGNAL,
        kind=Kind.DILUTION_RISK,
        score=signal_score,
        label=label,
        provenance=[
            source_provenance(
                "8-k",
                acc,
                detail={
                    "principal_usd": t.principal_total_usd,
                    "conversion_rate": t.conversion_rate,
                    "cap_price_usd": t.cap_price_usd,
                    "shares_outstanding": shares_out,
                },
            )
            for t, acc in terms
        ],
        asof=max(issued) if issued else asof,
    )


def detect(
    pit: SignalPointInTimeData,
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Risk signal — convertible-note dilution overhang. Reads fact_dilution via point-in-time view."""
    return score(pit.dilution_facts(security_id), security_id, asof, cfg)


def horizons(cfg: CallConfig) -> dict[str, int | None]:
    """The READ-HORIZON declaration (``signals/horizons.py``): the convert-terms tape is read UNBOUNDED
    (``None``) — the detector's own liveness/asof filters select from the full as-of tape, so no event-
    time floor may ever be applied to it."""
    return {"fact_dilution": None}


DETECTOR = register_detector(Detector(name=DETECTOR_NAME, detect=detect, horizons=horizons))
