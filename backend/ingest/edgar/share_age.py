"""The age limit on a share count: an old count is shown as old, never offered as current.

A share-count candidate dated past ``ExtractorConfig.shares_max_age_days`` keeps its note and
located passage but carries no value, is ``Tier.FLAG`` and wears ``no-current-sec-count``
(``apply_age_limit``): a flag, never a silent drop. ``past_age_limit`` is the one test of the
limit. Pure: ``today`` is a parameter, never an ambient clock.
"""

from __future__ import annotations

from datetime import date

from domain.config import DEFAULT_EXTRACTOR_CONFIG, ExtractorConfig
from domain.extraction import ExtractedFact, Tier

NO_CURRENT_SEC_COUNT = "no-current-sec-count"
PAST_AGE_LIMIT = "past-age-limit"


def past_age_limit(asof: date, today: date, max_age_days: int) -> bool:
    """Is a count as of ``asof`` past the limit on ``today``? Strictly more than ``max_age_days`` days old."""
    return (today - asof).days > max_age_days


def apply_age_limit(
    fact: ExtractedFact, today: date, cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG
) -> ExtractedFact:
    """``fact`` unchanged unless it is a share-count candidate with a value whose own as-of date is past the limit;
    then the same candidate with no value, ``Tier.FLAG``, ``no-current-sec-count`` and a note that names the old
    count, its date and its age."""
    if fact.fact_type != "shares_outstanding" or fact.value is None:
        return fact
    if not past_age_limit(fact.event_date, today, cfg.shares_max_age_days):
        return fact
    age = (today - fact.event_date).days
    flags = (
        fact.flags if NO_CURRENT_SEC_COUNT in fact.flags else [*fact.flags, NO_CURRENT_SEC_COUNT]
    )
    note = (
        f"No current SEC count: the newest count read is {fact.value:,.0f} as of {fact.event_date.isoformat()}, "
        f"{age} days old, past the {cfg.shares_max_age_days}-day limit (about 18 months), so it is not offered. "
        f"{fact.note or ''}"
    ).strip()
    return fact.model_copy(update={"tier": Tier.FLAG, "value": None, "flags": flags, "note": note})


__all__ = ["NO_CURRENT_SEC_COUNT", "PAST_AGE_LIMIT", "apply_age_limit", "past_age_limit"]
