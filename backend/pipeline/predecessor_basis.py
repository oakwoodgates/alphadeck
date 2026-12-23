"""The "predecessor share basis" reading: a successor issuer whose predecessor's share counts the
history holds out, read from the EDGAR cache on disk (never a request).

It runs the same pure judge the fundamentals ingest uses
(``ingest.edgar.lineage_facts.share_basis``) on the cached ``companyfacts`` documents, so the data
flag and the ingest cannot disagree. Nothing is judged without both documents on disk. Each verdict
is memoized per pair of file versions (mtime, size). Display only.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ingest.edgar.lineage_facts import ShareBasis, share_basis
from pipeline.fundamentals_lag import DAMAGED, DEFAULT_EDGAR_CACHE, MISSING, no_companyfacts

_LOCK = threading.Lock()
# (current path, predecessor path) -> ((current sig, predecessor sig), verdict)
_MEMO: dict[tuple[str, str], tuple[tuple, ShareBasis]] = {}


def _path(root: Path, cik: str | int) -> Path:
    return root / "companyfacts" / f"CIK{int(cik):010d}.json"


def _key(path: Path) -> str:
    return f"companyfacts/{path.name}"


def _sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:  # quiet: read_bases lists the missing file as unread
        return None
    return st.st_mtime_ns, st.st_size


def _load(path: Path) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # quiet: read_bases lists the damaged file as unread
        return None
    return doc if isinstance(doc, dict) else None


def read_bases(
    current_cik: str | int,
    predecessors: Sequence[str],
    *,
    cache_dir: Path | None = None,
    unread: list[tuple[str, str]] | None = None,
) -> tuple[ShareBasis, ...]:
    """The verdicts HELD OUT (``differs`` or ``unproven``) for one security's predecessors, in lineage order, from
    the cached companyfacts. A predecessor whose document, or the current one, is missing or damaged is not judged
    and adds ``(cache key, MISSING | DAMAGED)`` to ``unread``, unless SEC has no companyfacts for it. ``proven`` is
    not returned."""
    root = cache_dir or DEFAULT_EDGAR_CACHE
    cur_path = _path(root, current_cik)
    cur_sig = _sig(cur_path)
    if cur_sig is None:
        if unread is not None and not no_companyfacts(cur_path):
            unread.append((_key(cur_path), MISSING))
        return ()
    current: dict[str, Any] | None = None
    out: list[ShareBasis] = []
    for p in predecessors:
        pred_path = _path(root, p)
        pred_sig = _sig(pred_path)
        if pred_sig is None:
            if no_companyfacts(pred_path):
                continue  # quiet: SEC has no companyfacts for it, so there are no counts to join
            if unread is not None:
                unread.append((_key(pred_path), MISSING))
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
                    if unread is not None:
                        unread.append((_key(cur_path), DAMAGED))
                    return ()
            pred = _load(pred_path)
            if pred is None:
                if unread is not None:
                    unread.append((_key(pred_path), DAMAGED))
                continue
            verdict = share_basis(current, pred, p)
            with _LOCK:
                _MEMO[key] = ((cur_sig, pred_sig), verdict)
        if not verdict.joins:
            out.append(verdict)
    return tuple(out)


__all__ = ["read_bases"]
