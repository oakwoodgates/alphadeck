"""The per-security fund-shares leg (ETF net flow).

Only an ETF with a ticker is sampled. A re-sample of a stored ``(d, shares_out)`` appends nothing;
a changed count for the same ``d`` appends a new version. ``valid_from`` is the page's stated as-of
date and ``recorded_at`` the database default (invariant #1). A fund with no samplable source raises
``FundSharesUnavailable``, never a silent skip.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from domain.enums import InstrumentKind
from domain.security import Security
from ingest.funds.source import (
    FIRST_SOURCE_FAILED,
    FundSharesSource,
    FundSharesUnavailable,
    default_fund_source,
)


@dataclass(frozen=True)
class FundSharesResult:
    """The fund-shares leg's receipt: ``appended`` = a first sample for its ``d``; ``reversioned`` = a
    changed count re-stored for an already-sampled ``d`` (a restatement), the exceptional path.
    At most one of the two is 1 per run. ``first_source_failed``: why a backup source gave the sample.
    """

    appended: int
    reversioned: int
    first_source_failed: str | None = None

    @property
    def total(self) -> int:
        return self.appended + self.reversioned


def fund_shares_applies(sec: Security) -> bool:
    """Is this member an ETF with a ticker to sample? Reads identity, never a fact.

    Shared by the leg and the recency monitor, which cannot infer it from the stored edge: no
    samples is correct for an equity but means a dead sampler for an ETF."""
    return sec.instrument_kind == InstrumentKind.ETF and bool(sec.ticker)


def latest_shares_date(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID
) -> date | None:
    """The newest stored fund-shares sample date (``d``), or ``None``: the edge the recency monitor
    judges. Whether it is too old is decided elsewhere (``pipeline/tape_health.py``)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT max(d) AS d FROM fact_fund_shares WHERE tenant_id = %s AND security_id = %s",
            (tenant_id, security_id),
        )
        return cur.fetchone()["d"]


def stored_shares_for_day(
    conn: psycopg.Connection, security_id: UUID, d, *, tenant_id: UUID
) -> float | None:
    """The latest stored VERSION of the (security, d) sample — the compare basis for the incremental
    skip / re-version decision. Newest ``recorded_at`` wins (id the deterministic tiebreak): the SAME
    dedup the bitemporal as-of read applies, so the compare sees what a reader would."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT shares_out FROM fact_fund_shares "
            "WHERE tenant_id = %s AND security_id = %s AND d = %s "
            "ORDER BY recorded_at DESC, id DESC LIMIT 1",
            (tenant_id, security_id, d),
        )
        row = cur.fetchone()
    return float(row["shares_out"]) if row else None


def ingest_fund_shares_for_security(
    conn: psycopg.Connection,
    sec: Security,
    *,
    tenant_id: UUID,
    allow_live: bool = True,
    force_refresh: bool = False,
    source: FundSharesSource | None = None,
) -> FundSharesResult:
    """Sample this security's fund shares outstanding and store it (see the module docstring for the
    rules). A non-ETF or ticker-less member is a no-op that never constructs or calls the source.
    Reads the snapshot through the injected ``FundSharesSource`` (the seam); ``force_refresh`` makes
    the recurring path bypass a same-day cache hit. The caller owns the transaction."""
    if not fund_shares_applies(sec):  # the gate, shared with the recency monitor (above)
        return FundSharesResult(0, 0)
    src = source or default_fund_source()
    snap = src.get_snapshot(sec.ticker, allow_live=allow_live, force_refresh=force_refresh)
    if snap is None:
        # the composite raises with both stories; a bare adapter returning None lands here — the same
        # visible "no source" condition either way, never a quiet skip (#7/#9)
        raise FundSharesUnavailable(f"no samplable fund-shares source for {sec.ticker}")
    failed = snap.get(FIRST_SOURCE_FAILED)
    prior = stored_shares_for_day(conn, sec.id, snap["d"], tenant_id=tenant_id)
    # counts are integral; abs_tol 0.5 makes an integer-equal re-sample a skip while any real change
    # (creations/redemptions move whole creation units, >=~10k shares) re-versions
    if prior is not None and math.isclose(prior, float(snap["shares_out"]), abs_tol=0.5):
        # same (d, count) — an idempotent re-sample appends nothing
        return FundSharesResult(0, 0, failed)
    append_fact(
        conn,
        "fact_fund_shares",
        {
            "tenant_id": tenant_id,
            "security_id": sec.id,
            "d": snap["d"],
            "shares_out": snap["shares_out"],
            "source": snap["source"],
            "source_ref": snap["source_ref"],
            "valid_from": snap["d"],
        },
    )
    return FundSharesResult(1, 0, failed) if prior is None else FundSharesResult(0, 1, failed)
