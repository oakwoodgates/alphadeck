"""The split list's ADR-termination set-aside through the pipeline (steward platform plan W4, S4):
``backfill_splits.with_adr_termination`` reads the filings through the run's EDGAR client (cache only) and the stored
tape from the database, then asks ``domain.splits.adr_termination_reason``.

The filings are AZN's own: its 6-K of 2026-01-20 (``tests/fixtures/splits/w4_azn``, the full submission as EDGAR
serves it: "... its American Depositary Shares ..., representing AstraZeneca's ordinary shares ... on a two-for-one
basis") and its 20-F of 2026-02-24 (the cleaned cut in ``fixtures/sec_extractor/annual/w4-2026-11-30``: "... the
American Depositary Receipt (ADR) programme was terminated on February 2, 2026"). The bars are a CONTRACT input, not
AZN's prints: a tape that stays put (x1.02, the step the steward read on Splits) and one that steps x2. DB-backed.
"""

from __future__ import annotations

import shutil
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from db.session import DEFAULT_TENANT_ID
from domain.splits import (
    ADR_TERMINATION_ASIDE,
    STATUS_NEEDS_REVIEW,
    STATUS_REJECTED,
    PolygonEvidence,
    decide,
)
from ingest.edgar.client import EdgarClient
from pipeline import backfill_splits as bf

FX = Path(__file__).resolve().parent.parent / "fixtures"
CIK = "0000901832"
TEN_K = ("0001104659-26-019130", "azn-20251231x20f.htm")
SIX_K = "0001654954-26-000464"
FIRST = date(2026, 2, 2)
POLY = PolygonEvidence(
    id="azn-2026-02-02",
    ticker="AZN",
    execution_date=FIRST,
    split_from=Decimal(2),
    split_to=Decimal(1),
    adjustment_type="reverse_split",
)
REFS = {
    TEN_K[0]: bf.FilingRef(TEN_K[0], "20-F", date(2026, 2, 24), None, primary=TEN_K[1]),
    SIX_K: bf.FilingRef(SIX_K, "6-K", date(2026, 1, 20), None),
}


def _cache(tmp_path: Path) -> Path:
    root = tmp_path / "edgar"
    (root / "forms" / TEN_K[0]).mkdir(parents=True)
    (root / "forms" / SIX_K).mkdir(parents=True)
    shutil.copy(
        FX / "sec_extractor" / "annual" / "w4-2026-11-30" / "AZN-20f.txt",
        root / "forms" / TEN_K[0] / TEN_K[1],
    )
    shutil.copy(FX / "splits" / "w4_azn" / f"{SIX_K}.txt", root / "forms" / SIX_K / f"{SIX_K}.txt")
    return root


def _member(db, step: float) -> bf.Member:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, "AZN", CIK, "2025-01-01"),
        )
        for d, close, served in (
            (date(2026, 1, 30), 100.0, datetime(2026, 1, 31, 2, tzinfo=timezone.utc)),
            (FIRST, 100.0 * step, datetime(2026, 2, 3, 2, tzinfo=timezone.utc)),
        ):
            cur.execute(
                "INSERT INTO fact_price_eod (tenant_id, security_id, d, close, volume, valid_from, recorded_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (DEFAULT_TENANT_ID, sid, d, close, 5_000_000, d, served),
            )
    db.commit()
    return bf.Member(
        tenant_id=DEFAULT_TENANT_ID, security_id=sid, ticker="AZN", price_symbol=None, cik=CIK
    )


def _decide(db, tmp_path, step: float):
    m = _member(db, step)
    reader = bf.SecReader(EdgarClient(cache_dir=_cache(tmp_path), allow_live=False))
    d = decide(POLY, [], asof=date(2026, 11, 30))
    assert d.status == STATUS_NEEDS_REVIEW  # Massive.com only
    return bf.with_adr_termination(db, reader, m, d, POLY, [], REFS)


def test_azn_is_set_aside_when_the_stored_tape_stays_put(db, tmp_path):
    out = _decide(db, tmp_path, 1.02)
    assert out.status == STATUS_REJECTED
    assert out.note.startswith(ADR_TERMINATION_ASIDE)
    assert "programme was terminated on February 2, 2026" in out.note
    assert "on a 2-for-1 basis" in out.note and "x1.02" in out.note
    assert (out.ratio_from, out.ratio_to, out.effective_date) == (Decimal(2), Decimal(1), FIRST)


def test_a_tape_that_steps_keeps_it_in_review(db, tmp_path):
    out = _decide(db, tmp_path, 2.0)
    assert out.status == STATUS_NEEDS_REVIEW and ADR_TERMINATION_ASIDE not in out.note


def test_an_unreadable_filing_reads_no_termination(db, tmp_path):
    """A cache without the 20-F: the termination sentence is never located, so the row waits for the steward."""
    m = _member(db, 1.02)
    root = _cache(tmp_path)
    shutil.rmtree(root / "forms" / TEN_K[0])
    reader = bf.SecReader(EdgarClient(cache_dir=root, allow_live=False))
    d = decide(POLY, [], asof=date(2026, 11, 30))
    out = bf.with_adr_termination(db, reader, m, d, POLY, [], REFS)
    assert out.status == STATUS_NEEDS_REVIEW
