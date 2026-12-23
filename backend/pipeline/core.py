from __future__ import annotations

from datetime import date
from uuid import UUID

from calls.assembler import assemble_call
from domain.call import CallCard
from domain.config import DEFAULT_CONFIG, CallConfig
from domain.signal import SignalEvent
from domain.thesis import Thesis, voting_thesis
from signals import laggard, registered_detectors, split_hold, theme_conviction, thesis_catalyst
from signals.base import SignalPointInTimeData


def assemble_from_pit(
    pit: SignalPointInTimeData,
    thesis: Thesis,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> CallCard:
    """The pure pipeline core: re-derive the signal stream from a point-in-time view and assemble
    the CallCard. The one seam the live path and replay share; it takes no conn.

    Only voting members reach a detector. A split hold makes price-path triggers read only bars
    before the step and names what it withheld (docs/CALL_LOGIC.md).
    """
    if pit.asof != asof:
        raise ValueError(f"pipeline asof {asof} does not match point-in-time view {pit.asof}")

    thesis = voting_thesis(
        thesis
    )  # Context / ETFs / Bench rows never reach a detector or the assembler
    # this card's counting catalyst entries reach its detectors through its own view (a card with
    # none reads the view it was given, untouched)
    entries = thesis_catalyst.counting_entries(pit.thesis_catalyst_facts(thesis.id))
    if entries:
        pit = thesis_catalyst.ThesisCatalystView(pit, entries)
    holds = split_hold.find_holds(pit, thesis, asof)
    held_view = split_hold.HeldPriceView(pit, holds) if holds else pit
    # security -> the price-path triggers the hold WITHHELD there (every held member has a line: [] reads
    # "Price triggers on X held"); a co-member appears only when its laggard confirmation was withheld
    held: dict[UUID, list[str]] = {sid: [] for sid in holds}
    same = split_hold.identity  # WHICH trigger, not its reading (score / label)

    events: list[SignalEvent] = []
    unheld: list[SignalEvent] = []  # the stream WITHOUT the hold — only to name what was held
    for member in thesis.basket:
        if member.security_id is None:
            continue  # quiet: an unmatched row has no facts to read; the Cockpit name panel says it has no company link
        sid = member.security_id
        for detector in registered_detectors():
            event = detector(pit, sid, asof, cfg)
            if event is not None:
                unheld.append(event)
            if sid in holds and detector.price_trigger is not None:
                kept = detector(held_view, sid, asof, cfg)
                if event is not None and same(event) != same(kept):
                    # withheld: this trigger read across the step
                    held[sid].append(detector.price_trigger)
                event = kept
            if event is not None:
                events.append(event)

    # The card's theme conviction (a counting catalyst entry naming no member) supplies Key 1 as a
    # fallback, broadcast onto each eligible member as a flip-capped conviction. Runs after the
    # per-member loop because eligibility reads the member stream; it reads the held stream, so a
    # held breakout makes no member eligible.
    theme_fact = theme_conviction.detect_fact(pit, thesis.id, asof, cfg)
    events += theme_conviction.broadcast(thesis, events, theme_fact, asof, cfg)

    # Rotation, a laggard confirmation (Key 2): while a basket leader has a live breakout, a lagging
    # uptrend co-member gets a flip laggard confirmation. A price-path reader, so on a held night it
    # reads the held view and stream. A laggard it withholds is named; one whose label merely
    # changed (the basket median) is not a held trigger.
    lagging = laggard.detect(held_view, thesis, events, asof, cfg)
    if holds:
        lagging_unheld = laggard.detect(pit, thesis, unheld, asof, cfg)
        for sid in dict.fromkeys(e.security_id for e in lagging_unheld + lagging):
            mine = [e for e in lagging if e.security_id == sid]
            theirs = [e for e in lagging_unheld if e.security_id == sid]
            if {same(e) for e in theirs} - {same(e) for e in mine}:
                held.setdefault(sid, []).append(split_hold.LAGGARD_TRIGGER)
    events += lagging

    return assemble_call(
        thesis, events, asof, cfg, held=split_hold.notes(thesis, holds, held) if held else ()
    )
