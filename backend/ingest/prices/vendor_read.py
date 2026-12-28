"""Protect a bar stored from Massive.com, and keep Yahoo's answer for its session beside it.

A session is protected while ``protecting`` and its newest stored version is a Massive.com fill
(``price_bar_fill``). Yahoo's answers go to ``price_bar_vendor_read``, append-only;
this module is its one writer. A rescaled fill keeps its fill row (``carry_fills``, switch on or off),
so it stays Massive.com's and stays protected.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any
from uuid import UUID

import psycopg

from domain.settings import get_settings
from ingest.prices.protected_scale import YahooRead
from ingest.prices.restatement import CLOSE_TOL, restated_old


class ProtectedBar(ValueError):
    """A writer tried to replace a protected bar. The message is a fixed phrase and a count: the run record
    and Admin store it."""

    def __init__(self, bars: int) -> None:
        super().__init__(f"refused: would replace protected Massive.com bars ({bars})")


def protecting() -> bool:
    """Is the protection on: by its own switch, or because Massive.com is the session source?"""
    s = get_settings()
    return s.price_protect_massive or s.price_session_source == "massive"


def as_decimal(k: Fraction | Decimal) -> Decimal:
    """A scale at the 34 digits the split repair multiplies by."""
    with localcontext() as ctx:
        ctx.prec = 34
        return k if isinstance(k, Decimal) else Decimal(k.numerator) / Decimal(k.denominator)


def protected_bars(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    tenant_id: UUID,
    days: Collection[date] | None = None,
) -> dict[date, dict[str, Any]]:
    """The protected sessions of one company (of ``days``, when given): each stored Massive.com bar (OHLCV), its
    ``recorded_at`` and the split ``factor`` its fill row says it carries. Empty, with no query, while the
    protection is off."""
    if not protecting():
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT p.d, p.open, p.high, p.low, p.close, p.volume, p.recorded_at, f.factor "
            "FROM price_bar_fill f JOIN fact_price_eod p "
            "ON p.tenant_id = f.tenant_id AND p.security_id = f.security_id AND p.d = f.d "
            "AND p.recorded_at = f.bar_recorded_at "
            "WHERE f.tenant_id = %s AND f.security_id = %s "
            "AND (%s::date[] IS NULL OR f.d = ANY(%s::date[])) AND NOT EXISTS ("
            "SELECT 1 FROM fact_price_eod n WHERE n.tenant_id = p.tenant_id "
            "AND n.security_id = p.security_id AND n.d = p.d AND n.recorded_at > p.recorded_at)",
            (tenant_id, security_id, *[None if days is None else sorted(days)] * 2),
        )
        return {r["d"]: dict(r) for r in cur.fetchall()}


def protected_closes(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID
) -> dict[date, Decimal]:
    """The protected sessions of one company and the Massive.com close stored for each."""
    return {
        d: r["close"] for d, r in protected_bars(conn, security_id, tenant_id=tenant_id).items()
    }


def stored_fill(
    conn: psycopg.Connection, security_id: UUID, d: date, *, tenant_id: UUID
) -> dict[str, Any] | None:
    """The fill row (``vendor_symbol``, ``factor``, ``reason``) of the session's newest stored version;
    ``None`` when that version is not Massive.com's."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT f.vendor_symbol, f.factor, f.reason FROM price_bar_fill f "
            "WHERE f.tenant_id = %(t)s AND f.security_id = %(s)s AND f.d = %(d)s AND f.bar_recorded_at = ("
            "SELECT max(p.recorded_at) FROM fact_price_eod p "
            "WHERE p.tenant_id = %(t)s AND p.security_id = %(s)s AND p.d = %(d)s)",
            {"t": tenant_id, "s": security_id, "d": d},
        )
        return cur.fetchone()


