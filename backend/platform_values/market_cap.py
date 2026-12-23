"""The approximate market cap of a company on one rule, outside the dashboards so any reader can share it.

``cap_of`` is the rule, ``CapCell`` its cell and ``Gap`` why a cell is blank; ``live_caps`` is the same cell for
many companies at once on a live view. A cap that could be impossible is withheld, never guessed. Display only: a
tier is a slicing dimension, never a call input (invariant 4).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import psycopg

from domain import ads
from domain.data_flags import DataFlag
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
    # the steward withheld the company's share count: the count is treated as none. Live views only
    "withheld",
    "ads_unread",  # an ADR whose ordinary-shares-per-ADS ratio could not be read: the cap is withheld
    # the count's share basis is not settled (``domain.ads.count_scale``): the cap is withheld, the reason in
    # ``note``. Any company, ADR or not
    "basis_unsettled",
    "no_cap",  # a share count or close that is not positive
    "no_revenue",  # no revenue facts
    "no_prior_year",  # a revenue print but no row for the same period a year earlier in the read
    "no_burn",  # no cash/burn fact
    "not_applicable",  # a runway means nothing for this company (``runway_applies``); not a missing value
    "no_dilution_data",  # no convertible-note row on file: the overhang is unknown, not zero
    "no_convert",  # convertible notes on file, none live (all matured)
    "overhang_unmeasured",  # live convertible notes on file but no share basis or conversion figure
    "no_mix",  # no revenue-mix fact
    "no_form4",  # no Form 4 ingested for the name
    "no_spy",  # SPY has no bars at the as-of
    "ends_differ",  # the company's last close is not SPY's last close
]


def reaches_price(flag: DataFlag) -> bool:
    """Does the flag reach a price reading: do its ``columns`` (``domain.data_flags.cells_for``)
    include a cell in ``PRICE_CELLS``?
    """
    from domain.data_flags import PRICE_CELLS

    return any(cell in PRICE_CELLS for cell in flag.columns)


def price_reason(flags: Iterable[DataFlag]) -> str | None:
    """The labels of the flags that reach a price reading, in the reader's order (``sort_flags``: a known
    wrong number first), each once; ``None`` when none does. Such a flag withholds the cap as ``flagged``.
    """
    labels = list(dict.fromkeys(f.label for f in flags if reaches_price(f)))
    return "; ".join(labels) if labels else None


# companies per ``read_flags`` call in ``price_flag_reasons``
_FLAG_CHUNK = 250
# each company's price-flag reason (``None`` = no flag), kept with its change stamp for one view and generation
FLAG_CACHE = CapCache()


def price_flag_reasons(
    conn: psycopg.Connection,
    security_ids: Iterable[UUID],
    asof: date,
    *,
    known_at: datetime | None,
    clock: Literal["record", "public"],
    pit: Any | None = None,
) -> dict[UUID, str]:
    """``security_id -> price_reason`` for each company whose data flags reach its price readings at ``asof`` on
    the view's clock (the dashboards' ``baskets.price_flags`` rule), for the scored read and Build Studio. ``pit``:
    the caller's view, reused. Kept in ``FLAG_CACHE`` until the view, a cron run, a repair or the company's change
    stamp moves.
    """
    from domain.settings import get_settings
    from pipeline import data_flags as flags_reader
    from securities import master

    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    # read BEFORE any input: a change committed after these reads moves the stamp the next request reads
    generation = (cap_cache.hard_generation(conn), clock, known_at)
    stamps = cap_cache.company_stamps(conn, ids)
    known = FLAG_CACHE.take(asof, generation, stamps, ids)
    missing = [sid for sid in ids if sid not in known]
    if missing:
        readings, corrections = flags_reader.run_reads()
        tickers = master.tickers_for(conn, missing, tenant_id=DATA_TENANT_ID)
        found: dict[UUID, str | None] = {}
        for i in range(0, len(missing), _FLAG_CHUNK):
            got = flags_reader.read_flags(
                conn,
                tenant_id=DATA_TENANT_ID,
                security_ids=missing[i : i + _FLAG_CHUNK],
                tickers=tickers,
                asof=asof,
                known_at=known_at,
                clock=clock,
                stale_days=get_settings().tape_stale_days,
                readings=readings,
                corrections=corrections,
                price_only=True,
                pit=pit,
            )
            for sid in missing[i : i + _FLAG_CHUNK]:
                member = got.get(sid)
                found[sid] = price_reason(member.flags) if member is not None else None
        FLAG_CACHE.put(
            asof,
            generation,
            {sid: (stamps.get(sid, cap_cache.NO_STAMP), found[sid]) for sid in missing},
        )
        known.update(found)
    return {sid: reason for sid in ids if (reason := known.get(sid)) is not None}


def cap_words(gap: Gap, note: str | None) -> str:
    """A blank cap's reason in plain words, for a screen that shows it in the cap's place: ``gap`` and the rule's
    ``note`` (for ``flagged``, the data flags' reason)."""
    from platform_values import words

    if gap == "withheld":
        return words.CAP_SHARES_WITHHELD
    if gap == "ads_unread" and note is None:
        return words.CAP_ADS_UNREAD
    if gap == "no_price":
        return words.CAP_NO_PRICE
    if gap == "no_shares":
        return words.CAP_NO_SHARES
    if gap == "no_cap" and note is None:
        note = "the share count or the close is not positive"
    return f"The cap is withheld: {note}." if note else f"The cap is withheld ({gap})."


@dataclass(frozen=True)
class CapCell:
    """The approximate market cap and its tier, with the inputs that made it."""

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
        None  # ordinary shares per ADS, set only when the ADS ratio status is "known"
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
        return None  # quiet: callers pass database numbers; anything else shows as no value


def cap_of(
    *,
    flag: str | None = None,
    shares_withheld: bool = False,
    close: tuple[date, float] | None = None,
    shares: Mapping[str, Any] | None = None,
    splits: Sequence[ListedSplit] = (),
) -> CapCell:
    """The approximate market cap. ``flag``: why the company's price readings are withheld; ``close``: the latest
    bar as (date, close); ``shares``: the picked count (``workbench_shares``). The count is divided by the ADS ratio
    (``domain.ads.ads_divisor``) and put on the close's scale (``domain.ads.count_scale``); either rule can withhold
    the cap, its reason in ``note``."""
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
    read = ads.ads_divisor(sh, list(splits), close_date)  # the one ADS rule
    if read.withheld:
        # an unread ratio says it by its gap alone; the other reasons (a change the split list does not carry, a
        # close before an ADR termination) are named in the note
        note = None if read.kind == "unread" else read.reason
        return CapCell(gap="ads_unread", note=note, **base)
    scale = ads.count_scale(sh, list(splits), close_date)  # the one basis rule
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
    """``(the cap's share count, withheld)``: the one pick cut to ``ads.SHARE_KEYS``, or None with no fact.
    ``withhold`` is the company's standing withhold row (None on a history view); when it applies to the picked
    count, the count is None and ``withheld`` is True."""
    if not facts:
        return None, False
    best = pick_current(facts)  # the one pick
    if withholds(withhold, best):
        return None, True
    return {k: best.get(k) for k in ads.SHARE_KEYS}, False


# --- many companies' live caps at once (the steward's queue) ----------------------------------------------------

# the latest close a live cap rests on must be within this many calendar days of the as-of; a company with no bar
# in that window has no cap ("no_price"), never a guess
LIVE_CAP_PRICE_DAYS = 14
# how far back the bars are read (calendar days): the dashboards' own display window, so the price checks see the
# same bars a dashboard does
LIVE_CAP_BAR_DAYS = 630
# no company has this id: an empty set still makes the same reads, so a route's statement count never varies
_NOBODY = UUID(int=0)


def _withheld(cell: CapCell, note: str) -> CapCell:
    """``cell`` withheld as ``flagged``, the reason in ``note``, its inputs kept."""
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
    """Why the company's price readings, or its share count against them, cannot be trusted, by the data flags'
    own rules over the same bars and split list, else None: the split-night hold, mixed-scale history that reaches
    a price reading, or the market cap flag. Checks that need the bar-version history are not run.
    """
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


# the price bar columns a cap reads
CAP_BAR_COLUMNS = ("d", "close", "volume")


def cap_bars(
    conn: psycopg.Connection, security_ids: Sequence[UUID], *, asof: date, known_at: datetime
) -> dict[UUID, list[dict[str, Any]]]:
    """Each company's price bars over ``LIVE_CAP_BAR_DAYS`` in one narrow read, carrying only
    ``CAP_BAR_COLUMNS``, through the post-process every price view shares (``signals.base.window_prices``).
    """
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
    """``cap_of`` for each company on a live view, in a fixed number of statements whatever the set's size and
    whatever the cache holds (``cache`` defaults to ``cap_cache.CACHE``). A stated cap is withheld as ``flagged``
    when ``_price_hold`` holds it or any split on the company's list awaits review."""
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
    """``live_caps``' cells computed from the stored inputs in a fixed number of reads, which run even for an empty
    set."""
    from signals.base import PointInTimeData  # the meters' own accessor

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
