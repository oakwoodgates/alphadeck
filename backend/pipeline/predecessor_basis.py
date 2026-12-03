"""The "predecessor share basis" reading (S31 PR 2): a successor issuer whose predecessor's share counts the history
holds out, read from the EDGAR cache on disk (never a request).

The fundamentals ingest joins a confirmed predecessor's share-denominated rows only when the companyfacts show one
new share for one old (``ingest.edgar.lineage_facts.share_basis``). When they do not (``differs``) or cannot yet
(``unproven``), the share history (the ``share_creep`` detector's input) starts at the succession, and a quiet data
flag says why. This module re-runs that SAME pure judge on the cached documents the nightly parsed, so the flag and
the ingest cannot disagree: the current CIK's and each predecessor's ``companyfacts/CIK<10>.json``.

Nothing is judged without both documents on disk (no file says nothing). Each verdict is memoized per pair of file
versions (mtime, size): a document is parsed again only after the nightly re-pulled it. Display only: nothing on the
call path imports this module.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ingest.edgar.lineage_facts import ShareBasis, share_basis
from pipeline.fundamentals_lag import DEFAULT_EDGAR_CACHE

_LOCK = threading.Lock()
# (current path, predecessor path) -> ((current sig, predecessor sig), verdict)
_MEMO: dict[tuple[str, str], tuple[tuple, ShareBasis]] = {}


def _path(root: Path, cik: str | int) -> Path:
    return root / "companyfacts" / f"CIK{int(cik):010d}.json"


def _sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _load(path: Path) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def read_bases(
    current_cik: str | int, predecessors: Sequence[str], *, cache_dir: Path | None = None
) -> tuple[ShareBasis, ...]:
    """The verdicts HELD OUT (``differs`` or ``unproven``) for one security's predecessors, in lineage order, from
    the cached companyfacts. A predecessor whose document, or the current one, is not cached (or unreadable) is not
    judged; ``proven`` is not returned (nothing to flag)."""
    root = cache_dir or DEFAULT_EDGAR_CACHE
    cur_path = _path(root, current_cik)
    cur_sig = _sig(cur_path)
    if cur_sig is None:
        return ()
    current: dict[str, Any] | None = None
    out: list[ShareBasis] = []
    for p in predecessors:
        pred_path = _path(root, p)
        pred_sig = _sig(pred_path)
        if pred_sig is None:
            continue
        key = (str(cur_path), str(pred_path))
        with _LOCK:
            hit = _MEMO.get(key)
        if hit is not None and hit[0] == (cur_sig, pred_sig):
            verdict = hit[1]
        else:
            if current is None:
                current = _load(cur_path)
                if current is None:
                    return ()
            pred = _load(pred_path)
            if pred is None:
                continue
            verdict = share_basis(current, pred, p)
            with _LOCK:
                _MEMO[key] = ((cur_sig, pred_sig), verdict)
        if not verdict.joins:
            out.append(verdict)
    return tuple(out)


__all__ = ["read_bases"]
