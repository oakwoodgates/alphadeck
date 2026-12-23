"""As-of overlay helpers for the Scoreboard drawer chart: per-bar SMAs and dated events.

``annotate_sma`` is pure over the caller's as-of-capped bars. The event reads (insider buys and
sales, 8-Ks, 13D/G filings) go through the bitemporal ``as_of`` with ``clock`` and ``known_at``
gating them (invariant #1); each event sits at ``valid_from``. Every stored row in the window is
returned: a row the call screens out is labeled, never dropped (WB#2, invariant #9). The
"ingested" date is bookkeeping, never the gate.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from db.bitemporal import as_of
from db.public_clock import INGESTED_COL, Clock
from domain.config import DEFAULT_CONFIG
from domain.insider_internal_transfers import transfer_with
from domain.insider_joint_reports import display_name
from domain.insider_private_purchases import private_purchase_note
from domain.market_time import market_date_of
from signals import activist_stake
from signals.display.insider_flow import BUY, SELL, _screen
from signals.insider_sell import _FOREIGN, _SELF
from signals.insider_sell import _screen as _sell_screen

# Warm-up buffer read BEHIND the window start so the leftmost returned bar carries an honest SMA200
# (needs ~200 prior TRADING days; 300 calendar days ≈ 205-215 trading days clears it). A young security
# or a short ingested history simply yields ``None`` at the left — the gap is honest, not padded.
SMA_WARMUP_DAYS = 300
SMA_WINDOWS: tuple[int, ...] = (50, 200)

# The overlay's relevance floor: events from long before the thesis existed are off-story. Not a
# recall cut (invariant #9): the excluded events are pre-thesis. See ``universe_floor``.
UNIVERSE_LOOKBACK_DAYS = 365


def _market_date(at: datetime | date) -> date:
    """The market-time calendar date (ET) for a stored instant (aware ``datetime`` -> ``market_date_of``);
    a naive ``datetime`` falls back to ``.date()`` and a bare ``date`` passes through unchanged."""
    if isinstance(at, datetime):
        return market_date_of(at) if at.tzinfo is not None else at.date()
    return at


def _ingested(row: dict[str, Any]) -> date:
    """Our INGEST date for a row — the "ingested" line (bookkeeping: were we late?). On a public-clock read
    ``recorded_at`` carries the row's PUBLIC instant and the honest ingest instant rides as ``ingested_at``
    (``db.public_clock``); on the live (record-clock) read ``recorded_at`` IS the ingest instant."""
    return _market_date(row.get(INGESTED_COL) or row["recorded_at"])


def _f(x: Any) -> float | None:
    """Coerce a nullable numeric column (``Decimal``/``None``) to ``float``/``None`` (the prices twin)."""
    return float(x) if x is not None else None


def thesis_created_at(conn: psycopg.Connection, thesis_id: UUID) -> date:
    """The thesis's ``created_at`` DATE (the ``thesis`` table is single-row operational, not bitemporal).
    Read directly here — ``get_thesis_or_404`` returns the domain ``Thesis`` (which carries no ``created_at``),
    so the router pulls the one column it needs for the relevance floor without widening the domain model.
    The row exists (the caller already loaded the thesis)."""
    with conn.cursor() as cur:
        cur.execute("SELECT created_at FROM thesis WHERE id = %s", [thesis_id])
        row = cur.fetchone()
    return _market_date(row["created_at"])


def security_issuer_name(
    conn: psycopg.Connection, tenant_id: UUID, security_id: UUID
) -> str | None:
    """The security's ``security_master`` name, the self-filing screen's name-fallback input.
    ``None`` (missing row or name) disables the name fallback; missing identity is never "self"."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT name FROM security_master WHERE tenant_id = %s AND id = %s",
            [tenant_id, security_id],
        )
        row = cur.fetchone()
    return row["name"] if row else None


def universe_floor(created_at: date, first_bar: date | None) -> date:
    """The overlay event floor: ``max(created_at − 365d, first_bar)``. A thesis older than its price
    history floors at the first bar (nothing to plot before we have prices); a thesis younger than its
    history floors at ``created_at − 365d`` (a year of run-up, not the whole tape). ``first_bar`` None
    (no bars yet) → the created floor stands. Pure."""
    created_floor = created_at - timedelta(days=UNIVERSE_LOOKBACK_DAYS)
    return created_floor if first_bar is None else max(created_floor, first_bar)