def carry_fills(
    conn: psycopg.Connection,
    security_id: UUID,
    moved: Mapping[date, tuple[datetime, Fraction | Decimal]],
    *,
    tenant_id: UUID,
    recorded_at: datetime | None = None,
) -> int:
    """Copy each fill row onto the version that rescales its bar, AFTER that version was written (stamped
    ``recorded_at``; ``None`` = the transaction's ``now()``). ``moved``: date -> (the ``recorded_at`` of the
    version it was made from, what its prices were multiplied by). A version Massive.com did not fill has no
    row to copy. Returns the rows added."""
    if not moved:
        return 0
    added = 0
    with conn.cursor() as cur:
        cur.execute(
            "SELECT d, bar_recorded_at, factor FROM price_bar_fill "
            "WHERE tenant_id = %s AND security_id = %s AND d = ANY(%s)",
            (tenant_id, security_id, list(moved)),
        )
        for r in cur.fetchall():
            stamp, by = moved[r["d"]]
            if r["bar_recorded_at"] != stamp:
                continue  # quiet: it explains another version of the bar
            with localcontext() as ctx:
                ctx.prec = 34
                factor = r["factor"] * as_decimal(by)
            cur.execute(
                "INSERT INTO price_bar_fill (tenant_id, security_id, d, bar_recorded_at, source, "
                "vendor_symbol, raw_close, raw_volume, factor, reason) "
                "SELECT f.tenant_id, f.security_id, f.d, (SELECT recorded_at FROM fact_price_eod p "
                "WHERE p.tenant_id = f.tenant_id AND p.security_id = f.security_id AND p.d = f.d "
                "AND p.recorded_at = coalesce(%s::timestamptz, now())), "
                "f.source, f.vendor_symbol, f.raw_close, f.raw_volume, %s, f.reason "
                "FROM price_bar_fill f WHERE f.tenant_id = %s AND f.security_id = %s AND f.d = %s "
                "AND f.bar_recorded_at = %s",
                (recorded_at, factor, tenant_id, security_id, r["d"], stamp),
            )
            added += cur.rowcount
    return added


def last_reads(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID, since: date | None = None
) -> dict[date, YahooRead]:
    """Yahoo's newest priced answer on record per session (from ``since`` on), with the Massive.com close beside
    it."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (d) d, close, massive_close FROM price_bar_vendor_read "
            "WHERE tenant_id = %s AND security_id = %s AND close > 0 AND massive_close > 0 "
            "AND d >= coalesce(%s::date, '-infinity') ORDER BY d, recorded_at DESC",
            (tenant_id, security_id, since),
        )
        return {
            r["d"]: YahooRead(float(r["close"]), float(r["massive_close"])) for r in cur.fetchall()
        }


def refuse_protected(
    conn: psycopg.Connection, security_id: UUID, days: Collection[date], *, tenant_id: UUID
) -> None:
    """Raise ``ProtectedBar`` when any of ``days`` is protected."""
    if not days:
        return
    if hit := protected_bars(conn, security_id, tenant_id=tenant_id, days=days):
        raise ProtectedBar(len(hit))


def record_vendor_reads(
    conn: psycopg.Connection,
    security_id: UUID,
    bars: Sequence[Mapping],
    *,
    tenant_id: UUID,
    recorded_at: datetime | None = None,
    scales: Mapping[date, Fraction | None] | None = None,
) -> tuple[int, int]:
    """Append Yahoo's answers for the protected sessions its live pull ``bars`` (settled only) covers;
    returns ``(rows added, priced answers left out)``. Both closes of a row are on the scale Yahoo answered
    on, so later splits never part them. ``scales``: that scale over the stored bar's; ``None`` = not
    settled, left out until a later pull."""
    # one row the first time, a blank included; then only a priced answer, when either close moved
    closes = protected_closes(conn, security_id, tenant_id=tenant_id) if bars else {}
    if not closes:
        return 0, 0
    served = {b["d"]: b for b in bars}
    since = min(served)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (d) d, close, volume, massive_close FROM price_bar_vendor_read "
            "WHERE tenant_id = %s AND security_id = %s AND d >= %s "
            "ORDER BY d, (close IS NULL), recorded_at DESC",
            (tenant_id, security_id, since),
        )
        last = {r["d"]: r for r in cur.fetchall()}  # the newest priced row, else the blank one
        added = left_out = 0
        for d in sorted(d for d in closes if d >= since):
            bar, prior, massive = served.get(d), last.get(d), closes[d]
            if bar is None:
                if prior is not None:
                    continue  # quiet: Yahoo's silence is no news once an answer is on record
                close = volume = None
            else:
                scale = (scales or {}).get(d, Fraction(1))
                if scale is None:
                    left_out += 1
                    continue
                if scale != 1:
                    massive = massive * as_decimal(scale)
                if (
                    prior is not None
                    and prior["close"] is not None
                    and not restated_old(bar, prior)
                    and abs(massive - prior["massive_close"])
                    < Decimal(str(CLOSE_TOL)) * abs(prior["massive_close"])
                ):
                    continue  # quiet: the same answer as the last one on record
                close, volume = bar["close"], bar.get("volume")
            cur.execute(
                "INSERT INTO price_bar_vendor_read "
                "(tenant_id, security_id, d, close, volume, massive_close, recorded_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, coalesce(%s::timestamptz, now()))",
                (tenant_id, security_id, d, close, volume, massive, recorded_at),
            )
            added += 1
    return added, left_out
