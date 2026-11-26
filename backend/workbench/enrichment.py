"""Lazy master IDENTITY enrichment (Workbench enrichment, Slice 2) — fill sector / exchange / status onto the
master rows for a set of discovered CIKs, from each CIK's EDGAR submissions JSON.

Run on the draft path BEFORE resolution (``execute_draft``: discovery → ENRICH → resolve), so the chain
reconciler's status-gate reads a fresh listing status. Machine-parsed identity, never a fact (#3): it writes
only the master's descriptive columns (with an enrichment basis), never a fact_* row, never a number on a call
card. FAIL-VISIBLE per CIK — a fetch / parse / write fault logs and skips that name (its row stays un-enriched
→ abstains, the honest fallback), NEVER aborting the draft (#9). The network stays OUT of the pure resolver.

STORE OR NOT (security hardening PR 1b): the master is SHARED data every workspace reads, so only a steward's draft
stores the identity (``enrich_for_ciks``). A plain user's draft reads the same submissions through
``identities_for_ciks`` (no database write) and the resolver lays each identity over its master row for that one
response (``overlay_identity``), exactly as ``master.enrich`` would have written it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from uuid import UUID

import psycopg

from db.session import DEFAULT_TENANT_ID
from domain.security import Security, SecurityIdentity
from ingest.edgar.submissions import fetch_submissions, parse_identity
from securities import master

_log = logging.getLogger("alphadeck.enrichment")


def enrich_for_ciks(
    conn: psycopg.Connection,
    edgar,
    cik_to_sid: Mapping[str, UUID],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    precomputed: Mapping[UUID, SecurityIdentity] | None = None,
) -> dict[str, int]:
    """Enrich the master rows for ``cik_to_sid`` (the discovered placeable CIKs → their master ids) with
    machine-parsed identity from each CIK's submissions JSON. Per-CIK isolated (commit on success, rollback on
    fault) so one bad name never poisons the rest; idempotent (``master.enrich`` UPDATEs in place). Returns
    ``{"enriched", "skipped"}``.

    Only a GENUINE submissions doc enriches: the response must echo a top-level ``cik`` (a real submissions
    JSON always does). A missing / broken / non-submissions response is SKIPPED, never written — so a bad fetch
    can NEVER harden into a false ``inactive`` (the operator-note honesty bound; #9). ``edgar`` needs a
    ``get_json(url, cache_key)`` (the real ``EdgarClient`` or a fake). When ``precomputed`` is supplied, uses
    those parsed ``SecurityIdentity`` values directly without re-fetching submissions.

    NOTE: this COMMITS PER CIK on ``conn`` (right for a resumable pass — a crashed run keeps its progress;
    the draft path and ``pipeline.enrich_identity`` both want that) — a caller holding an open transaction
    of its own must not thread that connection here.
    """
    enriched = skipped = 0
    for cik, sid in cik_to_sid.items():
        if precomputed is not None:
            ident = precomputed.get(sid)
            if ident is None:
                skipped += 1
                continue
        else:
            # network / cache miss — fail-visible, leave the row un-enriched (abstain), never abort the draft
            try:
                subs = fetch_submissions(edgar, cik)
            except Exception:
                _log.warning(
                    "enrich: submissions fetch failed for CIK %s; left un-enriched",
                    cik,
                    exc_info=True,
                )
                skipped += 1
                continue
            # not a real submissions doc (no top-level cik) — abstain, never write a false 'inactive'
            if not subs.get("cik"):
                skipped += 1
                continue
            ident = parse_identity(subs)
        # a DB fault on one row must not abort the draft — roll back just this one and skip it
        try:
            master.enrich(conn, sid, ident, source=f"submissions:CIK{cik}", tenant_id=tenant_id)
            conn.commit()
            enriched += 1
        except Exception:
            conn.rollback()
            _log.warning(
                "enrich: write failed for CIK %s (sid %s); left un-enriched",
                cik,
                sid,
                exc_info=True,
            )
            skipped += 1
    return {"enriched": enriched, "skipped": skipped}


def identities_for_ciks(edgar, cik_to_sid: Mapping[str, UUID]) -> dict[UUID, SecurityIdentity]:
    """The identity ``enrich_for_ciks`` would store, per master id, WITHOUT storing it: a plain user's draft
    (security hardening PR 1b). The same fetch and the same genuine-document rule (a response with no top-level
    ``cik`` is skipped, never read as 'inactive'); a fetch or parse fault logs and leaves that name out (its row
    abstains, as an un-enriched row does). Touches no database."""
    out: dict[UUID, SecurityIdentity] = {}
    for cik, sid in cik_to_sid.items():
        try:
            subs = fetch_submissions(edgar, cik)
            if not subs.get("cik"):
                continue
            out[sid] = parse_identity(subs)
        except Exception:
            _log.warning(
                "identity: submissions read failed for CIK %s; left un-enriched", cik, exc_info=True
            )
    return out


def overlay_identity(sec: Security, identity: SecurityIdentity) -> Security:
    """``sec`` as ``master.enrich`` would leave it after storing ``identity`` (same columns, same rule: every
    company-level field overwrites, ``exchange`` only fills a NULL). Pure; for a response, never stored.
    """
    return sec.model_copy(
        update={
            "sector": identity.sector,
            "exchange": sec.exchange if sec.exchange is not None else identity.exchange,
            "status": identity.status,
            "category": identity.category,
            "incorporation": identity.incorporation,
            "business_city": identity.business_city,
            "business_country": identity.business_country,
            "files_foreign_forms": identity.files_foreign_forms,
            "files_domestic_forms": identity.files_domestic_forms,
            "recent_foreign_form": identity.recent_foreign_form,
        }
    )
