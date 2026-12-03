"""A successor issuer's companyfacts over its CIK LINEAGE (S31 PR 2): one document from every CIK whose filings are
this security's history (``securities/cik_lineage.py``: the current CIK first, then each confirmed predecessor).

A successor issuer (an 8-K12B / 8-K12G3 holding-company reorganization or redomicile) keeps its ticker, but SEC's
companyfacts for its NEW CIK holds only what the new registrant filed, so a reader keyed by that one CIK sees a
company born on the succession date. ``merge_companyfacts`` joins the predecessor's rows to the current CIK's so the
existing pure parses (``ingest.fundamentals``) read the whole history. Every row keeps its own ``filed`` / ``accn``,
so each number still counts from its own filing (invariant #1): nothing is re-dated by the merge.

THE OVERLAP RULE is the filing legs' (``pipeline/ingest_thesis._filers``): the CURRENT CIK first, one copy per
filing. Rows are concatenated current-first and a row identical to one already taken (same accession, span and
value) is kept once, so a filing both CIKs list (a co-filed 10-Q) is one filing. The parses' own first-wins dedup on
(period end, filing date) then keeps the current CIK's row when two filings of one day report one period.

THE SHARE BASIS (rule zero: a flag beats a wrong value marked correct). A reorganization is usually one new share
for one old, but not always, and a count on another basis stitched onto the successor's would read as creep or
shrink that never happened. So a predecessor's SHARE-DENOMINATED rows (every unit naming shares: counts and
per-share figures) join only when the documents themselves show 1:1 (``share_basis``):

- ``proven`` — at least one share instant (the same concept on the same date) the predecessor reported is restated
  by a filing of the CURRENT CIK that the predecessor's companyfacts does not hold (two independent filings), at
  the same count, and no such pair differs;
- ``differs`` — such a pair reports two counts: the basis changed (a ratio other than 1, or a split restated);
- ``unproven`` — no such pair yet (the successor has not restated a predecessor date).

Anything but ``proven`` holds the predecessor's share rows out (its revenue and other USD rows still join: they are
not share-based) and the data flag ``predecessor_share_basis`` says why (``pipeline/data_flags.py``). The 8-K12B's
prose is never parsed for a ratio: the numbers decide, exactly.

Pure: no database, no request. The callers fetch (``ingest.fundamentals``, ``pipeline.reingest_fundamentals``) or
read the cache (the data flag).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ingest.edgar.acceptance import cached_listings

# The share instants the basis is judged on: the three concepts the fundamentals store (``ingest.fundamentals
# .SHARE_CONCEPTS``; restated here so this module imports nothing of the ingest), each a count on a date.
BASIS_CONCEPTS: tuple[tuple[str, str], ...] = (
    ("us-gaap", "CommonStockSharesOutstanding"),
    ("dei", "EntityCommonStockSharesOutstanding"),
    ("us-gaap", "CommonStockSharesIssued"),
)

PROVEN = "proven"
DIFFERS = "differs"
UNPROVEN = "unproven"
BasisStatus = Literal["proven", "differs", "unproven"]


@dataclass(frozen=True)
class BasisPair:
    """One share instant both CIKs report: the concept, its date, and each side's count and filing."""

    concept: str
    end: str
    predecessor_value: float
    predecessor_accession: str
    current_value: float
    current_accession: str

    @property
    def agrees(self) -> bool:
        return self.predecessor_value == self.current_value


@dataclass(frozen=True)
class ShareBasis:
    """``share_basis``'s verdict for ONE predecessor CIK. ``pair`` is the evidence the reason quotes: the first
    differing pair (``differs``), else the newest agreeing one (``proven``), else ``None`` (``unproven``).
    """

    predecessor_cik: str
    status: BasisStatus
    pair: BasisPair | None = None

    @property
    def joins(self) -> bool:
        """Do the predecessor's share-denominated rows join the history?"""
        return self.status == PROVEN


@dataclass(frozen=True)
class LineageFacts:
    """``merge_companyfacts``'s answer: the merged document and one share-basis verdict per predecessor whose
    document was read (lineage order)."""

    doc: dict[str, Any]
    bases: tuple[ShareBasis, ...] = ()

    @property
    def held_out(self) -> tuple[ShareBasis, ...]:
        """The predecessors whose share rows were held out (``differs`` or ``unproven``)."""
        return tuple(b for b in self.bases if not b.joins)


def _share_unit(unit: str) -> bool:
    """A unit that depends on the share basis: a count (``shares``) or a per-share figure (``USD/shares``)."""
    return "shares" in unit.lower()


def _row_key(row: Mapping[str, Any]) -> tuple:
    """A row's identity across two documents: the filing, the span and the number (``frame`` and the labels are
    SEC's presentation, not the fact)."""
    return (
        row.get("accn"),
        row.get("start"),
        row.get("end"),
        row.get("val"),
        row.get("fy"),
        row.get("fp"),
        row.get("form"),
    )


def _accessions(doc: Mapping[str, Any] | None) -> set[str]:
    """Every accession a companyfacts document holds a row from (any concept, any unit)."""
    out: set[str] = set()
    for concepts in ((doc or {}).get("facts") or {}).values():
        for node in (concepts or {}).values():
            for rows in ((node or {}).get("units") or {}).values():
                for r in rows or ():
                    if r.get("accn"):
                        out.add(str(r["accn"]))
    return out


