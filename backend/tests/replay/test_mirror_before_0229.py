"""A replay mirror exported before migration 0229 still opens and reads its share counts.

0229 added ``count_basis_date`` and ``ads_ratio_read_on`` to ``fact_shares_outstanding``, a mirrored table (the export
reads ``SELECT *``), so a mirror written before it has neither column. ``connect_mirror`` builds each table from its
Parquet file as written, and every cap reader takes the columns with ``.get``, so such a mirror reads a share count
exactly as before: the new rules see NULL and keep today's. The old mirror is simulated by rewriting a fresh export's
share file without the two columns (as 0222's columns were absent from the mirrors before it). DB-backed.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from fractions import Fraction

import pyarrow.parquet as pq

from db.session import DEFAULT_TENANT_ID
from domain import ads
from ingest.shares import ingest_shares_outstanding
from replay.export import export_snapshot
from replay.pit import ReplayPointInTimeData, connect_mirror

SHARES = "fact_shares_outstanding"
NEW_COLUMNS = ("count_basis_date", "ads_ratio_read_on")


def test_a_mirror_without_the_0229_columns_opens_and_reads_the_count(db, security_id, tmp_path):
    ingest_shares_outstanding(
        db,
        security_id,
        shares=39_165_806,
        source="annual-cover",
        source_ref="https://example.invalid/20f",
        event_date=date(2025, 12, 31),
        ratified_by="auto",
        ads_ratio=2,
        ads_ratio_status="known",
        ads_ratio_read_on=date(2026, 4, 15),
        filing_accepted=datetime(2026, 4, 15, 20, 0, tzinfo=timezone.utc),
        tenant_id=DEFAULT_TENANT_ID,
    )
    db.commit()
    out = tmp_path / "mirror"
    export_snapshot(db, out, clock="record", workspace=DEFAULT_TENANT_ID)
    file = out / f"{SHARES}.parquet"
    fresh = pq.read_table(file)
    assert set(NEW_COLUMNS) <= set(fresh.column_names)  # a new export carries them

    # the mirror as an export before 0229 wrote it: the same rows, without the two columns
    pq.write_table(fresh.drop_columns(list(NEW_COLUMNS)), file)
    con = connect_mirror(out)
    try:
        pit = ReplayPointInTimeData(
            con,
            asof=date(2026, 11, 27),
            known_at=datetime(
                2100, 1, 1, tzinfo=timezone.utc
            ),  # the row is written now (recorded_at)
            workspace=DEFAULT_TENANT_ID,
        )
        # no detector reads share counts, so the mirror view has no named accessor: the one as-of read every
        # accessor shares
        [row] = pit._as_of(SHARES, "security_id", security_id)
    finally:
        con.close()
    assert not set(NEW_COLUMNS) & set(row)
    assert float(row["shares"]) == 39_165_806 and row["ads_ratio_status"] == "known"
    # the cap's rules read the missing columns as NULL: today's result
    assert ads.ads_divisor(row, [], date(2026, 11, 27)).divisor == 2
    assert ads.count_scale(row, [], date(2026, 11, 27)).k == Fraction(1)
    assert ads.ratio_of(row) == Decimal(2)
