"""Where a conviction came from: a screen over reported numbers, or an actor.

One kind can come from different detectors (``Kind.CATALYST``: a ratified catalyst, an 8-K item, or
the revenue screen), so the class is read from ``Provenance.source``, a structured constant set by
the detector, never from label text, which is free and gets edited. Nothing here reads
``CallConfig``: this module classifies, and the assembler decides what to do about it.
"""

from __future__ import annotations

from domain.signal import SignalEvent

# The provenance sources that mean "a rule fired over reported numbers" rather than "someone acted" or
# "someone ratified": the XBRL fundamentals screen behind `revenue_acceleration`.
#
# Deliberately NOT here:
#   "form4"      — a named insider spent their own money    (an actor)
#   "schedule13" — a named holder crossed 5% with intent    (an actor)
#   "8-k"        — the issuer disclosed a specific event    (a disclosure, not a screen)
#   ratified fact sources ("doe_usaspending", "ratified", …) — the operator decided  (a ratification)
COMPUTED_CONVICTION_SOURCES: frozenset[str] = frozenset({"xbrl"})


def is_computed_conviction(event: SignalEvent) -> bool:
    """True when the event has provenance and EVERY source is a computed one. "Every", not "any", is
    the conservative direction: a screen corroborated by a filing is not purely computed. No
    provenance reads False.
    """
    sources = {p.source for p in event.provenance}
    return bool(sources) and sources <= COMPUTED_CONVICTION_SOURCES
