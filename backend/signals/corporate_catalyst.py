"""8-K item-code catalyst trigger: an ENTRY conviction emitting ``Kind.CATALYST``.

An 8-K whose item code is on the trigger side of ``CallConfig.corporate_event_items`` fires; the
SEC's item taxonomy is the classification (invariant #3). Grade, type, score and liveness come from
the policy map, applied on read so a retune needs no data repair. The strongest live item fires;
every other live trigger item rides the provenance. ``detect`` is gated on
``cfg.corporate_catalyst_enabled`` (default False); ``score`` is ungated.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Grade, Kind, Role
from domain.signal import SignalEvent
from signals.base import Detector, SignalPointInTimeData
from signals.common import fired_signal, source_provenance
from signals.corporate_events import filed_date, item_label, live_policy_items
from signals.registry import register_detector

DETECTOR_NAME = "corporate_catalyst"


def score(
    facts: list[dict[str, Any]],
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Pure: the strongest LIVE trigger-cut 8-K item on a security -> a Key-1 conviction
    SignalEvent (or None). Grade/type/score/liveness come from the item's POLICY row, never decided
    here (invariant #3). Ungated; ``detect`` holds the gate."""
    live = live_policy_items(facts, asof, cfg, Role.ENTRY_TRIGGER)
    if not live:
        return None
    # strongest conviction: prefer a CORE-graded item, then the most recent filing; the
    # (accession, item) tail makes a same-day tie deterministic (live/replay byte-parity).
    fact, item, policy = max(
        live, key=lambda x: (x[2].grade is Grade.CORE, x[0]["valid_from"], x[0]["accession"], x[1])
    )
    label = (
        f"8-K Item {item} — {item_label(item)} (filed {filed_date(fact).isoformat()}, "
        f"{fact['form']})"
    )  # SEC's filing date (the ``filed`` column) — the fire date is the acceptance's day (F7)
    # every LIVE trigger item rides the provenance (one ref per (filing, item), the firing one
    # included) — the work shown beside the call (#6), nothing surfaced is hidden.
    provenance = [
        source_provenance(
            "8-k",
            f["accession"],
            detail={
                "item": it,
                "form": f["form"],
                "filed": filed_date(f).isoformat(),
                "index_url": f["source_ref"],
            },
        )
        for f, it, _ in sorted(live, key=lambda x: (x[0]["valid_from"], x[0]["accession"], x[1]))
    ]
    return fired_signal(
        detector=DETECTOR_NAME,
        security_id=security_id,
        role=Role.ENTRY_TRIGGER,
        kind=Kind.CATALYST,
        catalyst_type=policy.catalyst_type,
        grade=policy.grade,
        score=policy.score,
        label=label,
        alpha_liveness_days=policy.liveness_days,
        provenance=provenance,
        asof=fact["valid_from"],
    )


def detect(
    pit: SignalPointInTimeData,
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Corporate-event catalyst conviction off the point-in-time 8-K item tape. No-ops unless
    ``cfg.corporate_catalyst_enabled``."""
    if not cfg.corporate_catalyst_enabled:
        return None
    return score(pit.corporate_event_facts(security_id), security_id, asof, cfg)


def horizons(cfg: CallConfig) -> dict[str, int | None]:
    """The READ-HORIZON declaration (``signals/horizons.py``): the 8-K item tape is read UNBOUNDED
    (``None``) — the detector's own liveness/asof filters select from the full as-of tape, so no event-
    time floor may ever be applied to it."""
    return {"fact_corporate_event": None}


DETECTOR = register_detector(Detector(name=DETECTOR_NAME, detect=detect, horizons=horizons))
