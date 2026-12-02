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
    """The catalyst's relevance HORIZON in days — DECOUPLED from grade (unlike insider). When the
    structured record carries an agreement term (``horizon_end``, e.g. a DOE OTA's period of
    performance), liveness runs to that term, optionally CAPPED; otherwise the configured default. So a
    provisional (flip) but long-horizon catalyst stays live for its term, while grade still sets entry
    size.

    **The cap (`cfg.catalyst_max_horizon_days`, A2) applies to the PUBLISHED branch only, and `None` —
    the default — means no cap, which is byte-identically today.** An agreement's term is a fact about
    the agreement; how long the EDGE survives is a policy question about this platform, and the two are
    not the same number. A DOE OTA running to 2029 buys a 1,140-day signal-validity window off one
    event (counted from the date the award was recorded, 2026-05-18, which is the fact's
    ``valid_from``), and nothing before this dial could ask whether that is too long. It is deliberately NOT
    applied to `catalyst_default_horizon_days`: that fallback answers "we do not know this agreement's
    term", the cap answers "we do not believe the edge outlives N days", and each has its own dial so a
    sweep of either stays interpretable.

    Public so the Workbench catalyst-density meter reuses the SAME live-window the back half uses (one
    source of liveness — a name's catalyst is 'live' in the same sense for both)."""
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
    """Pure: the strongest LIVE catalyst on a security -> a Key-1 conviction SignalEvent (or None).

    A catalyst is a deterministic / operator-ratified, verifiable commitment (the theme analog of an
    insider buy). Its grade — core (binding: PPA / operating license / loan guarantee) vs flip
    (provisional: MOU / LOI / selection / attention) — is carried on the FACT, never decided here
    (invariant #3), and sets entry SIZE. Liveness is the catalyst's relevance HORIZON (the agreement
    term), DECOUPLED from grade (docs/DETECTORS.md, catalyst_conviction). The fire date is the
    event date; it stays live to its horizon, re-derived from the facts on every read. Arming still
    needs a co-located confirmation (a fresh breakout), so a still-on-the-books catalyst arms nothing
    on its own.

    **V2 W6c (``docs/CALL_LOGIC.md`` §3c).** ``facts`` may also hold a card's own counting entries naming this
    security (``signals.thesis_catalyst.ThesisCatalystView``, source ``thesis_catalyst``): they compete with the
    platform's catalysts under the same key, core over flip, then the later night, and on a full tie the
    platform's wins (N6 (a)). The strongest live fact of the OTHER origin, when there is one, rides as a second
    source marked ``also_live`` / not ``counted`` (N7 (a)); it never changes the score, grade, liveness, label or
    fire date. With platform facts only the event is exactly what it was before W6c.
    """
    live: list[tuple[dict[str, Any], Grade, int]] = []
    for f in facts:
        if f["valid_from"] > asof:
            continue
        lv = liveness(f, cfg)
        if entry_signal_is_live(f["valid_from"], lv, asof):
            live.append((f, Grade(f["grade"]), lv))
    if not live:
        return None
    # strongest conviction: prefer a binding (core) catalyst, then the most recent, then (V2 W6c, N6 (a)) a
    # platform catalyst over a card's own entry on a full tie. Platform-only input: the third element is constant,
    # so the pick is the fact it always was.
    fact, grade, lv = max(live, key=_strength)
    provenance = [_provenance(fact)]
    # R8 / N7 (a): the strongest live fact of the OTHER origin rides as a second, muted source; it changes nothing
    # else (score, grade, liveness, label and fire date are the winner's). Platform-only: never present.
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
    """A card's own counting entry (V2 W6c, ``signals.thesis_catalyst``), not a platform company catalyst."""
    return fact["source"] == thesis_catalyst.OPERATOR_SOURCE


def _strength(x: tuple[dict[str, Any], Grade, int]) -> tuple[bool, Any, bool]:
    return (x[1] is Grade.CORE, x[0]["valid_from"], not _is_entry(x[0]))


def _provenance(fact: dict[str, Any], also_live: dict[str, Any] | None = None) -> Provenance:
    """The fact's source pointer. A platform fact's detail is empty, exactly as before W6c; an entry's carries its
    id and the night it counts from (``thesis_catalyst.member_fact``)."""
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
    """Key 1 — catalyst conviction (warms) for theme/catalyst theses. Reads ratified/parsed catalyst
    facts via the point-in-time view (since V2 W6c also the card's own counting entries naming this security, when
    the seam handed it the card's ``ThesisCatalystView``); arming still needs a co-located confirmation (the
    breakout).
    """
    return score(pit.catalyst_facts(security_id), security_id, asof, cfg)


def horizons(cfg: CallConfig) -> dict[str, int | None]:
    """The READ-HORIZON declaration (``signals/horizons.py``): the ratified catalyst tape is read UNBOUNDED
    (``None``) — the detector's own liveness/asof filters select from the full as-of tape, so no event-
    time floor may ever be applied to it."""
    return {"fact_catalyst": None}


DETECTOR = register_detector(Detector(name=DETECTOR_NAME, detect=detect, horizons=horizons))
