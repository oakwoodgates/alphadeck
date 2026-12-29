"""The cross-pass diff of skipped filings: per kind, how many are standing and which are new.

This pass's skips (each thesis's, ``thesis_skips``, and the radars') against the previous pass's
inventory; every run-report kind (``skips.kinds``) gets a summary, zero or not, and no inventory
makes everything new. The artifact carries ``ingest_skips`` (the counts) and ``ingest_skip_rows``
(one compact row per filing, the Admin list). Pure.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from skips.kinds import LOSS, RUN_REPORT, kind_of, kinds_showing
from skips.tally import Skip, dedup_skips, row_name, skip_key

# A previous pass's inventory: kind -> the names (``skips.tally.row_name``) of the rows skipped under it. A record
# that holds a row without its company gives the bare words.
SkipInventory = Mapping[str, set[str]]

# The columns of one row in ``ingest_skip_rows`` (a list per row, not an object: the block holds
# thousands of rows a night). ``reason`` is kept only for a loss kind; a correct kind's reason is its
# label plus ``other_cik``. ``cik`` is set only on a row with no ``security_id``.
ROW_COLUMNS: tuple[str, ...] = (
    "accession",
    "security_id",
    "ticker",
    "form",
    "filed",
    "other_cik",
    "reason",
    "new",
    "cik",
)
ROWS_KEY = "ingest_skip_rows"


def thesis_skips(result: Any) -> list[Skip]:
    """What one thesis's walk (a ``ThesisRunResult``) skipped: its ingest legs, its fundamentals refresh,
    then its call's laggard check."""
    walked = (*result.ingested, *(getattr(result, "fundamentals", ()) or ()))
    skips = [s for x in walked for s in getattr(x, "ingest_skips", ())]
    return [*skips, *getattr(result, "laggard_skips", ())]


def stored_names(doc: Mapping, kind: str) -> set[str]:
    """The names (``skips.tally.row_name``) of the rows one artifact's ``ingest_skip_rows`` holds under
    ``kind``."""
    block = doc.get(ROWS_KEY)
    rows = block.get(kind) if isinstance(block, Mapping) else None
    if not isinstance(rows, list):
        return set()
    return {row_name(str(r[0]), r[1]) for r in rows if isinstance(r, list) and len(r) > 1}


def known_keys(previous: SkipInventory | None) -> set[str] | None:
    """The ``<kind>:<name>`` keys known from the last pass, ``None`` without a baseline."""
    if previous is None:
        return None
    return {skip_key(kind, acc) for kind, accs in previous.items() for acc in accs}


@dataclass(frozen=True)
class SkipKindSummary:
    """One kind's line of the diff. ``new`` holds the skips absent from the previous inventory;
    ``previous_total`` is ``None`` without one."""

    kind: str
    total: int
    known: int
    new: tuple[Skip, ...]
    previous_total: int | None
    rows: tuple[Skip, ...]

    @property
    def delta(self) -> int | None:
        return None if self.previous_total is None else self.total - self.previous_total

    def payload(self) -> dict:
        return {
            "total": self.total,
            "known": self.known,
            "new": len(self.new),
            "previous_total": self.previous_total,
            "delta": self.delta,
        }

    def row_payload(self) -> list[list]:
        new = {s.key for s in self.new}
        keep_reason = kind_of(self.kind).tone == LOSS
        return [
            [
                s.accession,
                str(s.security_id) if s.security_id else None,
                s.ticker,
                s.form,
                s.filed.isoformat() if s.filed else None,
                s.other_cik,
                s.reason if keep_reason else None,
                s.key in new,
                s.cik,
            ]
            for s in self.rows
        ]


@dataclass(frozen=True)
class SkipDiff:
    """The pass's skip diff. ``evaluated`` = a LIVE pass (the only kind that is a baseline: a
    ``--no-live`` pass reads cache misses, not tonight's filings). The default is the not-evaluated
    empty diff, so an outcome built without one writes an honest "not evaluated" block."""

    evaluated: bool = False
    kinds: tuple[SkipKindSummary, ...] = field(default_factory=tuple)

    @property
    def new(self) -> tuple[Skip, ...]:
        return tuple(s for k in self.kinds for s in k.new)

    def payload(self) -> dict:
        rows: dict[str, object] = {"columns": list(ROW_COLUMNS)}
        rows.update({k.kind: k.row_payload() for k in self.kinds})
        return {
            "ingest_skips_evaluated": self.evaluated,
            "ingest_skips": {k.kind: k.payload() for k in self.kinds},
            ROWS_KEY: rows,
        }

    def report_lines(self) -> list[str]:
        """The edge's lines: one per NEW skipped filing, then one quiet summary per kind that skipped
        anything (lowercase: the known-errors convention). A clean night prints nothing."""
        out: list[str] = []
        for k in self.kinds:
            if not k.total:
                continue  # quiet: nothing of this kind was skipped
            out.extend(s.line() for s in k.new)
            if not self.evaluated:
                out.append(
                    f"{k.kind}: {k.total} filing(s) skipped — not diffed (a --no-live pass is never a "
                    "baseline); every filing in the run artifact"
                )
                continue  # quiet: the line above gives the count; a cache-only pass has no diff to print
            delta = "" if k.delta is None else f", {k.delta:+d} vs the last pass"
            first = " (no baseline yet)" if k.previous_total is None else ""
            out.append(
                f"{k.kind}: {k.known} known (skipped the same way last pass; quiet), "
                f"{len(k.new)} new{first}{delta} — every filing in the run artifact"
            )
        return out


def diff_skips(
    skips: Iterable[Skip], previous: SkipInventory | None, *, evaluated: bool
) -> SkipDiff:
    """This pass's skips (deduped across theses: one filing is one row) against the previous
    evaluated pass's inventory, one summary per kind in the run report."""
    current = dedup_skips(skips)
    kinds: list[SkipKindSummary] = []
    for spec in kinds_showing(RUN_REPORT):
        rows = tuple(
            sorted((s for s in current.values() if s.kind == spec.key), key=lambda s: s.name)
        )
        before = None if previous is None else set(previous.get(spec.key, set()))
        # the bare words count as known: a stored record can hold a row without its company
        new = (
            rows
            if before is None
            else tuple(s for s in rows if s.name not in before and s.accession not in before)
        )
        kinds.append(
            SkipKindSummary(
                kind=spec.key,
                total=len(rows),
                known=len(rows) - len(new),
                new=new,
                previous_total=None if before is None else len(before),
                rows=rows,
            )
        )
    return SkipDiff(evaluated=evaluated, kinds=tuple(kinds))
