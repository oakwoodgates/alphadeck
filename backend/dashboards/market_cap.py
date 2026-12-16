"""The shared approximate-market-cap cell the dashboards read (``docs/DASHBOARDS.md`` rule 7):
``cap_cell`` and the share-count picks behind it. The cap rule itself lives in
``platform_values/market_cap.py``, re-exported here; the bands live in ``domain/market_cap.py``.
Approximate cap = the latest close times the latest share count, on the same split scale. The share
count is the Workbench count, else a recent 10-Q cover count (``cover_shares``); ``shares_at_event``
uses only counts public before an event. A cap tier is never a call input (invariant #4).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal, NamedTuple

from domain import ads
from domain.market_time import EDGAR_OPEN, edgar_night, market_tz
from domain.platform_values import pick_current
from domain.splits import ListedSplit

# THE cap rule and its pieces live in ``platform_values.market_cap`` (shared with the steward's queue, which may not
# import a dashboard); re-exported here, so every dashboard keeps importing them from this module
from platform_values.market_cap import (  # noqa: F401 - re-exports
    LIVE_CAP_PRICE_DAYS,
    CapCell,
    Gap,
    cap_of,
    day_of,
    float_of,
    live_caps,
    workbench_shares,
)
from signals.display.base import DisplayMetric, DisplaySignal


@dataclass(frozen=True)
class CompanyReads:
    """One company's raw readings, as the router's heavy read produced them. ``flag`` = why its price readings are
    withheld (``baskets.price_flags``); when set the price-derived fields are left ``None`` (never read).
    """

    flag: str | None = None
    # the steward withheld the share count (``workbench_shares``): ``shares`` is then None and the cap blank
    shares_withheld: bool = False
    close: tuple[date, float] | None = None  # the latest bar: (date, close)
    shares: Mapping[str, Any] | None = (
        None  # the latest shares fact: shares, valid_from, ads_ratio(_status)
    )
    splits: tuple[ListedSplit, ...] = ()
    revenue: tuple[
        Mapping[str, Any], ...
    ] = ()  # metric_key == "revenue" rows: period_end, value, valid_from
    cash_burn: Mapping[str, Any] | None = None  # the latest cash/burn fact
    dilution: tuple[Mapping[str, Any], ...] = ()  # fact_dilution rows (the clock's own input)
    mix: tuple[Mapping[str, Any], ...] = ()  # revenue-mix facts
    range_52w: DisplaySignal | None = None
    sma: DisplaySignal | None = None
    rvol: DisplaySignal | None = None
    volume: DisplaySignal | None = None
    returns: DisplaySignal | None = None
    insider: DisplaySignal | None = None


def metric_of(sig: DisplaySignal | None, key: str) -> DisplayMetric | None:
    """The named metric of a display member's output, or ``None``."""
    if sig is None:
        return None
    return next((m for m in sig.metrics if m.key == key), None)


def cap_cell(reads: CompanyReads) -> CapCell:
    """The approximate market cap of a dashboard's readings: THE one rule, ``platform_values.market_cap.cap_of``
    (a flagged price history, a withheld count, no price, no shares, an unread ADS ratio, an unsettled basis or a
    cap that is not positive leaves it blank, with its ``Gap``)."""
    return cap_of(
        flag=reads.flag,
        shares_withheld=reads.shares_withheld,
        close=reads.close,
        shares=reads.shares,
        splits=reads.splits,
    )


# --- which share count: the Workbench's, else the filing cover's ------------------------------------------------

# the metric_key the nightly stores the cover-page share count under (``ingest.fundamentals``), and the fiscal
# periods that make a company a 10-Q filer ("Q1" / "Q2" / "Q3"; a 10-K's cover reads "FY")
COVER_METRIC = "shares_out_cover_xbrl"
QUARTERLY: frozenset[str] = frozenset({"Q1", "Q2", "Q3"})
# the cover count stands in only when it was filed within this many calendar days on or before the
# AS-OF (a company that stopped tagging the dei cover count keeps its last, old value), and only
# when it is at least this many shares (a few tag a placeholder of 1)
COVER_MAX_AGE_DAYS = 200
COVER_MIN_SHARES = 10_000

CapSource = Literal["workbench", "cover"]


class CoverPick(NamedTuple):
    """The cover-page stand-in: the share count (shaped like a ``fact_shares_outstanding`` row, so ``cap_cell``
    scales it by the same rule), or ``None`` with, when a cover count exists but was refused, the reason.
    """

    shares: dict[str, Any] | None
    refused: str | None = None


