"""Private WORKSPACE-scope repository for card-wide and per-link discovery terms (``thesis_term``).

Compatibility invariant:
``replace_terms`` ALWAYS dual-writes the deduplicated card-level union (across ``scope_segment IS NULL``
and all link-scoped terms, where ``signal`` beats ``broad`` on duplicate text) back to ``thesis.term_set``
via ``thesis_repo.set_term_set``, so ``pipeline/term_mentions.py``, ``app/workspace_caps.py``, and
``radar/`` stay 100% in sync without modifying any existing reader.

Callers own the transaction (commit / rollback).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import psycopg
from pydantic import BaseModel, Field

from domain.enums import Authorship, TermTier
from domain.scopes import WorkspaceScope, workspace_filter
from domain.thesis import TermSetEntry
from repositories import thesis_repo

_UNSET = object()


class ThesisTerm(BaseModel):
    """One row from ``thesis_term``."""

    id: UUID
    tenant_id: UUID
    thesis_id: UUID
    term: str
    tier: TermTier
    scope_segment: str | None = None
    authored_by: str = Authorship.OPERATOR_SET.value
    source: str = "operator"
    last_probe_hits: int | None = None
    last_probe_op_ratio: float | None = None
    last_probe_sample_tickers: list[str] = Field(default_factory=list)
    last_probe_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class TermInput(BaseModel):
    """Input entry for ``replace_terms``."""

    term: str
    tier: TermTier = TermTier.SIGNAL
    scope_segment: str | None = None
    authored_by: str = Authorship.OPERATOR_SET.value
    source: str = "operator"
    last_probe_hits: int | None = None
    last_probe_op_ratio: float | None = None
    last_probe_sample_tickers: list[str] | None = None
    last_probe_at: datetime | None = None


class TermProbeStat(BaseModel):
    """One EFTS pre-flight probe update for ``update_probe_stats``."""

    term: str
    scope_segment: str | None = None
    match_all_scopes: bool = True
    hits: int | None = None
    op_ratio: float | None = None
    sample_tickers: list[str] = Field(default_factory=list)
    probed_at: datetime | None = None


def _normalize_scope(scope_segment: str | None) -> str | None:
    if scope_segment is None:
        return None
    stripped = scope_segment.strip()
    return stripped or None


def _coerce_authorship(raw: str | None) -> Authorship:
    if not raw:
        return Authorship.OPERATOR_SET
    try:
        return Authorship(raw)
    except ValueError:  # quiet: the term is kept; an unknown author reads as the user
        return Authorship.OPERATOR_SET


def _row_to_term(row: Mapping[str, Any]) -> ThesisTerm:
    return ThesisTerm(
        id=row["id"],
        tenant_id=row["tenant_id"],
        thesis_id=row["thesis_id"],
        term=row["term"],
        tier=TermTier(row["tier"]),
        scope_segment=row["scope_segment"],
        authored_by=row["authored_by"],
        source=row["source"],
        last_probe_hits=row["last_probe_hits"],
        last_probe_op_ratio=row["last_probe_op_ratio"],
        last_probe_sample_tickers=list(row["last_probe_sample_tickers"] or []),
        last_probe_at=row["last_probe_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _dedup_card_union(terms: Sequence[ThesisTerm]) -> list[TermSetEntry]:
    """Build the deduplicated card-level union for ``thesis.term_set`` (``signal`` beats ``broad``)."""
    by_key: dict[str, TermSetEntry] = {}
    for item in terms:
        key = item.term.strip().lower()
        if not key:
            continue  # quiet: a blank term
        existing = by_key.get(key)
        entry = TermSetEntry(
            term=item.term.strip(),
            tier=item.tier,
            authored_by=_coerce_authorship(item.authored_by),
            source=item.source,
        )
        if existing is None:
            by_key[key] = entry
        elif existing.tier is TermTier.BROAD and entry.tier is TermTier.SIGNAL:
            by_key[key] = entry
    return list(by_key.values())


def list_terms(
    conn: psycopg.Connection,
    thesis_id: UUID,
    workspace: WorkspaceScope,
) -> list[ThesisTerm]:
    """List every ``thesis_term`` for ``thesis_id`` in ``workspace`` (card-wide first, then by link)."""
    clause, params = workspace_filter(workspace)
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT *
            FROM thesis_term
            WHERE thesis_id = %s{clause}
            ORDER BY
                (scope_segment IS NOT NULL),
                scope_segment NULLS FIRST,
                CASE WHEN tier = 'signal' THEN 0 ELSE 1 END,
                lower(term),
                created_at
            """,  # noqa: S608 — workspace_filter returns a fixed parameterized fragment
            (thesis_id, *params),
        )
        return [_row_to_term(r) for r in cur.fetchall()]


