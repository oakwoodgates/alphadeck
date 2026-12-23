from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import CatalystType, Grade, Kind, Role
from domain.signal import Provenance, SignalEvent
from signals import thesis_catalyst
from signals.base import Detector, SignalPointInTimeData
from signals.common import entry_signal_is_live, fired_signal, source_provenance
from signals.registry import register_detector

# A binding (core) catalyst reads as strong conviction; a provisional (flip) one as moderate. Inline
# STARTING calibration — detectors may carry numbers (the magic-number guard is on the assembler).
DETECTOR_NAME = "catalyst_conviction"
_CORE_SCORE = 0.9
_FLIP_SCORE = 0.5


def liveness(fact: dict[str, Any], cfg: CallConfig) -> int:
    """The catalyst's liveness in days, independent of grade: to ``horizon_end`` (the agreement
    term) when present, capped by ``cfg.catalyst_max_horizon_days`` (``None``: no cap), else
    ``cfg.catalyst_default_horizon_days``. The cap never applies to the default. Public so the
    Workbench and other readers share one live window."""
    horizon_end = fact.get("horizon_end")
    if horizon_end is not None:
        days = max((horizon_end - fact["valid_from"]).days, 1)
        cap = cfg.catalyst_max_horizon_days
        # `max(..., 1)` again on the capped value: a zero or negative cap would otherwise produce a
        # liveness no `entry_signal_is_live` window can contain, which reads as "the catalyst never
        # fired" rather than as "the cap is nonsense".
        return max(min(days, cap), 1) if cap is not None else days
    return cfg.catalyst_default_horizon_days


def score(
    facts: list[dict[str, Any]],
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Pure: the strongest live catalyst -> a conviction SignalEvent, or None. The grade comes from
    the fact (invariant #3). Pick order: core, then the later date, then a platform catalyst over a
    card's own entry. The strongest live fact of the other origin rides as a muted second source.
    """
    live: list[tuple[dict[str, Any], Grade, int]] = []
    for f in facts:
        if f["valid_from"] > asof:
            continue  # quiet: dated after the as-of, so not knowable yet
        lv = liveness(f, cfg)
        if entry_signal_is_live(f["valid_from"], lv, asof):
            live.append((f, Grade(f["grade"]), lv))
    if not live:
        return None
    # strongest conviction: core first, then the most recent, then a platform catalyst over a
    # card's own entry on a full tie
    fact, grade, lv = max(live, key=_strength)
    provenance = [_provenance(fact)]
    # the strongest live fact of the OTHER origin rides as a second, muted source
    others = [x for x in live if _is_entry(x[0]) is not _is_entry(fact)]
    if others:
        other = max(others, key=_strength)[0]
        provenance.append(
            _provenance(
                other, also_live={"also_live": True, "counted": False, "label": other["label"]}
            )
        )
    ctype = CatalystType(fact["catalyst_type"]) if fact.get("catalyst_type") else None
    return fired_signal(
        detector=DETECTOR_NAME,
        security_id=security_id,
        role=Role.ENTRY_TRIGGER,
        kind=Kind.CATALYST,
        catalyst_type=ctype,
        grade=grade,
        score=_CORE_SCORE if grade is Grade.CORE else _FLIP_SCORE,
        label=fact["label"],
        alpha_liveness_days=lv,
        provenance=provenance,
        asof=fact["valid_from"],
    )


def _is_entry(fact: dict[str, Any]) -> bool:
    """A card's own counting entry (``signals.thesis_catalyst``), not a platform company catalyst."""
    return fact["source"] == thesis_catalyst.OPERATOR_SOURCE


def _strength(x: tuple[dict[str, Any], Grade, int]) -> tuple[bool, Any, bool]:
    return (x[1] is Grade.CORE, x[0]["valid_from"], not _is_entry(x[0]))


def _provenance(fact: dict[str, Any], also_live: dict[str, Any] | None = None) -> Provenance:
    """The fact's source pointer. A platform fact's detail is empty; an entry's carries its id and
    the night it counts from (``thesis_catalyst.member_fact``)."""
    detail = fact.get(thesis_catalyst.DETAIL_KEY)
    if also_live is not None:
        detail = {**(detail or {}), **also_live}
    return source_provenance(fact["source"], fact["source_ref"], detail=detail)


def detect(
    pit: SignalPointInTimeData,
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """Catalyst conviction (warms) from the point-in-time view's catalyst facts, which include the
    card's own counting entries when the view is a ``ThesisCatalystView``.
    """
    return score(pit.catalyst_facts(security_id), security_id, asof, cfg)


def horizons(cfg: CallConfig) -> dict[str, int | None]:
    """The READ-HORIZON declaration (``signals/horizons.py``): the ratified catalyst tape is read UNBOUNDED
    (``None``) — the detector's own liveness/asof filters select from the full as-of tape, so no event-
    time floor may ever be applied to it."""
    return {"fact_catalyst": None}


DETECTOR = register_detector(Detector(name=DETECTOR_NAME, detect=detect, horizons=horizons))
