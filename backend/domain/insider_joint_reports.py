"""Joint reports: one trade reported in separate Form 4s by several reporting persons, counted once.

The rules (``collapse_joint_reports``): (1) a group is rows identical on date, code, shares, price
and post-trade holding, from 2+ owners in 2+ filings; (2) never two direct holders; (3) a holding
neither 0 nor the traded shares links the filings, and only a linked group collapses; (4) the
survivor is the direct row, else the owner-set's first reporter.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

# The keys a SURVIVOR row carries (not table columns — like ``amends_accession`` on an emitted 4/A row).
JOINT_REPORTERS = "joint_reporters"  # every reporter's name, the survivor's own first
JOINT_ACCESSIONS = "joint_accessions"  # every filing that reported the trade, sorted
JOINT_ROLES = "joint_roles"  # every reporter's role, sorted — the seniority test reads them
JOINT_REPORT = "joint report"

DIRECT, INDIRECT = "D", "I"


def _num(v: object) -> float | None:
    """A number as a rounded float (``Decimal`` on Postgres, ``float`` on the mirror) — ``None`` when absent or
    not finite. Six places: share counts and per-share prices are stated to at most four."""
    if v is None:
        return None
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None  # quiet: reads as absent, so the row is never merged and stays on the read
    return round(f, 6) if math.isfinite(f) else None


def owner_key(row: Mapping[str, Any]) -> str:
    """One reporting owner: the CIK when the row carries one (leading zeros dropped), else the casefolded name."""
    cik = str(row.get("rpt_owner_cik") or "").strip().lstrip("0")
    if cik:
        return f"cik:{cik}"
    return "name:" + " ".join(str(row.get("insider_name") or "").casefold().split())


def _instant(row: Mapping[str, Any]) -> float:
    """When the filing became public (``accepted``), else when the system recorded it — as a POSIX instant, so
    the two engines' datetime types compare alike. Unknown sorts last."""
    for col in ("accepted", "recorded_at"):
        v = row.get(col)
        if isinstance(v, datetime):
            return v.timestamp()
    return math.inf


