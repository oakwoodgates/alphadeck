"""THE approximate market cap of a company on one rule, outside the dashboards so any reader can share it.

The rule (``cap_of``), its cell (``CapCell``) and why a cell is blank (``Gap``), the share count the cap rests on
(``workbench_shares``) and ``live_caps``, the same cell for many companies at once on a live view (the steward's
queue, ``docs/ADMIN_FACTS.md``). ``dashboards/market_cap.py`` re-exports them and its ``cap_cell`` is ``cap_of``
over a dashboard's readings, so a dashboard and the queue cannot drift apart. It lives here because a dashboard is a
leaf: nothing outside ``app/routers/dashboards/`` imports the ``dashboards`` package (``docs/DASHBOARDS.md``). The
bands are ``domain/market_cap.py``'s. Display only: a tier is a slicing dimension, never a call input (invariant 4).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import psycopg

from domain import ads
from domain.market_cap import CapTier, cap_tier
from domain.platform_values import pick_current
from domain.scopes import DATA_TENANT_ID
from domain.splits import STATUS_NEEDS_REVIEW, ListedSplit, listed_from_row
from platform_values import cap_cache
from platform_values.cap_cache import CapCache
from platform_values.stale import withhold_rows, withholds

# Why a cell is blank. A stated cell has no gap.
Gap = Literal[
    "flagged",  # data flags reach the price readings: withheld, the reason in ``note``
    "no_price",  # no price bars at the as-of
    "no_reading",  # the display member gave no value (too few bars, no volume); ``note`` says why
    "no_shares",  # a price but no shares fact
    # the steward withheld the company's share count on the Stale companies tab (``platform_values.stale``): the
    # count is treated as none, and no cover count stands in. Live views only
    "withheld",
    "ads_unread",  # an ADR whose ordinary-shares-per-ADS ratio could not be read: the cap is withheld
    # a split falls between the count's date and its filing, and which share basis the count is stated on is not
    # settled (0229, ``domain.ads.count_scale``): the cap is withheld, the reason in ``note``. Any company, ADR or not
    "basis_unsettled",
    "no_cap",  # a share count or close that is not positive
    "no_revenue",  # no revenue facts
    "no_prior_year",  # a revenue print but no row for the same period a year earlier in the read
    "no_burn",  # no cash/burn fact
    "not_applicable",  # a runway means nothing for this company (V2 C1, ``runway_applies``); not a missing value
    "no_convert",  # no live convertible-note overhang on file
    "no_mix",  # no revenue-mix fact
    "no_form4",  # no Form 4 ingested for the name
    "no_spy",  # SPY has no bars at the as-of
    "ends_differ",  # the company's last close is not SPY's last close
]


@dataclass(frozen=True)
class CapCell:
    """The approximate market cap and its tier, with the inputs that made it (the hover shows the product)."""

    value: float | None = None
    tier: CapTier | None = None
    gap: Gap | None = None
    note: str | None = None
    close: float | None = None
    close_date: date | None = None
    shares: float | None = (
        None  # the ordinary count on file (before the ADS ratio and any split scaling)
    )
    shares_date: date | None = None
    ads_ratio: int | float | None = (
        None  # ordinary shares per ADS, applied when "known" (0.1 for Genmab, W4)
    )
    split_factor: float | None = None  # the multiplier put on the count to match the close's scale


def day_of(v: Any) -> date | None:
    return v if isinstance(v, date) else None


def float_of(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def cap_of(
    *,
    flag: str | None = None,
    shares_withheld: bool = False,
    close: tuple[date, float] | None = None,
    shares: Mapping[str, Any] | None = None,
    splits: Sequence[ListedSplit] = (),
) -> CapCell:
    """The approximate market cap, by ``workbench/scoring._market_cap``'s rule (copied there, not imported:
    ``workbench/scoring`` pulls the call config).

    ``flag`` = why the company's price readings are withheld; ``close`` = the latest bar (date, close); ``shares`` =
    the share count picked (``workbench_shares``), ``shares_withheld`` = the steward withheld it. A flagged price
    history withholds the cap. A share count the steward withheld blanks it: ``withheld``, the close kept, no count. No price bars: ``no_price`` ("awaiting price"). A price but no shares
    fact: ``no_shares`` ("awaiting shares"). The ADS ratio by ``domain.ads.ads_divisor`` (W4, the one rule every cap
    path shares): ``unread``, a corrupt ``known``, a ratio change after the count the split list does not carry, or
    a close before an ADR termination withholds the cap (``ads_unread``, the reason in ``note``); ``known`` divides
    the ordinary count by the ratio (a fraction allowed); a terminated programme and NULL count 1:1. A split in force
    with a first session after the count's basis day (``domain.ads.count_scale``: ``count_basis_date``, else the
    count's date) and on or before the close's puts the count on the close's scale; a basis not yet settled for a
    filing made after such a split withholds the cap (``basis_unsettled``, the reason in ``note``).
    """
    if flag is not None:
        return CapCell(gap="flagged", note=flag)
    if shares_withheld:
        px = close
        return CapCell(
            gap="withheld",
            close=px[1] if px is not None else None,
            close_date=px[0] if px is not None else None,
        )
    sh, px = shares, close
    if px is None:
        return CapCell(gap="no_price", shares=float_of(sh["shares"]) if sh else None)
    close_date, close = px
    if sh is None:
        return CapCell(gap="no_shares", close=close, close_date=close_date)
    count, shares_date = float(sh["shares"]), day_of(sh.get("valid_from"))
    base = dict(close=close, close_date=close_date, shares=count, shares_date=shares_date)
    read = ads.ads_divisor(sh, list(splits), close_date)  # THE one ADS rule (W4)
    if read.withheld:
        # an unread ratio says it by its gap alone, as before W4; the new reasons (a change the split list does not
        # carry, a close before an ADR termination) are named in the note
        note = None if read.kind == "unread" else read.reason
        return CapCell(gap="ads_unread", note=note, **base)
    scale = ads.count_scale(sh, list(splits), close_date)  # THE one basis rule (0229)
    if scale.withheld:
        return CapCell(gap="basis_unsettled", note=scale.reason, **base)
    k = scale.k if shares_date else 1
    cap = count / float(read.divisor) / float(k) * close  # type: ignore[arg-type]
    if cap <= 0:
        return CapCell(gap="no_cap", note="the share count or the close is not positive", **base)
    known = sh.get("ads_ratio_status") == ads.STATUS_KNOWN
    return CapCell(
        value=float(round(cap)),
        tier=cap_tier(cap),
        ads_ratio=ads.ratio_float(sh) if known else None,
        split_factor=float(1 / k) if k != 1 else None,
        **base,
    )


def workbench_shares(
    facts: Sequence[Mapping[str, Any]], withhold: Mapping[str, Any] | None = None
) -> tuple[dict[str, Any] | None, bool]:
    """``(the cap's share count, withheld)`` from a company's Workbench share facts (the point-in-time view's rows):
    THE one pick (``pick_current``) cut to ``ads.SHARE_KEYS``, or None with no fact. ``withhold`` = the company's
    standing withhold row (``platform_values.stale.withhold_rows``, read once per request on a live view; None on a
    history view): when it still applies to the picked count (``stale.withholds``) the count is treated as none and
    ``withheld`` is True."""
    if not facts:
        return None, False
    best = pick_current(facts)  # THE one pick (domain.platform_values, D1 a)
    if withholds(withhold, best):
        return None, True
    return {k: best.get(k) for k in ads.SHARE_KEYS}, False


# --- many companies' live caps at once (the steward's queue) ----------------------------------------------------

# the latest close a live cap rests on must be from this many calendar days before the as-of: a company with no
# bar in that window has no cap ("no_price"), as a stopped feed withholds the cap on the dashboards (its
# ``price_feed_stopped`` flag reaches the price readings). A blank cap is "unknown", never a guess
LIVE_CAP_PRICE_DAYS = 14
# how far back the bars are read (calendar days): the dashboards' own display window
# (``signals.horizons.display_bounds``, 630 days), so the split-night hold (30 days), T4's tape detectors (islands
# up to 30 bars, five-bar flanks) and the market cap's step test (back to the count's basis day: a share count shown
# is at most about 18 months old) see the same bars a dashboard does
LIVE_CAP_BAR_DAYS = 630
# no company has this id: an empty set still makes the same reads, so a route's statement count never varies
_NOBODY = UUID(int=0)


def _withheld(cell: CapCell, note: str) -> CapCell:
    """``cell`` with its value withheld (``flagged``, the reason in ``note``), its inputs kept for the hover."""
    return CapCell(
        gap="flagged",
        note=note,
        close=cell.close,
        close_date=cell.close_date,
        shares=cell.shares,
        shares_date=cell.shares_date,
    )


def _price_hold(
    bars: Sequence[Mapping[str, Any]],
    split_rows: Sequence[Mapping[str, Any]],
    shares: Mapping[str, Any] | None,
    *,
    asof: date,
) -> str | None:
    """Why the company's price readings, or its cap's share count against them, cannot be trusted, by the data
    flags' OWN rules over the same bars and split list (``pipeline.data_flags``; nothing re-derived here), or
    None:

    - the split-night hold (``possible_unconfirmed_split``: ``domain.split_hold.hold_for`` over the last
      ``HOLD_LOOKBACK_DAYS``): a split-shaped step no split in force covers, in its first three sessions;
    - mixed-scale history (``mixed_scale_history``: T4's islands and cliffs, ``split_basis.tape_findings``) that
      reaches a price reading, the dashboards' own test (``reaches_price``: a ``PRICE_CELLS`` column);
    - the market cap's own doubt (``market_cap_share_count``, ``market_cap_flag``): the count is dated before
      a split the list has not applied, or before the hold's step or a T4 cliff.

    Not read: T4's flaps (bars that switch scale between nightly pulls), which need the bar-version history and
    T4's name-level settle check (``read_flags``' heavier reads)."""
    from domain.data_flags import PRICE_CELLS
    from domain.split_hold import hold_for, nearby
    from pipeline.data_flags import hold_flag, market_cap_flag, mixed_scale_flag
    from pipeline.split_basis import CLIFF, TapeBar, tape_findings
    from signals.split_hold import HOLD_LOOKBACK_DAYS

    if not bars:
        return None
    bar_dates = [b["d"] for b in bars]
    cutoff = asof - timedelta(days=HOLD_LOOKBACK_DAYS)
    hold = hold_for([b for b in bars if b["d"] >= cutoff], split_rows, asof=asof)
    if hold is not None:
        flag = hold_flag(hold, bar_dates, asof, list(nearby(hold.step, split_rows)))
        return flag.reason
    findings = tape_findings(
        [TapeBar(b["d"], float_of(b.get("close")), float_of(b.get("volume"))) for b in bars]
    )
    mixed = mixed_scale_flag(findings, bar_dates, asof)
    if mixed is not None and any(c in PRICE_CELLS for c in mixed.columns):
        return mixed.reason
    steps = [
        (f.dates[0], f.factor, "an unlisted split-shaped step") for f in findings if f.kind == CLIFF
    ]
    doubt = market_cap_flag(shares, bar_dates[-1], split_rows, asof=asof, steps=steps)
    return doubt.reason if doubt is not None else None


# the price bar columns a cap reads (the close and its date, and the volume the split-night hold and T4 weigh)
CAP_BAR_COLUMNS = ("d", "close", "volume")


def cap_bars(
    conn: psycopg.Connection, security_ids: Sequence[UUID], *, asof: date, known_at: datetime
) -> dict[UUID, list[dict[str, Any]]]:
    """Each company's price bars as a cap reads them, in ONE narrow read (``as_of_many(columns=...)``): exactly the
    rows ``PointInTimeData.price_history`` gives on the live view (the record clock, ``known_at``) with the
    ``LIVE_CAP_BAR_DAYS`` bound — the same newest-version pick, as-of and known-at gates and floor, holiday carries
    dropped and ascending by ``d`` (``signals.base.window_prices``, the post-process every price view shares) —
    carrying only ``CAP_BAR_COLUMNS`` and ``security_id``. An entry for every id."""
    from db.bitemporal import as_of_many
    from signals.base import window_prices

    batch = as_of_many(
        conn,
        "fact_price_eod",
        security_ids=list(security_ids),
        asof=asof,
        known_at=known_at,
        tenant_id=DATA_TENANT_ID,  # the bars are shared data (domain.scopes)
        valid_from_lower=asof - timedelta(days=LIVE_CAP_BAR_DAYS),
        columns=CAP_BAR_COLUMNS,
    )
    return {sid: window_prices(rows, asof, None) for sid, rows in batch.items()}


def live_caps(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    *,
    asof: date,
    cache: CapCache | None = None,
) -> dict[UUID, CapCell]:
    """The approximate market cap of each company on a LIVE view (the record clock, known now), for a whole set
    in a FIXED number of statements whatever its size and whatever the cache holds: the hard generation and the
    companies' change stamps (``platform_values.cap_cache``, two reads), then, for the companies the cache cannot
    serve (the reads run over ``_NOBODY`` when it serves them all), one point-in-time view (its share facts and
    split lists, each prefetched in one read), one narrow read of their bars over ``LIVE_CAP_BAR_DAYS``
    (``cap_bars``) and the steward's withholds (one read).

    A cell is kept in the process (``cache``, default ``cap_cache.CACHE``) with the company's stamp as it stood
    before its inputs were read, and served while that stamp, the market day and the hard generation are
    unchanged; any of them moving recomputes it (events only, never a clock).

    The cap is ``cap_of``'s, unchanged: the share count is THE one pick through ``workbench_shares`` (a count the
    steward withheld gives ``withheld``, and no cover count stands in, as on the live dashboards), the close is the
    latest bar if it is within ``LIVE_CAP_PRICE_DAYS``, the ADS ratio and the count's basis by ``domain.ads``. A
    cap that could be impossible is never trusted silently: it is withheld (``flagged``, the reason in ``note``)
    when the data flags' own rules hold the company's prices or its cap (``_price_hold``: the split-night hold,
    mixed-scale history reaching a price reading, a count dated before an unapplied split or an unlisted step),
    and when any split on its list stands at ``needs_review``, whenever it falls. Display only (invariant 4).
    """
    store = cap_cache.CACHE if cache is None else cache
    wanted = list(dict.fromkeys(security_ids))
    # read BEFORE any input: a change committed after these reads moves the stamp the next request reads
    generation = cap_cache.hard_generation(conn)
    stamps = cap_cache.company_stamps(conn, wanted or [_NOBODY])
    hits = store.take(asof, generation, stamps, wanted)
    missing = [sid for sid in wanted if sid not in hits]
    computed = _compute_caps(conn, missing, asof=asof)
    store.put(
        asof,
        generation,
        {sid: (stamps.get(sid, cap_cache.NO_STAMP), computed[sid]) for sid in missing},
    )
    return {sid: hits[sid] if sid in hits else computed[sid] for sid in wanted}


def _compute_caps(
    conn: psycopg.Connection, security_ids: Sequence[UUID], *, asof: date
) -> dict[UUID, CapCell]:
    """``live_caps``' cells for ``security_ids``, computed from the stored inputs in a fixed number of reads (over
    ``_NOBODY`` when there are none, so the reads still run)."""
    from signals.base import PointInTimeData  # the concrete live view (the meters' own accessor)

    ids = list(dict.fromkeys(security_ids)) or [_NOBODY]
    pit = PointInTimeData(
        conn,
        asof=asof,
        workspace=DATA_TENANT_ID,  # a DATA-only view: the share counts, prices and splits are shared data
        basket=ids,
    )
    priced = cap_bars(conn, ids, asof=asof, known_at=pit.known_at)
    held = withhold_rows(conn, ids)
    recent = asof - timedelta(days=LIVE_CAP_PRICE_DAYS)
    out: dict[UUID, CapCell] = {}
    for sid in ids:
        bars = [b for b in priced[sid] if b.get("close") is not None]
        last = bars[-1] if bars and bars[-1]["d"] >= recent else None
        close = (last["d"], float(last["close"])) if last is not None else None
        shares, withheld = workbench_shares(pit.shares_outstanding_facts(sid), held.get(sid))
        rows = pit.split_events(sid)
        splits = tuple(listed_from_row(r) for r in rows)
        cell = cap_of(close=close, shares=shares, shares_withheld=withheld, splits=splits)
        if cell.value is not None:
            review = [s for s in splits if s.status == STATUS_NEEDS_REVIEW]
            why = _price_hold(bars, rows, shares, asof=asof)
            if why is not None:
                cell = _withheld(cell, why)
            elif review:
                cell = _withheld(
                    cell,
                    f"a split first trading {review[0].effective_date.isoformat()} awaits review",
                )
        out[sid] = cell
    out.pop(_NOBODY, None)
    return out
