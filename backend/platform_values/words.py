"""The words a user reads about a share count or cash/burn: state labels, missing-value reasons, who set a value
(a kind, never an email) and the lines beside a value; also why a dilution overhang is not shown.

Pure: no database, no clock. It lives outside ``domain/`` because the editions fingerprint hashes ``domain/`` and
a wording change is not a rule change.
"""

from __future__ import annotations

from datetime import date

from domain.platform_values import (
    ANNUAL_COVER_SOURCE,
    FactType,
    Ratifier,
    ValueState,
    ratifier_kind,
)

SetBy = Ratifier  # "machine" | "steward" | "carried"

# Why a value is missing (the state's ``reason`` when it is ``no_value``). A reason not named here reads the plain
# "No value yet", never its slug.
NO_VALUE_WORDS: dict[str, str] = {
    "not-extracted": "No value yet: the platform has not read this company's filings yet",
    "no-annual-filing": "No value yet: no 10-K, 10-Q, 20-F or 40-F on EDGAR",
    "cover-not-located": "No value yet: the cover count could not be read",
    "no-candidate": "No value yet: the latest filing gave no value of this kind",
    "dismissed": "No value yet: the steward found no usable value in the latest filing",
    "cash-generative": "Runway does not apply: the company generated cash",
    "financials-in-exhibit": "No value yet: the statements were in an exhibit the platform did not read",
    "exhibit-ambiguous": "No value yet: the statements were in more than one exhibit",
    "statements-not-located": "No value yet: the statements were not found in the filing",
    # defensive: a decision stands but the read returns no fact
    "not-shown": "No value yet",
    # the steward withheld an old share count (``platform_values.stale``)
    "withheld": "No count shown: the company's last share count is too old to use, so the steward withheld it",
}
WITHHELD = "withheld"
NO_VALUE = "No value yet"

_STATE_LABELS: dict[tuple[str, SetBy | None], str] = {
    (ValueState.FROM_FILING.value, "machine"): "From the filing",
    (ValueState.VERIFIED.value, "steward"): "Verified by the steward",
    (ValueState.VERIFIED.value, "carried"): "Verified (carried over from V1)",
}

_WHAT: dict[FactType, str] = {"shares_outstanding": "share count", "cash_burn": "cash and burn"}
_WHAT_WAITS: dict[FactType, str] = {
    "shares_outstanding": "Market cap is not shown until the steward checks it.",
    "cash_burn": "Runway is not shown until the steward checks it.",
}


def day_words(d: date) -> str:
    """A day as a user reads it: ``Mar 31, 2026``, with no leading zero on any platform."""
    return f"{d:%b} {d.day}, {d.year}"


def set_by(ratified_by: str | None) -> SetBy:
    """Who set a stored value, as a kind (``machine``, ``steward`` or ``carried``), never the email itself."""
    return ratifier_kind(ratified_by)


def no_value_words(reason: str | None) -> str:
    """Why a value is missing, in words; an unknown or absent reason reads ``No value yet``."""
    return NO_VALUE_WORDS.get(reason, NO_VALUE) if reason else NO_VALUE


def state_label(state: ValueState | str, reason: str | None, set_by: SetBy | None) -> str:
    """The first words of a value's status line."""
    s = state.value if isinstance(state, ValueState) else str(state)
    if s == ValueState.AWAITING_STEWARD.value:
        return "Awaiting the steward"
    if s == ValueState.NO_VALUE.value:
        return no_value_words(reason)
    label = _STATE_LABELS.get((s, set_by))
    if label is not None:
        return label
    return "Verified" if s == ValueState.VERIFIED.value else "From the filing"


def annual_line(source: str | None, valid_from: date) -> str | None:
    """The line beside an annual foreign filer's cover count, which can be most of a year old. None for any other
    source."""
    if source != ANNUAL_COVER_SOURCE:
        return None
    return f"annual figure from the 20-F or 40-F cover, as of {day_words(valid_from)}"


def pending_line(event_date: date | None) -> str:
    """Beside a shown value when a newer filing's value awaits the steward. Names the filing's date, never its
    figure."""
    if event_date is None:
        return "A newer filing is awaiting the steward"
    return f"A newer filing (dated {day_words(event_date)}) is awaiting the steward"


# --- the server-written lines: the dashboards' detail lines and the scored read's market-cap notes -----------------

# who set a stored value, as a dashboard's detail line says it
FROM_FILING_LINE = "From the filing (applied automatically)"
CARRIED_LINE = "Verified (carried over from V1)"

# the scored read's market-cap notes: what is missing, never an instruction to ratify a shared value
CAP_NO_PRICE = "No price bars for this name yet; the market cap needs shares × price. The share count is on file."
CAP_NO_SHARES = "Price on file; no shared share count yet (see Shared values)."
# the steward withheld the company's share count (``platform_values.stale``)
CAP_SHARES_WITHHELD = (
    "No market cap: the company's last share count is too old to use, so the steward withheld it."
)
# runway for a company it means nothing for (``securities.business_type.runway_applies``); plain and quiet, never a
# warning
RUNWAY_NOT_APPLICABLE = (
    "Runway does not apply to this kind of company (a bank, insurer, broker, exchange, asset manager, lender or "
    "fund trust): its cash moves with customer money, loans or fund flows, not with spending."
)
CAP_ADS_UNREAD = (
    "This name trades as an ADR; the ordinary-shares-per-ADS ratio could not be read from its filing, so the cap "
    "is withheld rather than guessed at 1:1. The steward sets the ratio."
)

# why no convert overhang is shown, keyed by ``signals.dilution_clock.OverhangStatus``; "no data" is never "no overhang"
DILUTION_READ_WORDS: dict[str, str] = {
    "no_data": (
        "No dilution data: no convertible-note terms are on file for this company, so its overhang is unknown, "
        "not zero."
    ),
    "none_live": "No live convertible notes: every note on file has matured.",
    "unmeasured": (
        "Overhang not measured: live convertible notes are on file, but no share count or conversion figure to "
        "measure them against."
    ),
}


def set_by_line(kind: SetBy, on: date | None = None) -> str:
    """A dashboard row's line naming who set a stored value, never an email. ``on`` is the day the steward set it,
    when known."""
    if kind == "steward":
        return f"Verified by the steward on {day_words(on)}" if on else "Verified by the steward"
    if kind == "carried":
        return CARRIED_LINE
    return FROM_FILING_LINE


def awaiting_line(fact_type: FactType, event_date: date | None) -> str:
    """For a value awaiting the steward with nothing shown: what waits and which meter is blank. Never the
    figure."""
    when = f" dated {day_words(event_date)}" if event_date is not None else ""
    return (
        f"The steward has not checked the {_WHAT[fact_type]} read from the filing{when}. "
        f"{_WHAT_WAITS[fact_type]}"
    )


__all__ = [
    "ANNUAL_COVER_SOURCE",
    "CAP_ADS_UNREAD",
    "CAP_NO_PRICE",
    "CAP_NO_SHARES",
    "CAP_SHARES_WITHHELD",
    "CARRIED_LINE",
    "DILUTION_READ_WORDS",
    "FROM_FILING_LINE",
    "NO_VALUE",
    "NO_VALUE_WORDS",
    "RUNWAY_NOT_APPLICABLE",
    "SetBy",
    "WITHHELD",
    "annual_line",
    "awaiting_line",
    "day_words",
    "no_value_words",
    "pending_line",
    "set_by",
    "set_by_line",
    "state_label",
]