def _order(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return (_instant(row), str(row.get("accession")), row.get("txn_seq") or 0)


class _Links:
    """Union-find over accessions: two filings are linked once a fingerprint proves they report one holding."""

    def __init__(self) -> None:
        self._p: dict[str, str] = {}

    def find(self, x: str) -> str:
        self._p.setdefault(x, x)
        while self._p[x] != x:
            self._p[x] = self._p[self._p[x]]
            x = self._p[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self._p[max(ra, rb)] = min(ra, rb)  # deterministic root


def _eligible_groups(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[list[tuple[tuple[Any, ...], list[int]]], _Links] | None:
    """Rules 1-3 over ``rows``: the ELIGIBLE groups (rule 1's groups that pass rule 2) and the union-find of
    filings their fingerprints link (rule 3) — or ``None`` when no row carries the evidence at all (the common,
    cheap case). Shared by the collapse and by ``filing_links`` (the internal-transfer screen's reuse).
    """
    # rule 1's groups. A row is grouped only WITH its evidence — 'D'/'I', a numeric post-trade holding, a
    # positive share count; without all three it is never grouped (safe on missing evidence). Runs on every read.
    groups: dict[tuple[Any, ...], list[int]] = {}
    for i, r in enumerate(rows):
        di = r.get("direct_indirect")
        if di != DIRECT and di != INDIRECT:
            continue  # quiet: no direct or indirect mark to compare; the row stays, counted on its own
        after = _num(r.get("shares_owned_after"))
        if after is None:
            continue  # quiet: no holding after the trade to compare; the row stays, counted on its own
        sh = _num(r.get("shares"))
        if sh is None or sh <= 0:
            continue  # quiet: no positive share count to compare; the row stays, counted on its own
        key = (r.get("valid_from"), r.get("txn_code"), sh, _num(r.get("price")), after)
        groups.setdefault(key, []).append(i)
    if not groups:
        return None

    eligible: list[tuple[tuple[Any, ...], list[int]]] = []
    links = (
        _Links()
    )  # order-independent: a component's root is its smallest accession whatever the order
    for key, idx in groups.items():
        if len(idx) < 2:
            continue  # quiet: the common case, a trade only one row reports
        owners = {owner_key(rows[i]) for i in idx}
        accessions = sorted({str(rows[i].get("accession")) for i in idx})
        if len(owners) < 2 or len(accessions) < 2:
            continue  # quiet: one owner or one filing, so not a report by several persons
        direct_owners = {
            owner_key(rows[i]) for i in idx if rows[i].get("direct_indirect") == DIRECT
        }
        if len(direct_owners) > 1:
            continue  # quiet: rule 2, two persons' own positions are never merged
        eligible.append((key, idx))
        _date, _code, shares, _price, after = key
        if after != 0 and after != shares:  # rule 3 — a fingerprint links the filings
            for a in accessions[1:]:
                links.union(accessions[0], a)
    return eligible, links


def filing_links(rows: Sequence[Mapping[str, Any]]) -> _Links:
    """PURE — the joint-report rule's own union-find over ``rows``' filings (rule 3): ``links.find(accession)``
    is the same for two filings iff a fingerprint (a shared non-trivial post-trade holding, never two direct
    holders) proves they report one holding. The internal-transfer screen's "shared holding" link reuses it
    (``domain/insider_internal_transfers.py``) — one definition of linked filings, never a second.
    """
    found = _eligible_groups(rows)
    return found[1] if found is not None else _Links()


def collapse_joint_reports(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """One security's resolved insider rows with every joint report counted once (the module's
    rules). Kept rows keep their order; a survivor is a new dict in its row's place; the other
    reporters' rows leave the read. Nothing to collapse -> the same list."""
    found = _eligible_groups(rows)
    if found is None:
        return rows if isinstance(rows, list) else list(rows)
    eligible, links = found

    collapsing = [
        (key, idx)
        for key, idx in eligible
        if len({links.find(str(rows[i].get("accession"))) for i in idx}) == 1
    ]
    if not collapsing:
        return rows if isinstance(rows, list) else list(rows)

    # rule 4 — one representative per owner-set of the all-indirect groups: whoever reported that set's
    # trades first, so every group of one joint report keeps the same filer (the party counted once)
    first: dict[frozenset[str], tuple[tuple[Any, ...], str]] = {}
    for _key, idx in collapsing:
        if any(rows[i].get("direct_indirect") == DIRECT for i in idx):
            continue  # quiet: a direct holder represents this group in the next loop
        owner_set = frozenset(owner_key(rows[i]) for i in idx)
        for i in idx:
            cand = (_order(rows[i]), owner_key(rows[i]))
            if owner_set not in first or cand < first[owner_set]:
                first[owner_set] = cand

    drop: set[int] = set()
    survivors: dict[int, dict[str, Any]] = {}
    for _key, idx in collapsing:
        directs = [i for i in idx if rows[i].get("direct_indirect") == DIRECT]
        if directs:
            pool = directs
        else:
            rep = first[frozenset(owner_key(rows[i]) for i in idx)][1]
            pool = [i for i in idx if owner_key(rows[i]) == rep]
        s = min(pool, key=lambda i: _order(rows[i]))
        s_owner = owner_key(rows[s])
        gone = [i for i in idx if owner_key(rows[i]) != s_owner]
        drop.update(gone)
        names: list[str] = [str(rows[s].get("insider_name") or "")]
        seen = {s_owner}
        for i in sorted(gone, key=lambda i: str(rows[i].get("insider_name") or "")):
            ok = owner_key(rows[i])
            if ok not in seen:
                seen.add(ok)
                names.append(str(rows[i].get("insider_name") or ""))
        roles = sorted(
            {str(rows[i].get("insider_role")) for i in idx if rows[i].get("insider_role")}
        )
        survivors[s] = {
            **rows[s],
            JOINT_REPORTERS: tuple(names),
            JOINT_ACCESSIONS: tuple(sorted({str(rows[i].get("accession")) for i in idx})),
            JOINT_ROLES: tuple(roles),
        }
    return [survivors.get(i, r) for i, r in enumerate(rows) if i not in drop]


# --- reading a survivor (the detectors, the display rail, the Scoreboard ledger) ---------------------------


def roles_of(row: Mapping[str, Any]) -> tuple[str, ...]:
    """Every role the row speaks for: its own, plus every co-reporter's when it is a joint-report survivor —
    the seniority test reads all of them (a trade a senior officer co-reported stays senior)."""
    own = (row["insider_role"],) if row.get("insider_role") else ()
    return own + tuple(row.get(JOINT_ROLES) or ())


def joint_label(row: Mapping[str, Any]) -> str | None:
    """``"A / B (joint report)"`` for a survivor, else ``None``."""
    names = row.get(JOINT_REPORTERS)
    if not names:
        return None
    return f"{' / '.join(names)} ({JOINT_REPORT})"


def display_name(row: Mapping[str, Any]) -> str | None:
    """The name a ledger shows for the row: the joint label for a survivor, else the filer's own name."""
    return joint_label(row) or row.get("insider_name")


def joint_labels(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """One label per distinct SET of joint reporters among ``rows`` (a cluster's), in first-seen order — two
    spouses who each survive for their own sale read once ("A / B (joint report)"), not once per order.
    """
    out: list[str] = []
    seen: set[frozenset[str]] = set()
    for r in rows:
        lbl = joint_label(r)
        key = frozenset(r.get(JOINT_REPORTERS) or ())
        if lbl is not None and key not in seen:
            seen.add(key)
            out.append(lbl)
    return out


def joint_accessions(rows: Sequence[Mapping[str, Any]]) -> set[str]:
    """Every filing behind ``rows`` — their own accessions plus every co-reporter's (the work shown, #6)."""
    out = {str(r["accession"]) for r in rows if r.get("accession")}
    for r in rows:
        out.update(str(a) for a in r.get(JOINT_ACCESSIONS) or ())
    return out
