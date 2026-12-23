"""Re-enrich master identity from EDGAR submissions for a scope of names: the standing backfill.

Resolves a scope (``--thesis``, ``--baskets`` (the default) or ``--universe``) to
``{cik: security_id}`` maps and runs ``workbench.enrichment.enrich_for_ciks`` over them, so a field
added to the submissions parse is backfilled by re-running this command. ``--live`` allows EDGAR
fetches; otherwise an uncached CIK counts as skipped. Exit 1 when a ``--live`` run enriched nothing
while skipping names.

    python -m pipeline.enrich_identity --live [--thesis <uuid> | --universe [--tenant-id <uuid>]]
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from uuid import UUID

import psycopg

from db.session import connect
from domain.scopes import DATA_TENANT_ID, WORKSPACE_ANY
from ingest.edgar.client import EdgarClient
from repositories import thesis_repo
from securities import master
from workbench.enrichment import enrich_for_ciks


@dataclass
class TenantScope:
    """One tenant's resolved enrichment scope: the ``{cik: security_id}`` map ``enrich_for_ciks`` takes,
    plus the resolved members that COULDN'T key into it (no CIK-bearing master row -> no submissions doc
    to parse — reported on the receipt, never guessed)."""

    cik_to_sid: dict[str, UUID] = field(default_factory=dict)
    unenrichable: int = 0


@dataclass
class TenantReceipt:
    """The per-tenant receipt: scope size + ``enrich_for_ciks``'s outcome counts. The command's whole
    point is that "did the enrich run, and what did it do" is answerable from this — an operator-visible
    action, not an ambient side effect."""

    tenant_id: UUID
    ciks: int
    enriched: int
    skipped: int
    unenrichable: int = 0


def resolve_baskets_scope(
    conn: psycopg.Connection, *, thesis_id: UUID | None = None
) -> dict[UUID, TenantScope]:
    """Resolve ``--thesis`` / ``--baskets`` to one data-tenant scope keyed on each resolved member's
    CIK.

    The master is DATA, so every thesis feeds the data tenant's map. A resolved member with no
    CIK-bearing master row is counted ``unenrichable``: there is no submissions doc to parse, and
    none is guessed."""
    if thesis_id is not None:
        one = thesis_repo.get(conn, thesis_id, workspace=WORKSPACE_ANY)
        if one is None:
            raise LookupError(f"thesis {thesis_id} not found")
        theses = [one]
    else:
        theses = thesis_repo.list_all(conn, workspace=WORKSPACE_ANY)
    scopes: dict[UUID, TenantScope] = {}
    for thesis in theses:
        # the master is DATA (domain.scopes): every basket enriches the one data-tenant master
        scope = scopes.setdefault(DATA_TENANT_ID, TenantScope())
        sids = [m.security_id for m in thesis.basket if m.security_id is not None]
        if not sids:
            continue  # quiet: no matched company in this basket, so nothing to look up
        secs = master.get_many(conn, sids, tenant_id=DATA_TENANT_ID)
        for sid in set(sids):
            sec = secs.get(sid)
            if sec is not None and sec.cik:
                scope.cik_to_sid[sec.cik] = sec.id
            else:
                scope.unenrichable += 1
    return scopes


def resolve_universe_scope(conn: psycopg.Connection, *, tenant_id: UUID) -> dict[UUID, TenantScope]:
    """Resolve ``--universe``: every CIK in ONE tenant's master -> its canonical primary row
    (``master.all_cik_primary_ids`` — identity is company-level, so one submissions doc enriches one row
    per CIK, the row every CIK->id read resolves to). CIK-less rows (funds, OpenFIGI-era inserts) simply
    aren't in the map — nothing to parse, nothing skipped."""
    return {
        tenant_id: TenantScope(cik_to_sid=master.all_cik_primary_ids(conn, tenant_id=tenant_id))
    }


def run_enrich(
    conn: psycopg.Connection, edgar, scopes: dict[UUID, TenantScope]
) -> list[TenantReceipt]:
    """Run ``enrich_for_ciks`` per tenant over the resolved scopes; return the receipts. All semantics —
    per-CIK isolation, commit-per-CIK (resumable: a crashed run keeps its progress), the genuine-doc
    guard, idempotent UPDATE-in-place — live in ``enrich_for_ciks`` unchanged; this is a scope-resolver
    + receipt around it."""
    receipts: list[TenantReceipt] = []
    for tenant_id, scope in scopes.items():
        counts = enrich_for_ciks(conn, edgar, scope.cik_to_sid, tenant_id=tenant_id)
        receipts.append(
            TenantReceipt(
                tenant_id=tenant_id,
                ciks=len(scope.cik_to_sid),
                enriched=counts["enriched"],
                skipped=counts["skipped"],
                unenrichable=scope.unenrichable,
            )
        )
    return receipts


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Re-enrich master identity (sector/status/category + origin ingredients) from EDGAR "
        "submissions for a scope of names. Bare invocation = --baskets."
    )
    scope = p.add_mutually_exclusive_group()
    scope.add_argument("--thesis", default=None, help="one thesis id (uuid): its resolved basket")
    scope.add_argument(
        "--baskets",
        action="store_true",
        help="every thesis's resolved members (the DEFAULT when no scope is given)",
    )
    scope.add_argument(
        "--universe",
        action="store_true",
        help="every master CIK (the canonical row per CIK; ~10k submissions docs under --live)",
    )
    p.add_argument(
        "--live",
        action="store_true",
        help="allow live EDGAR fetches (submissions/* re-pull on the 12h TTL; needs "
        "ALPHADECK_USER_AGENT); else cache-only (a missing doc counts skipped)",
    )
    p.add_argument(
        "--tenant-id",
        default=None,
        help="--universe only: target tenant UUID; defaults to the data tenant (the master is DATA). "
        "Basket scopes take the data tenant too.",
    )
    a = p.parse_args(argv)
    if a.tenant_id and not a.universe:
        # loud, never silently ignored — a flag that does nothing is the invisible-failure class
        p.error(
            "--tenant-id only applies to --universe (basket scopes take each thesis's own tenant)"
        )

    conn = connect()
    try:
        if a.universe:
            tenant = UUID(a.tenant_id) if a.tenant_id else DATA_TENANT_ID  # the master is DATA
            scopes = resolve_universe_scope(conn, tenant_id=tenant)
        else:
            scopes = resolve_baskets_scope(conn, thesis_id=UUID(a.thesis) if a.thesis else None)
        edgar = EdgarClient(allow_live=a.live)
        receipts = run_enrich(conn, edgar, scopes)
    finally:
        conn.close()

    for r in receipts:
        tail = (
            f" ({r.unenrichable} resolved member(s) without a CIK-bearing master row — no "
            "submissions doc to parse)"
            if r.unenrichable
            else ""
        )
        print(
            f"tenant {r.tenant_id}: {r.ciks} CIK(s) -> {r.enriched} enriched, {r.skipped} skipped{tail}"
        )
    total_enriched = sum(r.enriched for r in receipts)
    total_skipped = sum(r.skipped for r in receipts)
    print(f"TOTAL: {total_enriched} enriched, {total_skipped} skipped")
    # The scriptable health gate (the audit_identity exit-code precedent): a LIVE run that enriched
    # NOTHING while skipping names is a network/UA/parse fault wearing a clean exit — surface it to a
    # wrapper. A cache-first run skipping uncached CIKs is the expected offline shape and stays 0.
    if a.live and total_enriched == 0 and total_skipped > 0:
        print(
            "ENRICH: --live run enriched nothing while skipping names — investigate before trusting"
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
