"""8-K item-code corporate RISK: a risk signal emitting ``Kind.CORPORATE_RISK``, ungraded.

An 8-K whose item code is on the risk side of ``CallConfig.corporate_event_items`` fires; a policy
score at or above ``risk_block_severity`` withholds the Armed call. One event per name: the
max-severity live item is the headline, and every other live item is named in the label and rides
the provenance. Freshness is enforced here (each item's ``liveness_days`` from its filing), not by
the assembler. Succession reports never fire (``corporate_events.event_facts``).
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Kind, Role
from domain.signal import SignalEvent
from signals.base import Detector, SignalPointInTimeData
from signals.common import fired_signal, source_provenance
from signals.corporate_events import filed_date, item_label, live_policy_items
from signals.registry import register_detector

DETECTOR_NAME = "corporate_risk"


def score(
    facts: list[dict[str, Any]],
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Pure: the LIVE risk-cut 8-K items on a security -> ONE risk SignalEvent (or None), scored at
    the max-severity live item. Severity/liveness come from the item's POLICY row, never decided
    here (invariant #3). Ungated; ``detect`` holds the gate."""
    live = live_policy_items(facts, asof, cfg, Role.RISK_SIGNAL)
    if not live:
        return None
    # the headline = the max-severity live item; most recent filing breaks a severity tie, then the
    # deterministic (accession, item) tail (live/replay byte-parity).
    ordered = sorted(
        live,
        key=lambda x: (x[2].score, x[0]["valid_from"], x[0]["accession"], x[1]),
        reverse=True,
    )
    fact, item, policy = ordered[0]
    severe = policy.score >= cfg.risk_block_severity
    risk_read = (
        "severe — withholds the Armed call on timing"
        if severe
        else "counter-case input, below the timing-veto threshold"
    )
    label = (
        f"8-K Item {item} — {item_label(item)} (filed {filed_date(fact).isoformat()}, "
        f"{fact['form']}); {risk_read}"
    )  # SEC's filing date (the ``filed`` column) — the fire date is the acceptance's day (F7)
    others = ordered[1:]
    if others:
        also = ", ".join(
            f"Item {it} ({item_label(it)}, filed {filed_date(f).isoformat()})"
            for f, it, _ in others
        )
        label += f"; also live: {also}"
    # every LIVE risk item rides the provenance (the headline included) — the work shown (#6).
    provenance = [
        source_provenance(
            "8-k",
            f["accession"],
            detail={
                "item": it,
                "form": f["form"],
                "filed": filed_date(f).isoformat(),
                "index_url": f["source_ref"],
                "score": p.score,
            },
        )
        for f, it, p in ordered
    ]
    return fired_signal(
        detector=DETECTOR_NAME,
        security_id=security_id,
        role=Role.RISK_SIGNAL,
        kind=Kind.CORPORATE_RISK,
        grade=None,  # a risk is ungraded; and no dearm_grade — this is not a de-arm
        score=policy.score,
        label=label,
        alpha_liveness_days=None,  # matching dilution/insider_sell: freshness is enforced ABOVE
        provenance=provenance,
        asof=fact["valid_from"],
    )


def detect(
    pit: SignalPointInTimeData,
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Corporate-event risk off the point-in-time 8-K item tape. No-ops when
    ``cfg.corporate_risk_enabled`` is False."""
    if not cfg.corporate_risk_enabled:
        return None
    return score(pit.corporate_event_facts(security_id), security_id, asof, cfg)


def horizons(cfg: CallConfig) -> dict[str, int | None]:
    """The READ-HORIZON declaration (``signals/horizons.py``): the 8-K item tape is read UNBOUNDED
    (``None``) — the detector's own liveness/asof filters select from the full as-of tape, so no event-
    time floor may ever be applied to it."""
    return {"fact_corporate_event": None}


DETECTOR = register_detector(Detector(name=DETECTOR_NAME, detect=detect, horizons=horizons))
