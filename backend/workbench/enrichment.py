"""Lazy master identity enrichment: fill sector, exchange and status onto the master rows for
discovered CIKs from each CIK's EDGAR submissions JSON, before resolution.

Machine-parsed identity, never a fact. Fail-visible per CIK: a fault logs and skips that name, never
aborting the run (invariant #9). The master is shared, so only a steward's run stores identity
(``enrich_for_ciks``); a plain user's run reads it through ``identities_for_ciks`` and the
resolver overlays it for that run (``overlay_identity``)."""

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
    """Enrich the master rows for ``cik_to_sid`` with identity from each CIK's submissions JSON.
    Commits per CIK (rollback on a fault), so pass no connection holding its own open transaction.
    Only a genuine submissions doc (a top-level ``cik``) enriches, so a bad fetch never hardens into
    ``inactive``. ``precomputed`` skips the fetch. Returns ``{"enriched", "skipped"}``."""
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
    """The identity ``enrich_for_ciks`` would store, per master id, without storing it (a plain
    user's draft). The same fetch and genuine-document rule; a fault leaves that name out of the result,
    and the caller reports every name left out. Touches no database."""
    out: dict[UUID, SecurityIdentity] = {}
    for cik, sid in cik_to_sid.items():
        try:
            subs = fetch_submissions(edgar, cik)
            if not subs.get("cik"):
                continue  # quiet: left out of the result, which the caller compares with what it asked for
            out[sid] = parse_identity(subs)
        except (
            Exception
        ):  # quiet: left out of the result, which the caller compares with what it asked for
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
