"""Backfill ``basket_member.surfaced_terms``: which discovery terms surfaced each member.

Per thesis (``--thesis``, or every thesis), runs the deterministic discovery over its term set and
freezes each member's matched keywords, else ``{}``. A stored non-empty value is kept unless
``--overwrite``. A run with failed terms is refused (exit 1) unless ``--force``. A thesis with
nothing eligible is skipped without a discovery run. Cache-first; ``--live`` fetches. Exit 1 also
when a live run froze nothing while members were eligible.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from uuid import UUID

import psycopg

from db.session import DEFAULT_TENANT_ID, connect
from domain.scopes import WORKSPACE_ANY
from domain.thesis import Thesis
from ingest.edgar.client import EdgarClient
from repositories import thesis_repo
from securities import master
from workbench.discovery import DiscoveryUnavailable, run_discovery


@dataclass
class ThesisReceipt:
    """One thesis's backfill outcome: the member buckets (frozen / kept / unmatched / no-CIK) or the
    skip/refusal reason. The command's whole point is that "did the freeze run, and what did it write"
    is answerable from this — an operator-visible action, not an ambient side effect."""

    thesis_id: UUID
    tenant_id: UUID
    name: str
    members: int = 0
    frozen: int = 0  # written with the freshly computed non-empty terms
    kept: int = 0  # stored non-empty, no --overwrite -> untouched (the frozen original wins)
    unmatched: int = 0  # CIK resolvable but did not surface this run -> {} (honest)
    no_cik: int = (
        0  # no security_id, or no CIK-bearing master row -> nothing to match, never guessed
    )
    eligible: int = 0  # members a write COULD have frozen (drives the --live exit gate)
    skipped: str | None = (
        None  # "no term set" / "nothing eligible" / "coverage: ..." -> no EFTS run/write
    )
    refused: bool = False  # coverage refusal (drives exit 1)


def _member_ciks(conn: psycopg.Connection, thesis: Thesis) -> dict[UUID, str | None]:
    """Map each member ``security_id`` to its master row's CIK under the thesis's tenant.

    ``None``: no CIK-bearing row, so nothing to match. Never a fuzzy resolve (invariant 11).
    """
    tenant = thesis.tenant_id or DEFAULT_TENANT_ID
    sids = {m.security_id for m in thesis.basket if m.security_id is not None}
    if not sids:
        return {}
    secs = master.get_many(conn, sids, tenant_id=tenant)
    return {sid: (secs[sid].cik if sid in secs and secs[sid].cik else None) for sid in sids}


def backfill_thesis(
    conn: psycopg.Connection,
    edgar,
    thesis: Thesis,
    *,
    overwrite: bool = False,
    force: bool = False,
) -> ThesisReceipt:
    """Freeze one thesis's members. Runs discovery AT MOST once (and not at all when nothing is eligible —
    cost is the operator's to spend); classifies every member into the receipt buckets; writes only through
    ``set_surfaced_terms``. The caller owns the transaction (commit per thesis for resumability)."""
    r = ThesisReceipt(
        thesis_id=thesis.id,
        tenant_id=thesis.tenant_id or DEFAULT_TENANT_ID,
        name=thesis.name,
        members=len(thesis.basket),
    )
    ciks = _member_ciks(conn, thesis)

    # Classify who COULD be written: a member keys the UPDATE by security_id and matches the universe by
    # CIK, so no sid / no CIK-bearing row -> no_cik (visible, never guessed). A stored NON-EMPTY value is
    # a frozen original: kept unless --overwrite (Q2 — only-fills-empty by default).
    candidates: list[tuple[UUID, list[str], str]] = []  # (security_id, stored terms, CIK)
    for m in thesis.basket:
        cik = ciks.get(m.security_id) if m.security_id else None
        if cik is None or m.security_id is None:
            r.no_cik += 1
        else:
            candidates.append((m.security_id, m.surfaced_terms, cik))
    r.eligible = sum(1 for _, stored, _cik in candidates if overwrite or not stored)

    if not thesis.term_set:
        # Not-ready, not an empty theme (the DiscoveryNoTerms state) — skipped VISIBLY, no EFTS run.
        r.skipped = "no term set"
        r.kept = sum(1 for _, stored, _cik in candidates if stored)
        return r
    if r.eligible == 0:
        # Nothing a write could touch (all frozen already, or nothing resolvable) — zero API spend.
        r.skipped = "nothing eligible"
        r.kept = sum(1 for _, stored, _cik in candidates if stored)
        return r

    try:
        universe = run_discovery(
            conn, edgar, thesis.term_set, tenant_id=thesis.tenant_id or DEFAULT_TENANT_ID
        )
    except DiscoveryUnavailable as exc:
        # Discovery could not enumerate a trustworthy universe (degraded pages / nothing placeable). Freezing
        # UNDER a broken run would record under-matched originals FOREVER, so REFUSE this thesis (no write)
        # and CONTINUE — one bad thesis never crashes the whole backfill (per-thesis commit + refusal, exit 1).
        # On dev this is the copied cache lacking a thesis's terms (cache-first, live off); on prod run --live.
        r.skipped = f"discovery unavailable: {exc}"
        r.refused = True
        return r
    if universe.coverage is not None and universe.coverage.failed_terms and not force:
        # A partial enumeration would freeze UNDER-MATCHED originals forever — refuse the whole thesis
        # (no write), surface it, exit 1. --force is the deliberate override.
        r.skipped = (
            f"coverage: {len(universe.coverage.failed_terms)} failed term(s) "
            f"({', '.join(universe.coverage.failed_terms[:5])}) — refusing to freeze a partial match; "
            "--force overrides"
        )
        r.refused = True
        return r

    writes: dict[UUID, list[str]] = {}
    for sid, stored, cik in candidates:
        filer = universe.filers.get(cik)
        computed = sorted(filer.keywords) if filer is not None else []
        if stored and not overwrite:
            r.kept += 1  # the frozen original wins (Q2)
        elif computed:
            writes[sid] = computed
            r.frozen += 1
        else:
            # CIK resolvable but did not surface under the current terms -> {} (honest). Under
            # --overwrite the {} IS written (the explicit re-freeze); by default the stored {} already
            # says it, so there is nothing to write.
            if overwrite:
                writes[sid] = []
            r.unmatched += 1
    if writes:
        thesis_repo.set_surfaced_terms(conn, thesis.id, writes)
    return r


def run_backfill(
    conn: psycopg.Connection,
    edgar,
    *,
    thesis_id: UUID | None = None,
    overwrite: bool = False,
    force: bool = False,
) -> list[ThesisReceipt]:
    """Resolve the scope (one thesis, or every non-archived thesis — the ``list_all`` default, each under
    its own tenant), backfill each, COMMIT PER THESIS (a crashed run keeps its progress), return the
    receipts."""
    if thesis_id is not None:
        one = thesis_repo.get(conn, thesis_id, workspace=WORKSPACE_ANY)
        if one is None:
            raise LookupError(f"thesis {thesis_id} not found")
        theses = [one]
    else:
        theses = thesis_repo.list_all(conn, workspace=WORKSPACE_ANY)
    receipts: list[ThesisReceipt] = []
    for thesis in theses:
        r = backfill_thesis(conn, edgar, thesis, overwrite=overwrite, force=force)
        conn.commit()
        receipts.append(r)
    return receipts


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Freeze per-member surfaced_terms (discovery-term provenance) for existing baskets. "
        "Bare invocation = --baskets. TIMING: run on prod BEFORE refining prod's terms — the original "
        "match is unrecoverable once the term set changes."
    )
    scope = p.add_mutually_exclusive_group()
    scope.add_argument("--thesis", default=None, help="one thesis id (uuid)")
    scope.add_argument(
        "--baskets",
        action="store_true",
        help="every non-archived thesis (the DEFAULT when no scope is given)",
    )
    p.add_argument(
        "--live",
        action="store_true",
        help="allow live EDGAR fetches (needs ALPHADECK_USER_AGENT); else cache-only (an uncached page "
        "fails its term into the coverage refusal — never a silent partial freeze)",
    )
    p.add_argument(
        "--overwrite",
        action="store_true",
        help="the explicit re-freeze: rewrite EVERY resolvable member from the current run (default "
        "only-fills-empty — a stored non-empty value is a frozen original and is kept)",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="freeze despite degraded coverage (failed terms) — a deliberate partial freeze",
    )
    a = p.parse_args(argv)

    conn = connect()
    try:
        edgar = EdgarClient(allow_live=a.live)
        receipts = run_backfill(
            conn,
            edgar,
            thesis_id=UUID(a.thesis) if a.thesis else None,
            overwrite=a.overwrite,
            force=a.force,
        )
    finally:
        conn.close()

    for r in receipts:
        head = f"thesis {r.name!r} ({r.thesis_id}) [tenant {r.tenant_id}]: {r.members} member(s)"
        if r.refused:
            print(f"{head} -> REFUSED ({r.skipped})")
        elif r.skipped:
            print(
                f"{head} -> skipped ({r.skipped}); {r.kept} kept, "
                f"{r.members - r.kept - r.no_cik} untouched, {r.no_cik} no-CIK"
            )
        else:
            print(
                f"{head} -> {r.frozen} frozen, {r.kept} kept, {r.unmatched} unmatched, "
                f"{r.no_cik} no-CIK"
            )
    total_frozen = sum(r.frozen for r in receipts)
    total_eligible = sum(r.eligible for r in receipts if not r.refused and r.skipped is None)
    refused = sum(1 for r in receipts if r.refused)
    print(f"TOTAL: {total_frozen} frozen across {len(receipts)} thesis(es), {refused} refused")

    if refused:
        # The freeze-specific gate: a refusal means an under-enumerated run tried to become a frozen
        # original — surface it to a wrapper, never a clean exit.
        raise SystemExit(1)
    if a.live and total_frozen == 0 and total_eligible > 0:
        # The enrich_identity scriptable-health precedent: a LIVE run that froze NOTHING while eligible
        # members existed is a network/UA/term fault wearing a clean exit.
        print(
            "BACKFILL: --live run froze nothing while eligible members existed — investigate before trusting"
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
