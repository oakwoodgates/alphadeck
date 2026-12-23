"""The one reader of a listed filing date that reports what it cannot read.

A handler that needs a filing's date and drops the filing without one calls ``filed_or_report`` instead of
catching the parse error itself, so no filing leaves without a row on the tally. Pure.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from skips.kinds import FILING_DATE_UNREADABLE
from skips.tally import SkipReporter


def iso_day(value: object) -> date | None:
    """``value`` as a date when it is exactly an ISO date string, else ``None`` (blank, absent, malformed)."""
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None  # quiet: filed_or_report reports it


def filed_or_report(
    value: object,
    skips: SkipReporter | None,
    *,
    accession: object,
    form: object,
    kind: str = FILING_DATE_UNREADABLE,
    source: str = "SEC's filing list",
    parse: Callable[..., date | None] = iso_day,
) -> date | None:
    """The filing date ``value``, or ``None`` after reporting the filing to ``skips`` under ``kind``.
    ``source`` names the list the date came from. ``skips=None`` reports nothing: the caller has no tally
    and another reader of the same list reports the row."""
    filed = parse(value)
    if filed is None and skips is not None:
        said = f"the date reads {str(value)!r}" if value not in (None, "") else "the date is blank"
        form_ = str(form or "") or None
        skips.skip(
            kind,
            str(accession or "") or f"no accession: {form_ or 'filing'} of {skips.company}",
            f"{source} gives no readable filing date: {said}",
            form=form_,
        )
    return filed
