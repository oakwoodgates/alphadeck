from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Grade, Kind, Role
from domain.signal import SignalEvent
from domain.thesis import Thesis
from signals import thesis_catalyst
from signals.base import SignalPointInTimeData
from signals.common import entry_signal_is_live, fired_signal, source_provenance

# A theme conviction is the weaker key — a modest conviction score, kept below an own catalyst's flip
# score so an own name out-tiebreaks a theme-armed one on conviction_score too (the is_own axis already
# orders own-above-theme; this just reinforces it). Confidence is capped at starter_confidence_cap anyway.
_THEME_SCORE = 0.45


def _liveness(fact: dict[str, Any], cfg: CallConfig) -> int:
    """The theme conviction's relevance HORIZON in days — its operator-set expiry, DECOUPLED from grade
    (like a catalyst). Runs to ``horizon_end`` when ratified with one, else the configured default.
    """
    horizon_end = fact.get("horizon_end")
    if horizon_end is not None:
        return max((horizon_end - fact["valid_from"]).days, 1)
    return cfg.theme_conviction_default_horizon_days


def strongest_live_fact(
    facts: list[dict[str, Any]], asof: date, cfg: CallConfig
) -> dict[str, Any] | None:
    """The most-recent LIVE theme conviction for a thesis (or None). Live = the event date is within its
    horizon as-of; a theme conviction expires unless re-ratified — no zombie narratives (rule 3)."""
    live = [
        f
        for f in facts
        if f["valid_from"] <= asof
        and entry_signal_is_live(f["valid_from"], _liveness(f, cfg), asof)
    ]
    if not live:
        return None
    return max(live, key=lambda f: f["valid_from"])  # the operator's latest live ratification


def detect_fact(
    pit: SignalPointInTimeData,
    thesis_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> dict[str, Any] | None:
    """The thesis's live theme conviction as-of (or None when none counts / all have expired).

    Its source is the card's catalyst list: a counting entry that names no member is the theme
    conviction (``docs/CALL_LOGIC.md``). ``fact_theme_conviction`` is not read.
    """
    entries = thesis_catalyst.counting_entries(pit.thesis_catalyst_facts(thesis_id))
    return strongest_live_fact(thesis_catalyst.whole_card_facts(entries), asof, cfg)


def _member_kinds(events: list[SignalEvent], security_id: UUID, kinds) -> list[SignalEvent]:
    return [e for e in events if e.fired and e.security_id == security_id and e.kind in kinds]


def broadcast(
    thesis: Thesis,
    member_events: list[SignalEvent],
    theme_fact: dict[str, Any] | None,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> list[SignalEvent]:
    """Pure: broadcast the theme conviction onto each ELIGIBLE basket member as a Key-1 FALLBACK event.

    Eligible: the member has a live CORE-grade confirmation and no live own-conviction event (a
    lapsed own conviction is absent from the stream, so it falls back here). Emitted at flip, with
    the theme's horizon as liveness. ``member_events`` are already live, so presence means live.
    """
    if theme_fact is None:
        return []
    liveness = _liveness(theme_fact, cfg)
    provenance = [source_provenance(theme_fact["source"], theme_fact["source_ref"])]
    events: list[SignalEvent] = []
    for member in thesis.basket:
        sec = member.security_id
        if sec is None:
            continue  # quiet: an unmatched row cannot carry a signal (a None-keyed event would pollute conv_secs)
        if _member_kinds(member_events, sec, cfg.own_conviction_kinds):
            continue  # quiet: own conviction wins (rule 5); a lapsed own is absent -> the member falls back (7)
        volume_backed = any(
            e.grade is Grade.CORE for e in _member_kinds(member_events, sec, cfg.confirmation_kinds)
        )
        if not volume_backed:
            continue  # quiet: rule 4: needs its OWN volume-backed (CORE) confirmation; momentum-only excluded
        events.append(
            fired_signal(
                detector="theme_conviction",
                security_id=sec,
                role=Role.ENTRY_TRIGGER,
                kind=Kind.THEME_CONVICTION,
                grade=Grade.FLIP,  # rule 2: capped at starter — a theme conviction never mints a core
                score=_THEME_SCORE,
                label=theme_fact["label"],
                alpha_liveness_days=liveness,
                provenance=provenance,
                asof=theme_fact["valid_from"],
            )
        )
    return events