def cover_shares(rows: Iterable[Mapping[str, Any]], asof: date) -> CoverPick:
    """The cover-page share count that stands in for a Workbench one, or none with a short reason.
    Only for a 10-Q filer, and only the latest cover row by filing date, filed within
    ``COVER_MAX_AGE_DAYS`` of the as-of and at least ``COVER_MIN_SHARES``. Dated by its period end;
    its ``filing_accepted`` (``cover_public_at``) lets a split in between withhold it.
    """
    cover = [
        r
        for r in rows
        if r.get("metric_key") == COVER_METRIC
        and r.get("value") is not None
        and r.get("period_end") is not None
        and r.get("valid_from") is not None
    ]
    if not any(r.get("fiscal_period") in QUARTERLY for r in cover):
        return CoverPick(None)
    best = max(cover, key=lambda r: (r["valid_from"], r["period_end"]))
    value = float(best["value"])
    if value < COVER_MIN_SHARES:
        return CoverPick(None, f"the filing cover's count ({value:,.0f}) is not a share count")
    if (asof - best["valid_from"]).days > COVER_MAX_AGE_DAYS:
        return CoverPick(
            None,
            f"the filing cover's count is from {best['valid_from'].isoformat()}, too old to stand in",
        )
    return CoverPick(
        {
            "shares": value,
            "valid_from": min(best["period_end"], best["valid_from"]),
            "ads_ratio": None,
            "ads_ratio_status": None,
            # the cover's own public instant (``cover_public_at``), so ``ads.count_scale`` reads it by the same
            # basis rule as a Workbench fact: a count dated before a split and filed after it is withheld
            "filing_accepted": cover_public_at(best),
        }
    )


class SharesPick(NamedTuple):
    """The share count the cap rests on, where it came from, and (when the cover's count was refused) why."""

    shares: dict[str, Any] | None
    source: CapSource | None
    refused: str | None = None


def pick_shares(
    workbench_facts: Sequence[Mapping[str, Any]],
    fundamentals_rows: Iterable[Mapping[str, Any]],
    asof: date,
) -> SharesPick:
    """The share count the cap rests on and where it came from: the latest Workbench fact (ratified; the Hot
    Board's pick), else the filing cover's (``cover_shares``, judged against ``asof``), else none. A caller on a
    live view asks ``workbench_shares`` first: a count the steward withheld gives no cap, and no cover count
    stands in for it (the Market Map).
    """
    if workbench_facts:
        best = pick_current(workbench_facts)  # THE one pick (domain.platform_values)
        shares = {k: best.get(k) for k in ads.SHARE_KEYS}
        return SharesPick(shares, "workbench")
    cover = cover_shares(fundamentals_rows, asof)
    if cover.shares is None:
        return SharesPick(None, None, cover.refused)
    return SharesPick(cover.shares, "cover")


# --- the same pick judged AT AN EVENT (Track Record) ------------------------------------------------------------

# Why an event's cap has no cover count when the cover rows public before it are all 10-K covers: the company is
# not a 10-Q filer, so its cover count is never used (a foreign filer's raises the ADS-ratio question). The Market
# Map leaves this case silent; Track Record states it.
NOT_A_10Q_FILER = "the filing cover's count is not used: not a 10-Q filer"


def share_public_at(fact: Mapping[str, Any]) -> datetime | None:
    """When a Workbench share fact became public: its ``filing_accepted``, else its ``recorded_at``
    (the public instant on a history read). ``None`` when neither is on the row.
    """
    for key in ("filing_accepted", "recorded_at"):
        v = fact.get(key)
        if isinstance(v, datetime):
            return v
    return None


def cover_public_at(row: Mapping[str, Any]) -> datetime | None:
    """When a filing-cover row became public: its SEC acceptance, else EDGAR's open in market time
    on its filing date. The Python twin of ``db.public_clock``'s SQL rule for ``fact_fundamentals``.
    ``None`` when the row carries neither.
    """
    accepted = row.get("accepted")
    if isinstance(accepted, datetime):
        return accepted
    filed = row.get("valid_from")
    if isinstance(filed, date) and not isinstance(filed, datetime):
        return datetime.combine(filed, EDGAR_OPEN, tzinfo=market_tz())
    return None


def shares_at_event(
    workbench_facts: Sequence[Mapping[str, Any]],
    cover_rows: Iterable[Mapping[str, Any]],
    event_date: date,
) -> SharesPick:
    """The share count a cap at an event rests on, from counts public on a night before
    ``event_date`` only (``edgar_night``): the current Workbench fact (``pick_current``), else
    ``cover_shares`` judged at the event's date, else none with the reason (``NOT_A_10Q_FILER`` when
    cover rows exist but none is a 10-Q's). A count filed on or after the event is never used.
    """
    known = [
        f
        for f in workbench_facts
        if isinstance(f.get("valid_from"), date)
        and f["valid_from"] < event_date
        and (public := share_public_at(f)) is not None
        and edgar_night(public) < event_date
    ]
    if known:
        newest = pick_current(known)  # THE one pick over the counts public before the event
        shares = {k: newest.get(k) for k in ads.SHARE_KEYS}
        return SharesPick(shares, "workbench")
    public = [
        r
        for r in cover_rows
        if r.get("metric_key") == COVER_METRIC
        and (at := cover_public_at(r)) is not None
        and edgar_night(at) < event_date
    ]
    cover = cover_shares(public, event_date)
    if cover.shares is not None:
        return SharesPick(cover.shares, "cover")
    if cover.refused is None and public:
        return SharesPick(None, None, NOT_A_10Q_FILER)
    return SharesPick(None, None, cover.refused)
