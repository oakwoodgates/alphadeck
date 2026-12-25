"""Protect a bar stored from Massive.com, and keep Yahoo's answer for its session beside it.

A session is protected while ``price_protect_massive`` is on and its newest stored version is a
Massive.com fill (``price_bar_fill``). Yahoo's answers go to ``price_bar_vendor_read``, append-only;
this module is its one writer. A rescaled version has no fill row, so its session is not protected.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import psycopg

from domain.settings import get_settings
from ingest.prices.restatement import restated_old


class ProtectedBar(ValueError):
    """A writer tried to replace a protected bar. The message is a fixed phrase and a count: the run record
    and Admin store it."""

    def __init__(self, bars: int) -> None:
        super().__init__(f"refused: would replace protected Massive.com bars ({bars})")


def protecting() -> bool:
    """Is the protection switched on?"""
    return get_settings().price_protect_massive


def protected_closes(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID
) -> dict[date, Decimal]:
    """The protected sessions of one company and the Massive.com close stored for each. Empty, with no
    query, while the protection is off."""
    if not protecting():
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT p.d, p.close FROM price_bar_fill f JOIN fact_price_eod p "
            "ON p.tenant_id = f.tenant_id AND p.security_id = f.security_id AND p.d = f.d "
            "AND p.recorded_at = f.bar_recorded_at "
            "WHERE f.tenant_id = %s AND f.security_id = %s AND NOT EXISTS ("
            "SELECT 1 FROM fact_price_eod n WHERE n.tenant_id = p.tenant_id "
            "AND n.security_id = p.security_id AND n.d = p.d AND n.recorded_at > p.recorded_at)",
            (tenant_id, security_id),
        )
        return {r["d"]: r["close"] for r in cur.fetchall()}


def refuse_protected(
    conn: psycopg.Connection, security_id: UUID, days: Collection[date], *, tenant_id: UUID
) -> None:
    """Raise ``ProtectedBar`` when any of ``days`` is protected."""
    if not days:
        return
    if hit := set(days) & set(protected_closes(conn, security_id, tenant_id=tenant_id)):
        raise ProtectedBar(len(hit))


def record_vendor_reads(
    conn: psycopg.Connection,
    security_id: UUID,
    bars: Sequence[Mapping],
    *,
    tenant_id: UUID,
    recorded_at: datetime | None = None,
) -> int:
    """Append Yahoo's answer for each protected session its live pull ``bars`` covers; returns the rows
    added. A session gets one row the first time, a blank included, then a row only for a priced answer
    past the restatement tolerance of the last priced one. The caller owns the transaction and passes
    settled bars only."""
    closes = protected_closes(conn, security_id, tenant_id=tenant_id) if bars else {}
    if not closes:
        return 0
    served = {b["d"]: b for b in bars}
    since = min(served)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (d) d, close, volume FROM price_bar_vendor_read "
            "WHERE tenant_id = %s AND security_id = %s "
            "ORDER BY d, (close IS NULL), recorded_at DESC",
            (tenant_id, security_id),
        )
        last = {r["d"]: r for r in cur.fetchall()}  # the newest priced row, else the blank one
        added = 0
        for d in sorted(d for d in closes if d >= since):
            bar, prior = served.get(d), last.get(d)
            if bar is None:
                if prior is not None:
                    continue  # quiet: Yahoo's silence is no news once an answer is on record
                close = volume = None
            else:
                if (
                    prior is not None
                    and prior["close"] is not None
                    and not restated_old(bar, prior)
                ):
                    continue  # quiet: the same answer as the last one on record
                close, volume = bar["close"], bar.get("volume")
            cur.execute(
                "INSERT INTO price_bar_vendor_read "
                "(tenant_id, security_id, d, close, volume, massive_close, recorded_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, coalesce(%s::timestamptz, now()))",
                (tenant_id, security_id, d, close, volume, closes[d], recorded_at),
            )
            added += 1
    return added
