"""EDGAR 8-K-family form types: the 8-K tape's stored set and its succession subset.

The ingest stores every form in ``CORPORATE_EVENT_FORMS`` on the ``fact_corporate_event`` tape
(invariant 9); the event detectors skip every row whose form is in ``SUCCESSION_8K_FORMS``. A
successor issuer's first report carries ordinary 8-K item codes that describe the reorganization
itself, so read as ordinary events they would fire risk. The cut is by form, never by item. No I/O:
importable from every layer.
"""

from __future__ import annotations

# The ordinary current report and its amendment: the forms the event detectors read.
ORDINARY_8K_FORMS: frozenset[str] = frozenset({"8-K", "8-K/A"})

# The SUCCESSOR's first reports. 8-K12B = succession to a 12(b) (exchange-listed) registrant; 8-K12G3 =
# succession under Rule 12g-3 for a 12(g) registrant; 8-K15D5 = succession to a 15(d) reporting obligation
# (Rule 15d-5). Amendments ride along. STORED on the tape, SKIPPED by every event detector.
SUCCESSION_8K_FORMS: frozenset[str] = frozenset(
    {"8-K12B", "8-K12B/A", "8-K12G3", "8-K12G3/A", "8-K15D5", "8-K15D5/A"}
)

# Every form the 8-K item-code tape (``fact_corporate_event``) stores.
CORPORATE_EVENT_FORMS: frozenset[str] = ORDINARY_8K_FORMS | SUCCESSION_8K_FORMS


def is_succession_8k(form: str | None) -> bool:
    """True for a successor issuer's report (``SUCCESSION_8K_FORMS``) — a row the event detectors skip.
    ``None`` / an unknown string is NOT a succession report (it reads as an ordinary row; the stored
    ``form`` column is NOT NULL, so ``None`` only reaches here from a hand-built dict)."""
    return form in SUCCESSION_8K_FORMS
