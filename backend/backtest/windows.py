"""Windows: the unit of work for a pass, and how many run at once.

A pass tiles its span into disjoint, gapless windows and runs every point once per window, so a
dial's delta is asked of separate measurements, a dead job costs one window, and each job holds one
window's episodes and price cache. One mirror export serves every window, because
``export_snapshot`` takes no date bound.
"""

from __future__ import annotations

import os
from datetime import date, timedelta

#: Six weeks, a working size rather than a tuned one. About 30 sessions, which is where the timing
#: null starts to run short of alternative entry dates.
DEFAULT_WINDOW_DAYS = 42

#: Usable cores on the operator's machine; it bounds how many window jobs run at once.
MEASURED_USABLE_CORES = 2.8


def tile(start: date, end: date, days: int = DEFAULT_WINDOW_DAYS) -> list[tuple[date, date]]:
    """``[start, end]`` as disjoint, gapless windows of ``days`` each.

    A remainder shorter than ``days // 2`` is absorbed into the window before it, so the last window
    may run longer than ``days``; nothing is dropped or padded past ``end``."""
    if days <= 0:
        raise ValueError("a window must be at least one day long")
    out: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        last = min(cursor + timedelta(days=days - 1), end)
        # the tail is absorbed rather than left as a stub: a final window shorter than half the others has
        # too few sessions for its own delta to mean much, and a stub point in a curve reads as a result
        if (end - last).days < days // 2:
            last = end
        out.append((cursor, last))
        cursor = last + timedelta(days=1)
    return out


def default_concurrency() -> int:
    """How many window jobs to run at once: at most ``int(MEASURED_USABLE_CORES)`` (2) and one less
    than the CPU count, at least 1. Each job's replay may itself fan out over workers."""
    cpus = os.cpu_count() or 2
    return max(1, min(3, int(MEASURED_USABLE_CORES), cpus - 1))