_UNSET: Any = object()


def annotate_sma(bars: list[dict[str, Any]], windows: tuple[int, ...] = SMA_WINDOWS) -> list[dict]:
    """Annotate each bar with trailing simple moving averages of ``close``. Pure.

    ``bars`` must be ascending with a numeric ``close``. For each window ``w``, ``sma{w}`` is the
    mean of the trailing ``w`` closes including the bar, or ``None`` with fewer than ``w`` (never
    back-padded). Returns new dicts; the input is untouched.
    """
    n = len(bars)
    prefix: list[float] = [0.0] * (n + 1)
    for i, b in enumerate(bars):
        prefix[i + 1] = prefix[i] + b["close"]
    window_keys = tuple((w, f"sma{w}") for w in windows)
    out: list[dict] = []
    for i, b in enumerate(bars):
        row = dict(b)
        end_idx = i + 1
        for w, key in window_keys:
            row[key] = (prefix[end_idx] - prefix[end_idx - w]) / w if end_idx >= w else None
        out.append(row)
    return out


def episode_insider_buys(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    security_id: UUID,
    start: date,
    end: date,
    asof: date,
    known_at: datetime,
    day_lows: dict[date, float],
    clock: Clock = "record",
    price_scale: Callable[[date], float] | None = None,
    issuer_name: Any = _UNSET,
    rows: list[dict[str, Any]] | None = None,
    day_highs: dict[date, float] | None = None,
) -> list[dict[str, Any]]:
    """The window's code-P insider buys (``start <= valid_from <= end``), as of ``asof`` and
    ``known_at``, each classified by the display rail's ``_screen`` into ``character``. Set-aside
    buys are returned tagged, never dropped. ``d`` is the transaction date, ``disclosed`` the SEC
    acceptance date (``None`` when unresolved), ``ingested`` our ingest date. Sorted by ``d`` then
    ``ingested``. ``rows`` replaces the read when given.
    """
    resolved_issuer = (
        security_issuer_name(conn, tenant_id, security_id) if issuer_name is _UNSET else issuer_name
    )
    txn_rows = (
        as_of(
            conn,
            "fact_insider_txn",
            security_id=security_id,
            asof=asof,
            known_at=known_at,
            tenant_id=tenant_id,
            clock=clock,
        )
        if rows is None
        else rows
    )
    buys: list[dict[str, Any]] = []
    for r in txn_rows:
        if r.get("txn_code") != BUY:  # code 'P' — open-market OR private purchase
            continue  # quiet: not a purchase; the sells overlay takes code S
        vf: date = r["valid_from"]
        if vf < start or vf > end:  # position window (end bounds a matured, past-exit episode)
            continue  # quiet: outside the position's window
        # the filer's own words: a located private-purchase passage (display only — the buy still counts)
        note = private_purchase_note(r, txn_rows)
        buys.append(
            {
                "d": vf,
                # a trade several persons reported rides ONCE, named for all of them (joint report)
                "insider_name": display_name(r),
                "insider_role": r.get("insider_role"),
                "shares": _f(r.get("shares")),
                "usd": _f(r.get("usd")),
                "aff_10b5_1": r.get("aff_10b5_1"),
                # two honest clocks: disclosed = the real SEC acceptance date (accepted), None when
                # unresolved (#9 fallback -> the FE's "ingested" line); ingested = our recorded_at
                "disclosed": _market_date(r["accepted"]) if r.get("accepted") else None,
                "ingested": _ingested(r),
                # the buy's server-classified character (deterministic field predicates, #3);
                # set-asides ride grayed-and-labeled instead of hidden (WB#2)
                "character": _screen(r, day_lows, resolved_issuer, price_scale, day_highs),
                # an internal transfer's counterparties (the read's tag) — None on every other buy
                "transfer_with": list(transfer_with(r)) or None,
                "private_passage": note.passage if note else None,
                "private_counterparty": note.counterparty if note else None,
            }
        )
    # sort by transaction date, tiebreak on ingested (always present; disclosed can be NULL)
    buys.sort(key=lambda b: (b["d"], b["ingested"]))
    return buys