def _instants(doc: Mapping[str, Any] | None, tax: str, concept: str) -> list[dict[str, Any]]:
    node = (((doc or {}).get("facts") or {}).get(tax) or {}).get(concept) or {}
    rows = (node.get("units") or {}).get("shares") or []
    return [r for r in rows if r.get("end") and r.get("val") is not None and r.get("accn")]


def share_basis(
    current: Mapping[str, Any] | None, predecessor: Mapping[str, Any] | None, predecessor_cik: str
) -> ShareBasis:
    """PURE: is the predecessor's share basis shown 1:1 with the current CIK's? (the module docstring)

    A pair is a (concept, date) both documents report, the current side read only from filings the predecessor's
    document does not hold (a co-filed report is ONE filing, not a second source). ``differs`` on any pair whose
    counts differ (the first such, by concept then date, is the evidence); ``proven`` when at least one pair agrees
    and none differs; ``unproven`` with no pair."""
    theirs = _accessions(predecessor)
    agreeing: list[BasisPair] = []
    for tax, concept in BASIS_CONCEPTS:
        pred: dict[str, list[dict[str, Any]]] = {}
        for r in _instants(predecessor, tax, concept):
            pred.setdefault(str(r["end"]), []).append(r)
        for r in sorted(
            _instants(current, tax, concept), key=lambda x: (str(x["end"]), str(x["accn"]))
        ):
            if str(r["accn"]) in theirs:
                continue  # the predecessor's own filing listed under both CIKs: not a second source
            same_day = pred.get(str(r["end"]))
            if not same_day:
                continue
            value = float(r["val"])
            match = next((p for p in same_day if float(p["val"]) == value), None)
            if match is None:
                p = same_day[0]
                return ShareBasis(
                    predecessor_cik,
                    DIFFERS,
                    BasisPair(
                        concept,
                        str(r["end"]),
                        float(p["val"]),
                        str(p["accn"]),
                        value,
                        str(r["accn"]),
                    ),
                )
            agreeing.append(
                BasisPair(
                    concept,
                    str(r["end"]),
                    float(match["val"]),
                    str(match["accn"]),
                    value,
                    str(r["accn"]),
                )
            )
    if agreeing:
        return ShareBasis(predecessor_cik, PROVEN, max(agreeing, key=lambda p: (p.end, p.concept)))
    return ShareBasis(predecessor_cik, UNPROVEN)


def merge_companyfacts(
    current: Mapping[str, Any] | None,
    predecessors: Sequence[tuple[str, Mapping[str, Any] | None]] = (),
) -> LineageFacts:
    """PURE: the current CIK's companyfacts with each predecessor's rows joined (the module docstring).

    ``predecessors`` is ``(cik, document or None)`` in lineage order; ``None`` (no companyfacts, a 404) adds nothing
    and judges nothing. The current document's top-level keys (``cik``, ``entityName``) are kept. Every concept and
    unit is merged row-wise current-first, an identical row kept once; a predecessor's share-denominated rows join
    only when its ``share_basis`` is ``proven``. With no predecessor the document is returned as is.
    """
    base: dict[str, Any] = dict(current or {})
    if not any(doc for _cik, doc in predecessors):
        base.setdefault("facts", {})
        return LineageFacts(base)
    facts: dict[str, dict[str, Any]] = {}
    seen: dict[tuple[str, str, str], set[tuple]] = {}

    def add(doc: Mapping[str, Any], *, shares: bool) -> None:
        for tax, concepts in ((doc.get("facts") or {}) or {}).items():
            for concept, node in (concepts or {}).items():
                for unit, rows in ((node or {}).get("units") or {}).items():
                    if not shares and _share_unit(unit):
                        continue
                    out_node = facts.setdefault(tax, {}).setdefault(
                        concept,
                        {k: v for k, v in (node or {}).items() if k != "units"} | {"units": {}},
                    )
                    out_rows = out_node["units"].setdefault(unit, [])
                    keys = seen.setdefault((tax, concept, unit), set())
                    for r in rows or ():
                        k = _row_key(r)
                        if k in keys:
                            continue
                        keys.add(k)
                        out_rows.append(r)

    add(current or {}, shares=True)
    bases: list[ShareBasis] = []
    for cik, doc in predecessors:
        if not doc:
            continue
        basis = share_basis(current, doc, cik)
        bases.append(basis)
        add(doc, shares=basis.joins)
    base["facts"] = facts
    return LineageFacts(base, tuple(bases))


def lineage_listings(
    cache_dir: Path | None, ciks: Iterable[str | int]
) -> dict[str, tuple[str, str]]:
    """``cached_listings`` over every CIK of a lineage: ``{accession: (filingDate, acceptanceDateTime)}`` from the
    cached submissions indexes, never a request. An accession two CIKs list keeps the CURRENT CIK's listing (the
    first CIK given wins)."""
    merged: dict[str, tuple[str, str]] = {}
    for cik in reversed(list(ciks)):
        merged.update(cached_listings(cache_dir, cik))
    return merged


__all__ = [
    "BASIS_CONCEPTS",
    "DIFFERS",
    "PROVEN",
    "UNPROVEN",
    "BasisPair",
    "LineageFacts",
    "ShareBasis",
    "lineage_listings",
    "merge_companyfacts",
    "share_basis",
]