def replace_terms(
    conn: psycopg.Connection,
    thesis_id: UUID,
    workspace: UUID,
    entries: Sequence[TermInput | Mapping[str, Any]],
) -> list[ThesisTerm]:
    """Replace all ``thesis_term`` rows for ``thesis_id`` in ``workspace`` and dual-write ``thesis.term_set``.

    Preserves existing EFTS probe stats on unchanged ``(lower(term), scope_segment)`` entries when the
    caller does not supply replacement probe values. Raises ``LookupError`` if the thesis does not exist
    in ``workspace``.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT tenant_id FROM thesis WHERE id = %s FOR UPDATE",
            (thesis_id,),
        )
        trow = cur.fetchone()
        if trow is None or trow["tenant_id"] != workspace:
            raise LookupError(f"thesis {thesis_id} not found in workspace {workspace}")

        cur.execute(
            "SELECT * FROM thesis_term WHERE thesis_id = %s AND tenant_id = %s",
            (thesis_id, workspace),
        )
        prior_by_key: dict[tuple[str, str], dict[str, Any]] = {
            (r["term"].lower(), r["scope_segment"] or ""): r for r in cur.fetchall()
        }

        deduped: dict[tuple[str, str], TermInput] = {}
        for raw in entries:
            item = raw if isinstance(raw, TermInput) else TermInput(**dict(raw))
            cleaned_term = item.term.strip()
            if not cleaned_term:
                continue  # quiet: a blank term
            scope = _normalize_scope(item.scope_segment)
            normalized = item.model_copy(
                update={
                    "term": cleaned_term,
                    "tier": TermTier(item.tier),
                    "scope_segment": scope,
                    "authored_by": (item.authored_by or Authorship.OPERATOR_SET.value).strip(),
                    "source": (item.source or "operator").strip(),
                }
            )
            key = (cleaned_term.lower(), scope or "")
            existing = deduped.get(key)
            if existing is None or (
                existing.tier is TermTier.BROAD and normalized.tier is TermTier.SIGNAL
            ):
                deduped[key] = normalized

        cur.execute(
            "DELETE FROM thesis_term WHERE thesis_id = %s AND tenant_id = %s",
            (thesis_id, workspace),
        )

        for key, item in deduped.items():
            prev = prior_by_key.get(key)
            hits = (
                item.last_probe_hits
                if item.last_probe_hits is not None
                else (prev["last_probe_hits"] if prev else None)
            )
            op_ratio = (
                item.last_probe_op_ratio
                if item.last_probe_op_ratio is not None
                else (prev["last_probe_op_ratio"] if prev else None)
            )
            sample_tickers = (
                list(item.last_probe_sample_tickers)
                if item.last_probe_sample_tickers is not None
                else (list(prev["last_probe_sample_tickers"] or []) if prev else [])
            )
            probed_at = (
                item.last_probe_at
                if item.last_probe_at is not None
                else (prev["last_probe_at"] if prev else None)
            )
            cur.execute(
                """
                INSERT INTO thesis_term (
                    tenant_id, thesis_id, term, tier, scope_segment, authored_by, source,
                    last_probe_hits, last_probe_op_ratio, last_probe_sample_tickers, last_probe_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    workspace,
                    thesis_id,
                    item.term,
                    item.tier.value,
                    item.scope_segment,
                    item.authored_by,
                    item.source,
                    hits,
                    op_ratio,
                    sample_tickers,
                    probed_at,
                ),
            )

    stored = list_terms(conn, thesis_id, workspace)
    thesis_repo.set_term_set(conn, thesis_id, _dedup_card_union(stored))
    return stored


def update_probe_stats(
    conn: psycopg.Connection,
    thesis_id: UUID,
    workspace: UUID,
    probes: Sequence[TermProbeStat | Mapping[str, Any]],
) -> int:
    """Update cached EFTS pre-flight probe metrics on matching ``thesis_term`` rows.

    Returns the number of updated rows.
    """
    if not probes:
        return 0
    now = datetime.now(timezone.utc)
    updated = 0
    with conn.cursor() as cur:
        for raw in probes:
            if isinstance(raw, TermProbeStat):
                term = raw.term.strip()
                scope_arg: Any = (
                    _UNSET if raw.match_all_scopes else _normalize_scope(raw.scope_segment)
                )
                hits = raw.hits
                op_ratio = raw.op_ratio
                tickers = list(raw.sample_tickers)
                probed_at = raw.probed_at or now
            else:
                term = str(raw.get("term", "")).strip()
                has_scope = "scope_segment" in raw and not raw.get("match_all_scopes", False)
                scope_arg = _normalize_scope(raw.get("scope_segment")) if has_scope else _UNSET
                hits = raw.get("hits", raw.get("last_probe_hits"))
                op_ratio = raw.get("op_ratio", raw.get("last_probe_op_ratio"))
                raw_tickers = raw.get("sample_tickers", raw.get("last_probe_sample_tickers")) or []
                tickers = [str(t) for t in raw_tickers]
                probed_at = raw.get("probed_at", raw.get("last_probe_at")) or now
            if not term:
                continue  # quiet: a blank term matches no stored row
            if scope_arg is _UNSET:
                cur.execute(
                    """
                    UPDATE thesis_term
                    SET last_probe_hits = %s,
                        last_probe_op_ratio = %s,
                        last_probe_sample_tickers = %s,
                        last_probe_at = %s,
                        updated_at = now()
                    WHERE thesis_id = %s AND tenant_id = %s AND lower(term) = lower(%s)
                    """,
                    (hits, op_ratio, tickers, probed_at, thesis_id, workspace, term),
                )
            else:
                cur.execute(
                    """
                    UPDATE thesis_term
                    SET last_probe_hits = %s,
                        last_probe_op_ratio = %s,
                        last_probe_sample_tickers = %s,
                        last_probe_at = %s,
                        updated_at = now()
                    WHERE thesis_id = %s
                      AND tenant_id = %s
                      AND lower(term) = lower(%s)
                      AND coalesce(scope_segment, '') = coalesce(%s, '')
                    """,
                    (hits, op_ratio, tickers, probed_at, thesis_id, workspace, term, scope_arg),
                )
            updated += cur.rowcount
    return updated
