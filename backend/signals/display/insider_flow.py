"""Insider net flow (trailing 90d, open-market only) — the ambient context beside the trigger.

States the tape of ingested Form 4s: code P buys vs code S sells, counts, buyers, dollar totals and
last dates. Code-P buys are screened as the call screens them
(``_is_open_market_buy``); every set-aside row is named in the basis, never silently dropped
(invariant 9). Zero rows means zero ingested filings, not proof of none. The 30-day counts filter
the same screened buys.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from domain.insider_holds import is_filing_night
from domain.insider_instrument import OTHER_SECURITY, is_other_security
from domain.insider_internal_transfers import is_internal_transfer
from domain.insider_joint_reports import joint_labels
from domain.market_time import view_day
from domain.splits import tape_scale
from signals.display.base import (
    DisplayBasis,
    DisplayEvent,
    DisplayHeadline,
    DisplayMember,
    DisplayMetric,
    DisplayPointInTimeData,
    DisplaySignal,
)
from signals.display.registry import register_display_member

MEMBER_NAME = "insider_flow_90d"
LABEL = "Insider flow (90d, open-market)"
WINDOW_DAYS = 90  # trailing window: valid_from in (asof-90, asof] — 90 days ending at asof
# the tighter sub-window (Ins 30d): valid_from in (asof-30, asof], a pure slice of the SAME screened
# 90d buys — no re-screen, no lookahead (the 90d rows are already ``<= asof``)
WINDOW_DAYS_SHORT = 30

BUY, SELL = "P", "S"

# --- what counts as an OPEN-MARKET code-P buy (mirrors the call's screen, re-implemented locally) ---
# These are DISPLAY module constants, deliberately NOT ``CallConfig``: the display seam is structurally
# forbidden from importing the call's dial set (``signals/display/base.py`` + the pin in
# ``tests/signals/display/test_registry.py``). They INTENTIONALLY mirror the call's
# ``insider_offmarket_below_low_frac`` (0.10), ``insider_offmarket_above_high_frac`` (1.0) and
# ``insider_max_plausible_txn_usd`` (2e9); they are not wired to it, so if the call recalibrates, re-tune these
# by hand to keep the panel and the card agreeing. ``tests/signals/display/test_insider_flow.py`` pins each one
# equal to its ``DEFAULT_CONFIG`` dial, so a drift fails there.
# this fraction below the day's own EOD low, a code-P buy is an offer-price subscription, not open-market
OFFMARKET_BELOW_LOW_FRAC = 0.10
# more than this fraction ABOVE the day's own EOD high (1.0 = more than double it), a code-P buy did not
# transact on this line's open market (another instrument's placement, a mis-keyed price)
OFFMARKET_ABOVE_HIGH_FRAC = 1.0
# a "purchase" above this $ is bad source data (a $100k/share price → a $2T row), never an open-market buy
MAX_PLAUSIBLE_TXN_USD = 2_000_000_000.0

# --- buy CHARACTER attribution: the display-side labels behind the Scoreboard's per-buy chips and
# event ledger. Each code-P row lands in exactly ONE character (``_screen`` below, deterministic
# field predicates only, #3). These are the wire values (``schemas_api.InsiderBuyOut.character``).
OPEN_MARKET = "open_market"  # passed the available screens — NEVER "proven discretionary"
SELF_FILING = (
    "self_filing"  # the issuer filing a Form 4 on ITSELF — a buyback/treasury/ADR mechanic
)
PRIMARY_MARKET = "primary_market"  # an offer-price subscription (IPO/PIPE/placement) — set aside
IMPLAUSIBLE = "implausible"  # physically-impossible $ — bad source data — set aside
# a buy matched to a sale between LINKED filers (the read's tag, domain.insider_internal_transfers) — set aside
INTERNAL_TRANSFER = "internal_transfer"
# a home-market ordinary row on a US ADR's tape — labeled; the flow counts it, like a self-filing
# (the call screens it: the same tape-vs-call posture as SELF_FILING)
FOREIGN_ORDINARY = "foreign_ordinary"
# a trade in a NON-COMMON security of the issuer by its own title (domain.insider_instrument) — set aside
# (the wire value is the domain constant, re-exported here beside its siblings)
OTHER_SECURITY_CHARACTER = OTHER_SECURITY
# priced more than OFFMARKET_ABOVE_HIGH_FRAC above the day's EOD high — set aside
ABOVE_HIGH = "above_high"

# The COMPLETE set of characters ``_screen`` can return — the single source of truth for the buy
# character vocabulary, co-located with the constants so a dev ADDING a character updates it right HERE
# (beside the constant and the ``return`` branch). UNLIKE the sell side these ARE the wire values
# verbatim (no translation map — ``episode_insider_buys`` ships ``_screen``'s output as-is), so the
# drift-pin test (``tests/signals/display/test_insider_flow.py``) asserts this set equals
# ``InsiderBuyOut.character``'s Literal DIRECTLY — a new character added without its Literal value (or an
# orphan Literal value) fails THAT test loudly, never as a runtime response-validation 500 on
# ``/scoreboard/price-window``.
BUY_SCREEN_CHARACTERS: frozenset[str] = frozenset(
    {
        OPEN_MARKET,
        SELF_FILING,
        PRIMARY_MARKET,
        IMPLAUSIBLE,
        INTERNAL_TRANSFER,
        FOREIGN_ORDINARY,
        OTHER_SECURITY_CHARACTER,
        ABOVE_HIGH,
    }
)


def _usd_sum(rows: list[dict[str, Any]]) -> tuple[float, int]:
    """Sum the priced rows; the count of rows WITHOUT a $ value rides back for the honest note."""
    total = sum(float(r["usd"]) for r in rows if r.get("usd") is not None)
    unpriced = sum(1 for r in rows if r.get("usd") is None)
    return total, unpriced


def _usd_compact(v: float) -> str:
    """$3.4M-style magnitude for the headline prose (the direction word carries the sign)."""
    v = abs(v)
    for div, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if v >= div:
            s = f"{v / div:.1f}".rstrip("0").rstrip(".")
            return f"${s}{suffix}"
    return f"${v:.0f}"


def _is_implausible(txn: dict[str, Any]) -> bool:
    """Physically-impossible $ (bad source data — a $100k/share price → a $2T row), never a real buy (#3)."""
    return float(txn.get("usd") or 0.0) > MAX_PLAUSIBLE_TXN_USD


def _is_below_day_low(
    txn: dict[str, Any],
    day_lows: dict[date, float],
    price_scale: Callable[[date], float] | None = None,
) -> bool:
    """Priced more than ``OFFMARKET_BELOW_LOW_FRAC`` below the day's EOD low: an offer-price
    subscription (IPO, PIPE, placement) filed as code P. No price, no low, or a filing-night row
    (not on its trade day) → False, kept (invariant 9). ``price_scale`` puts the as-traded price on
    the tape's split scale first."""
    price = txn.get("price")
    low = day_lows.get(txn.get("valid_from"))
    if price is None or low is None or is_filing_night(txn):
        return False
    scale = price_scale(txn["valid_from"]) if price_scale is not None else 1.0
    return float(price) * scale < low * (1.0 - OFFMARKET_BELOW_LOW_FRAC)


def _is_above_day_high(
    txn: dict[str, Any],
    day_highs: dict[date, float],
    price_scale: Callable[[date], float] | None = None,
) -> bool:
    """duplicated from insider_conviction._is_above_day_high (the seam's duplicate-with-pointer pattern; the
    fraction is the mirrored ``OFFMARKET_ABOVE_HIGH_FRAC``). Priced more than the fraction ABOVE the day's own EOD
    high, on the tape's split scale → not an open-market buy of this line. Recall-safe (#9): no price, no high or
    a filing-night row → False (KEEP)."""
    price = txn.get("price")
    high = day_highs.get(txn.get("valid_from"))
    if price is None or high is None or is_filing_night(txn):
        return False
    scale = price_scale(txn["valid_from"]) if price_scale is not None else 1.0
    return float(price) * scale > high * (1.0 + OFFMARKET_ABOVE_HIGH_FRAC)


# duplicated from insider_conviction (the duplicate-with-pointer pattern; re-sync by hand): the ADR/dual-listed
# screen's inputs — used here for the chart's buy CHARACTER only, never for the flow total.
_ADR_TITLE_TOKENS = ("depositary", "depository")


def _norm_title(s: str | None) -> str:
    # duplicated from insider_conviction._norm_title: casefold + collapse whitespace.
    if not s:
        return ""
    return " ".join(str(s).casefold().split())


def _is_foreign_ordinary(txn: dict[str, Any]) -> bool:
    # duplicated from insider_conviction._is_foreign_ordinary (see that docstring): screen ONLY when the issuer
    # declares a foreign trading symbol AND the title names it; a depositary title / no symbol / NULL title KEPT.
    fsym = txn.get("issuer_foreign_symbol")
    title = _norm_title(txn.get("security_title"))
    if not fsym or not title:
        return False
    if any(tok in title for tok in _ADR_TITLE_TOKENS):
        return False
    return _norm_title(fsym) in title


def _norm_entity(name: str | None) -> str:
    # duplicated from insider_conviction._norm_entity (the display seam cannot import the call path —
    # ``base.py`` + the ``test_registry.py`` import pin; re-sync by hand if the call side changes):
    # casefold + collapse whitespace + drop a trailing period; deliberately NO corporate-suffix
    # stripping (a self-filing has the SAME name on both sides; stripping would widen the match and
    # risk excluding a real, non-self buy — recall-safe, #9).
    if not name:
        return ""
    return " ".join(name.strip().casefold().rstrip(".").split())


def _is_issuer_self(txn: dict[str, Any], issuer_name: str | None) -> bool:
    # duplicated from insider_conviction._is_issuer_self (see _norm_entity above — the seam's
    # duplicate-with-pointer pattern): the ISSUER filing a Form 4 on ITSELF (a buyback, treasury or
    # ADR mechanic priced at the market, so the price screen keeps it). CIK equality first; the name
    # fallback covers rows without the CIK. A missing CIK or a name mismatch KEEPS the row (#9).
    oc, ic = txn.get("rpt_owner_cik"), txn.get("issuer_cik")
    if oc and ic and str(oc).strip().lstrip("0") == str(ic).strip().lstrip("0"):
        return True
    filer = _norm_entity(txn.get("insider_name"))
    issuer = _norm_entity(txn.get("issuer_name") or issuer_name)
    return bool(filer) and filer == issuer


def _screen(
    txn: dict[str, Any],
    day_lows: dict[date, float],
    issuer_name: str | None,
    price_scale: Callable[[date], float] | None = None,
    day_highs: dict[date, float] | None = None,
) -> str:
    """The one CHARACTER of this code-P buy, by the first screen it trips: data, instrument,
    identity, linked-filer transfer, then price. ``FOREIGN_ORDINARY`` and ``SELF_FILING`` label a
    row the flow total still counts. ``aff_10b5_1`` is not read: a planned buy is still open-market.
    ``OPEN_MARKET`` means "passed the available screens", never "proven discretionary".
    """
    if _is_implausible(txn):
        return IMPLAUSIBLE
    if _is_foreign_ordinary(txn):
        return FOREIGN_ORDINARY
    if is_other_security(txn):
        return OTHER_SECURITY_CHARACTER
    if _is_issuer_self(txn, issuer_name):
        return SELF_FILING
    if is_internal_transfer(txn):
        return INTERNAL_TRANSFER
    if _is_below_day_low(txn, day_lows, price_scale):
        return PRIMARY_MARKET
    if _is_above_day_high(txn, day_highs or {}, price_scale):
        return ABOVE_HIGH
    return OPEN_MARKET


def _is_open_market_buy(
    txn: dict[str, Any],
    day_lows: dict[date, float],
    price_scale: Callable[[date], float] | None = None,
    day_highs: dict[date, float] | None = None,
) -> bool:
    """Does this code-P buy belong in the open-market total? Not if implausible, a non-common
    security, below the day's low or above its high. Identity-blind: a self-filing counts as a buy
    here though the call screens it, so a self-filing below the day's low reads ``SELF_FILING`` in
    ``_screen`` yet stays out of this total. No day low → kept (invariant 9).
    """
    return (
        not _is_implausible(txn)
        and not is_other_security(txn)
        and not _is_below_day_low(txn, day_lows, price_scale)
        and not _is_above_day_high(txn, day_highs or {}, price_scale)
    )


def _basis_note(
    offmarket: list[dict[str, Any]],
    joint: list[str] | None = None,
    transfers: list[dict[str, Any]] | None = None,
    other: list[dict[str, Any]] | None = None,
    above_high: bool = False,
) -> str:
    """The epistemics that ride every payload — plus, when the screen fired, WHAT it set aside (#6 show
    the work; #9 named, never silently dropped), which trades several persons reported (each counted
    ONCE — the joint-report collapse runs in the read, ``domain.insider_joint_reports``), and which buys and
    sales were transfers between linked filers (``domain.insider_internal_transfers``, also in the read).
    """
    note = "from ingested Form 4 only — zero is zero ingested, not proven-zero filings"
    if offmarket:
        set_aside, _ = _usd_sum(offmarket)
        n = len(offmarket)
        kinds = (
            "offer-price subscriptions / above-the-day's-high / implausible rows"
            if above_high
            else "offer-price subscriptions / implausible rows"
        )
        note += (
            f"; screened {n} off-market code-P {'buy' if n == 1 else 'buys'} "
            f"(~{_usd_compact(set_aside)}) — {kinds}, not open-market"
        )
    if other:
        moved, _ = _usd_sum(other)
        n = len(other)
        note += (
            f"; set aside {n} non-common-security {'txn' if n == 1 else 'txns'} (~{_usd_compact(moved)}) — "
            "preferred / notes / warrants / rights by the filing's title, not the common line"
        )
    if transfers:
        moved, _ = _usd_sum(transfers)
        n = len(transfers)
        note += (
            f"; set aside {n} internal-transfer {'txn' if n == 1 else 'txns'} (~{_usd_compact(moved)}) — "
            "a buy and a sale between linked filers, not open-market"
        )
    if joint:
        note += f"; counted once: {'; '.join(joint)}"
    return note


def _flow_headline(
    buys: list[dict[str, Any]], sells: list[dict[str, Any]], net_usd: float, unpriced: int
) -> DisplayHeadline | None:
    """The at-a-glance flow state — present ONLY when the window actually has open-market flow.

    A quiet name adds no "no flow" line to the panel's top strip (honest loudness: the strip marks
    the exception; the section's zero metrics still carry the quiet-is-information read)."""
    if not buys and not sells:
        return None
    if net_usd > 0:
        key, glyph, label = "net_buying", "up", f"net buying {_usd_compact(net_usd)}"
    elif net_usd < 0:
        key, glyph, label = "net_selling", "down", f"net selling {_usd_compact(net_usd)}"
    else:
        key, glyph, label = "net_flat", "flat", "flat net flow"
    bits = [
        f"{len(buys)} buy{'s' if len(buys) != 1 else ''}",
        f"{len(sells)} sell{'s' if len(sells) != 1 else ''}",
    ]
    if unpriced:
        bits.append(f"{unpriced} unpriced")
    return DisplayHeadline(
        key=key, glyph=glyph, label=f"{label} ({WINDOW_DAYS}d)", detail=" · ".join(bits)
    )


def _count(key: str, label: str, value: int) -> DisplayMetric:
    return DisplayMetric(key=key, label=label, value=float(value), unit="count")


def _usd(key: str, label: str, value: float, unpriced: int) -> DisplayMetric:
    note = f"{unpriced} txns without $ value" if unpriced else None
    return DisplayMetric(key=key, label=label, value=round(value, 2), unit="usd", note=note)


def compute(
    rows: list[dict[str, Any]],
    asof: date,
    day_lows: dict[date, float] | None = None,
    price_scale: Callable[[date], float] | None = None,
    day_highs: dict[date, float] | None = None,
) -> DisplaySignal | None:
    """Pure trailing-window flow over ingested Form 4 rows (any order; filtered here).

    ``day_lows`` and ``day_highs`` map a trade date to that day's EOD low and high; absent,
    nothing is screened on price. Only buys are price-screened. Internal transfers and non-common
    securities leave the flow on both sides. Every set-aside row is named in the basis.
    """
    if not rows:
        return None  # nothing ingested for this name — nothing to say, honestly absent
    lows = day_lows or {}
    highs = day_highs or {}
    start = asof - timedelta(days=WINDOW_DAYS)
    in_window = [r for r in rows if start < r["valid_from"] <= asof]
    # internal-transfer legs (P and S) leave the flow, named in the basis (never silently dropped, #9)
    transfers = [
        r for r in in_window if r.get("txn_code") in (BUY, SELL) and is_internal_transfer(r)
    ]
    # a non-common security by its own title (P and S) leaves the flow, named in the basis (#9)
    other = [
        r
        for r in in_window
        if r.get("txn_code") in (BUY, SELL) and not is_internal_transfer(r) and is_other_security(r)
    ]
    windowed = [r for r in in_window if not is_internal_transfer(r) and not is_other_security(r)]
    buys: list[dict[str, Any]] = []
    # set-aside off-market / implausible code-P rows — named in the basis, never silently dropped (#9)
    # This net flow counts an issuer self-filing as a buy (identity-blind ``_is_open_market_buy``)
    # while the call screens it; ``_screen`` labels such rows ``SELF_FILING``.
    offmarket: list[dict[str, Any]] = []
    for r in windowed:
        if r.get("txn_code") != BUY:
            continue  # quiet: not a buy; sales are counted from the same rows below
        (buys if _is_open_market_buy(r, lows, price_scale, highs) else offmarket).append(r)
    sells = [r for r in windowed if r.get("txn_code") == SELL]
    # the 30d sub-window: the subset of the ALREADY-screened open-market buys whose valid_from sits
    # inside the tighter trailing window (asof-30, asof]. A pure filter on the same rows — no
    # re-screen, no lookahead (buys are already <= asof); mirrors the 90d boundary (day 29 in, day 30
    # out, exactly as the 90d window includes day 89 and excludes day 90).
    start_short = asof - timedelta(days=WINDOW_DAYS_SHORT)
    buys_30d = [r for r in buys if r["valid_from"] > start_short]
    buy_usd, buys_unpriced = _usd_sum(buys)
    sell_usd, sells_unpriced = _usd_sum(sells)

    metrics = [
        _count("buy_count", "buys", len(buys)),
        _count("sell_count", "sells", len(sells)),
        _count("distinct_buyers", "buyers", len({r.get("insider_name") for r in buys})),
        # the 30d sub-window counts (Ins 30d) — same screened rows, tighter window
        _count("buy_count_30d", "buys 30d", len(buys_30d)),
        _count("distinct_buyers_30d", "buyers 30d", len({r.get("insider_name") for r in buys_30d})),
        _usd("buy_usd", "buy $", buy_usd, buys_unpriced),
        _usd("sell_usd", "sell $", sell_usd, sells_unpriced),
        _usd("net_usd", "net $", buy_usd - sell_usd, buys_unpriced + sells_unpriced),
    ]
    events: list[DisplayEvent] = []
    if buys:
        events.append(
            DisplayEvent(
                key="last_buy",
                label="last open-market buy",
                date=max(r["valid_from"] for r in buys),
                direction="up",
            )
        )
    if sells:
        events.append(
            DisplayEvent(
                key="last_sell",
                label="last open-market sell",
                date=max(r["valid_from"] for r in sells),
                direction="down",
            )
        )
    basis = DisplayBasis(
        source="fact_insider_txn",
        params={
            "window_days": WINDOW_DAYS,
            "window_days_short": WINDOW_DAYS_SHORT,
            "codes": [BUY, SELL],
            "offmarket_below_low_frac": OFFMARKET_BELOW_LOW_FRAC,
            "max_plausible_txn_usd": MAX_PLAUSIBLE_TXN_USD,
            "offmarket_above_high_frac": OFFMARKET_ABOVE_HIGH_FRAC,
        },
        window_start=start + timedelta(days=1),
        window_end=asof,
        note=_basis_note(
            offmarket,
            joint_labels(buys + sells),
            transfers,
            other,
            above_high=any(_is_above_day_high(r, highs, price_scale) for r in offmarket),
        ),
    )
    return DisplaySignal(
        kind=MEMBER_NAME,
        label=LABEL,
        headline=_flow_headline(buys, sells, buy_usd - sell_usd, buys_unpriced + sells_unpriced),
        metrics=metrics,
        events=events,
        basis=basis,
    )


def display(pit: DisplayPointInTimeData, security_id: UUID, asof: date) -> DisplaySignal | None:
    """Read ingested Form 4 rows via the point-in-time view; the pure ``compute`` windows them.

    Price bars and split events are read only when a non-transfer code-P buy sits in the window,
    since only buys are price-screened.
    """
    rows = pit.insider_txns(security_id)
    start_90 = asof - timedelta(days=WINDOW_DAYS)
    has_buy = any(
        start_90 < r["valid_from"] <= asof
        and r.get("txn_code") == BUY
        and not is_internal_transfer(r)
        for r in rows
    )
    if has_buy:
        bars = pit.price_history(security_id, lookback_days=WINDOW_DAYS)
        day_lows = {b["d"]: float(b["low"]) for b in bars if b.get("low") is not None}
        day_highs = {b["d"]: float(b["high"]) for b in bars if b.get("high") is not None}
        price_scale = tape_scale(pit.split_events(security_id), through=view_day(pit.known_at))
    else:
        day_lows = None
        day_highs = None
        price_scale = None
    return compute(rows, asof, day_lows=day_lows, price_scale=price_scale, day_highs=day_highs)


# The READ-HORIZON declaration (``signals/horizons.py``).
# - ``fact_insider_txn`` is UNBOUNDED (``None``) on purpose: ``compute`` uses "no rows at all" to mean
#   "no Form 4 ingested -> render nothing (the panel's '—')" versus "rows, but none in the window ->
#   0/0". A floor would collapse the two for a name whose only filings are older than it, so this
#   member keeps the whole display PIT's insider read unbounded.
# - ``fact_price_eod`` at the trailing window: the bars feed ONLY the day-low map for the buys inside
#   ``(asof - WINDOW_DAYS, asof]``, so a bar older than the window is never consulted.
HORIZONS: dict[str, int | None] = {"fact_insider_txn": None, "fact_price_eod": WINDOW_DAYS}


MEMBER = register_display_member(
    DisplayMember(name=MEMBER_NAME, compute=display, horizons=HORIZONS)
)