# The sell-character WIRE values (``schemas_api.InsiderSellOut.character``). The screen's internal
# buckets ship verbatim except the two whose short names would be cryptic on a public contract,
# mapped to the buy side's vocabulary. A test (``tests/scoreboard/test_overlays.py``) proves every
# ``_screen`` bucket lands inside the schema's Literal, so a new bucket fails there, not as a 500.
_SELL_CHARACTER_WIRE: dict[str, str] = {_SELF: "self_filing", _FOREIGN: "foreign_ordinary"}


def sell_character_wire(bucket: str) -> str:
    """The wire value for a sell-screen bucket (identity except ``self``/``foreign`` — see the map)."""
    return _SELL_CHARACTER_WIRE.get(bucket, bucket)


def episode_insider_sells(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    security_id: UUID,
    start: date,
    end: date,
    asof: date,
    known_at: datetime,
    day_lows: dict[date, float],
    clock: Clock = "record",
    price_scale: Callable[[date], float] | None = None,
    issuer_name: Any = _UNSET,
    rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The window's code-S insider sales, the sell mirror of ``episode_insider_buys``. Each sale's
    ``character`` is the call side's ``signals.insider_sell._screen`` bucket, mapped by
    ``sell_character_wire``; every row is returned. The screen runs with ``DEFAULT_CONFIG``, so
    non-default insider dials could make these labels drift from the call's screens.
    """
    resolved_issuer = (
        security_issuer_name(conn, tenant_id, security_id) if issuer_name is _UNSET else issuer_name
    )
    txn_rows = (
        as_of(
            conn,
            "fact_insider_txn",
            security_id=security_id,
            asof=asof,
            known_at=known_at,
            tenant_id=tenant_id,
            clock=clock,
        )
        if rows is None
        else rows
    )
    sells: list[dict[str, Any]] = []
    for r in txn_rows:
        if r.get("txn_code") != SELL:  # code 'S' only — the buy overlay owns code P
            continue  # quiet: not a sale; the buys overlay takes code P
        vf: date = r["valid_from"]
        if vf < start or vf > end:  # position window (end bounds a matured, past-exit episode)
            continue  # quiet: outside the position's window
        sells.append(
            {
                "d": vf,
                # a trade several persons reported rides ONCE, named for all of them (joint report)
                "insider_name": display_name(r),
                "insider_role": r.get("insider_role"),
                "shares": _f(r.get("shares")),
                "usd": _f(r.get("usd")),
                "aff_10b5_1": r.get("aff_10b5_1"),
                "disclosed": _market_date(r["accepted"]) if r.get("accepted") else None,
                "ingested": _ingested(r),
                # the CALL-side screen bucket (deterministic field predicates, #3), wire-mapped;
                # screened rows ride grayed-and-labeled instead of hidden (WB #2)
                "character": sell_character_wire(
                    _sell_screen(r, day_lows, resolved_issuer, DEFAULT_CONFIG, price_scale)
                ),
                # an internal transfer's counterparties (the read's tag) — None on every other sale
                "transfer_with": list(transfer_with(r)) or None,
            }
        )
    sells.sort(key=lambda s: (s["d"], s["ingested"]))
    return sells


def episode_insider_rows(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    security_id: UUID,
    asof: date,
    known_at: datetime,
    clock: Clock = "record",
) -> list[dict[str, Any]]:
    """The company's insider transactions in one point-in-time view: the single read a request shares between
    the buy ledger, the sell ledger and the 13D holder screen. A caller hands the rows on only to a function it
    calls with the SAME tenant, security, ``asof``, ``known_at`` and ``clock``; no consumer mutates them.
    """
    return as_of(
        conn,
        "fact_insider_txn",
        security_id=security_id,
        asof=asof,
        known_at=known_at,
        tenant_id=tenant_id,
        clock=clock,
    )


def episode_insider_overlays(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    security_id: UUID,
    start: date,
    end: date,
    asof: date,
    known_at: datetime,
    day_lows: dict[date, float],
    clock: Clock = "record",
    price_scale: Callable[[date], float] | None = None,
    day_highs: dict[date, float] | None = None,
    rows: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load ``fact_insider_txn`` and ``security_master.name`` ONCE and return ``(buys, sells)``. ``rows``
    are the same view's rows already loaded by ``episode_insider_rows`` (absent = read them here).
    """
    issuer_name = security_issuer_name(conn, tenant_id, security_id)
    if rows is None:
        rows = episode_insider_rows(
            conn,
            tenant_id=tenant_id,
            security_id=security_id,
            asof=asof,
            known_at=known_at,
            clock=clock,
        )
    buys = episode_insider_buys(
        conn,
        tenant_id=tenant_id,
        security_id=security_id,
        start=start,
        end=end,
        asof=asof,
        known_at=known_at,
        day_lows=day_lows,
        clock=clock,
        price_scale=price_scale,
        issuer_name=issuer_name,
        rows=rows,
        day_highs=day_highs,
    )
    sells = episode_insider_sells(
        conn,
        tenant_id=tenant_id,
        security_id=security_id,
        start=start,
        end=end,
        asof=asof,
        known_at=known_at,
        day_lows=day_lows,
        clock=clock,
        price_scale=price_scale,
        issuer_name=issuer_name,
        rows=rows,
    )
    return buys, sells


def episode_corporate_events(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    security_id: UUID,
    start: date,
    end: date,
    asof: date,
    known_at: datetime,
    clock: Clock = "record",
) -> list[dict[str, Any]]:
    """The window's stored 8-K filings, every one, as of ``asof`` and ``known_at``. ``items`` is
    ``None`` while unresolved at ``known_at``. ``url`` is the row's ``source_ref``. No item cut
    here: loudness is a display concern, and a cut would be a silent filter (invariant #9).
    """
    rows = as_of(
        conn,
        "fact_corporate_event",
        security_id=security_id,
        asof=asof,
        known_at=known_at,
        tenant_id=tenant_id,
        clock=clock,
    )
    events: list[dict[str, Any]] = []
    for r in rows:
        vf: date = r["valid_from"]
        if vf < start or vf > end:
            continue  # quiet: outside the position's window
        items = r.get("items")
        events.append(
            {
                "d": vf,
                "form": r["form"],
                # None = not-yet-resolved — shipped as null, rendered honestly, never dropped (#9)
                "items": list(items) if items is not None else None,
                "url": r["source_ref"],
                "ingested": _ingested(r),
            }
        )
    events.sort(key=lambda e: (e["d"], e["ingested"]))
    return events


def episode_activist_stakes(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    security_id: UUID,
    start: date,
    end: date,
    asof: date,
    known_at: datetime,
    clock: Clock = "record",
    insider_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The window's stored 13D/G-family filings, every one (13G and amendments included), as of
    ``asof`` and ``known_at``. Unresolved filer identity is ``None``, the row kept. ``holder``
    labels a 13D original the call's ``signals.activist_stake.holder_screen`` sets aside; ``None``
    otherwise. Form 4 rows are read only when that screen needs them and ``insider_rows`` is absent.
    """
    rows = as_of(
        conn,
        "fact_activist_stake",
        security_id=security_id,
        asof=asof,
        known_at=known_at,
        tenant_id=tenant_id,
        clock=clock,
    )
    screened: dict[str, dict[str, Any]] = {}
    if DEFAULT_CONFIG.activist_affiliate_screen and any(
        activist_stake.is_13d_original(r["form"]) and start <= r["valid_from"] <= end for r in rows
    ):
        if insider_rows is None:
            insider_rows = episode_insider_rows(
                conn,
                tenant_id=tenant_id,
                security_id=security_id,
                asof=asof,
                known_at=known_at,
                clock=clock,
            )
        screened = activist_stake.holder_screen(rows, insider_rows, asof, DEFAULT_CONFIG)
    stakes: list[dict[str, Any]] = []
    for r in rows:
        vf: date = r["valid_from"]
        if vf < start or vf > end:
            continue  # quiet: outside the position's window
        stakes.append(
            {
                "d": vf,
                "form": r["form"],
                "filer_name": r.get("filer_name"),  # None = identity unresolved — kept (#9)
                "filer_cik": r.get("filer_cik"),
                "pct_owned": _f(r.get("pct_owned")),  # structured-era only; None = unparsed
                "url": r["source_ref"],
                "ingested": _ingested(r),
                # "control holder" / "insider" = set aside by the call's holder screen; None otherwise
                "holder": screened.get(r["accession"], {}).get("holder"),
            }
        )
    stakes.sort(key=lambda s: (s["d"], s["ingested"]))
    return stakes
