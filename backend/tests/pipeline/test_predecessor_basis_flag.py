"""S31 PR 2 — the ``predecessor_share_basis`` data flag: a successor issuer whose predecessor's share counts the
share history holds out, read from the EDGAR cache on disk (``pipeline/predecessor_basis.py``) with the SAME pure judge
the fundamentals ingest applies (``ingest.edgar.lineage_facts.share_basis``).

Direct-input companyfacts under fictional 00019900xx CIKs on a tmp cache (no recorded companyfacts exists for a real
succession). Pinned: the flag's words and level (in doubt, no Cockpit cell), no flag on a proven basis or with a
document missing, the memo re-judging only a changed file, and the read over a real link in the database (and
none after its undo).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

from db.session import DEFAULT_TENANT_ID
from domain import data_flags as m
from ingest.edgar.lineage_facts import DIFFERS, UNPROVEN, BasisPair, ShareBasis
from pipeline import data_flags as df
from pipeline.predecessor_basis import read_bases
from repositories import predecessor_link_repo

CURRENT = "0001990041"
PRED = "0001990042"


def _doc(cik: str, shares: list[tuple[str, float, str, str]]) -> dict:
    rows = [{"end": e, "val": v, "filed": f, "accn": a, "form": "10-Q"} for e, v, f, a in shares]
    return {
        "cik": int(cik),
        "facts": {"us-gaap": {"CommonStockSharesOutstanding": {"units": {"shares": rows}}}},
    }


def _write(root: Path, cik: str, doc: dict) -> Path:
    path = root / "companyfacts" / f"CIK{int(cik):010d}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


PRED_DOC = _doc(PRED, [("2025-12-31", 1_000.0, "2026-02-20", "0001990042-26-000001")])


def test_the_flag_is_in_doubt_reaches_no_cell_and_names_both_filings():
    differs = ShareBasis(
        PRED,
        DIFFERS,
        BasisPair(
            "CommonStockSharesOutstanding",
            "2025-12-31",
            1_000.0,
            "0001990042-26-000001",
            500.0,
            "0001990041-26-000007",
        ),
    )
    f = df.share_basis_flag([differs], current_cik=CURRENT)
    assert f is not None
    assert (f.kind, f.level, f.columns) == (m.PREDECESSOR_SHARE_BASIS, m.IN_DOUBT, ())
    assert f.label == "predecessor share counts held out"
    assert "1,000 shares on 2025-12-31" in f.reason and "0001990041-26-000007" in f.reason
    assert [e.url for e in f.evidence] == [
        f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(PRED):010d}.json",
        f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(CURRENT):010d}.json",
    ]
    unproven = df.share_basis_flag([ShareBasis(PRED, UNPROVEN)])
    assert unproven is not None and "restates a share count" in unproven.reason
    assert df.share_basis_flag([]) is None


def test_read_bases_judges_the_cached_documents_and_memoizes_by_file_version(tmp_path):
    cur = _write(
        tmp_path,
        CURRENT,
        _doc(CURRENT, [("2026-09-30", 1_010.0, "2026-11-01", "0001990041-26-000007")]),
    )
    assert (
        read_bases(CURRENT, [PRED], cache_dir=tmp_path) == ()
    )  # the predecessor not cached: no flag
    _write(tmp_path, PRED, PRED_DOC)
    (held,) = read_bases(CURRENT, [PRED], cache_dir=tmp_path)
    assert held.status == UNPROVEN

    # the nightly re-pulls the successor's document and it now restates the predecessor's count: proven, no flag
    _write(
        tmp_path,
        CURRENT,
        _doc(
            CURRENT,
            [
                ("2026-09-30", 1_010.0, "2026-11-01", "0001990041-26-000007"),
                ("2025-12-31", 1_000.0, "2026-11-01", "0001990041-26-000007"),
            ],
        ),
    )
    st = cur.stat()
    os.utime(cur, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))  # a new file version
    assert read_bases(CURRENT, [PRED], cache_dir=tmp_path) == ()


def test_member_flags_carries_it_and_the_read_finds_a_real_link(db, tmp_path):
    _write(
        tmp_path,
        CURRENT,
        _doc(CURRENT, [("2026-09-30", 1_010.0, "2026-11-01", "0001990041-26-000007")]),
    )
    _write(tmp_path, PRED, PRED_DOC)
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, "SUCF", CURRENT, "2026-01-01"),
        )
    db.commit()
    assert df.predecessor_bases(db, [sid], cache_dir=tmp_path) == {}  # no link: nothing to judge

    link = predecessor_link_repo.link(
        db, sid, predecessor_cik=PRED, expected_successor=CURRENT, basis="test: steward confirmed"
    )
    db.commit()
    got = df.predecessor_bases(db, [sid], cache_dir=tmp_path)
    assert list(got) == [sid]
    held, current = got[sid]
    assert current == CURRENT and [b.status for b in held] == [UNPROVEN]

    from datetime import date

    flags = df.member_flags(
        sid,
        "SUCF",
        bars=[],
        split_rows=[],
        asof=date(2026, 12, 3),
        stale_days=10,
        held_bases=held,
        current_cik=current,
    )
    # no bars here, so the stopped-feed flag rides along; the basis flag is the one this test adds
    assert m.PREDECESSOR_SHARE_BASIS in [f.kind for f in flags.flags]

    predecessor_link_repo.undo(db, link.id, basis="test: wrong predecessor")
    db.commit()
    assert df.predecessor_bases(db, [sid], cache_dir=tmp_path) == {}


def test_a_document_missing_or_damaged_is_reported(tmp_path):
    from pipeline.fundamentals_lag import DAMAGED, MISSING, NOT_FOUND_SUFFIX

    def read():
        rows: list[tuple[str, str]] = []
        return read_bases(CURRENT, [PRED], cache_dir=tmp_path, unread=rows), rows

    _write(tmp_path, CURRENT, _doc(CURRENT, []))
    pred = f"companyfacts/CIK{PRED}.json"
    assert read() == ((), [(pred, MISSING)])
    path = _write(tmp_path, PRED, PRED_DOC)
    path.write_text("{", encoding="utf-8")
    assert read() == ((), [(pred, DAMAGED)])
    # SEC has none for it: an answer, not an unread file
    path.unlink()
    path.with_name(path.name + NOT_FOUND_SUFFIX).write_text("", encoding="utf-8")
    assert read() == ((), [])
