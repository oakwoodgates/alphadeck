"""Private WORKSPACE-scope repository for the durable ``thesis_candidate`` pool.

``upsert_candidates`` never clobbers a human decision (``voting``, ``silent``, ``excluded``,
``retired`` and their reasons) when re-discovery refreshes evidence. ``transition_candidate`` checks
``workspace_caps`` before ``voting`` / ``silent``, syncs the basket through ``thesis_repo.upsert``
and the exclusions through ``thesis_repo.set_exclusions``, and returns ``added_security_ids``.
Retiring a member keeps every basket snapshot. Callers own the transaction."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg.types.json import Json
from pydantic import BaseModel, Field

from app import workspace_caps
from domain.enums import Authorship, ContextRole, InstrumentKind
from domain.scopes import DATA_TENANT_ID, WorkspaceScope, workspace_filter
from domain.thesis import (
    CONTEXT_LABEL,
    ETFS_LABEL,
    SILENT_LABELS,
    BasketMember,
    ExcludedName,
    Thesis,
    context_role_conflicts,
    fund_conflicts,
    is_silent,
    reserved_label,
    silent_conflicts,
)
from repositories import thesis_repo
from securities import master

CandidateState = Literal["inbox", "voting", "silent", "excluded", "retired", "unresolved"]
VALID_STATES: frozenset[str] = frozenset(
    {"inbox", "voting", "silent", "excluded", "retired", "unresolved"}
)
HUMAN_STATES: frozenset[str] = frozenset({"voting", "silent", "excluded", "retired"})
UNSET: Any = object()


class CandidateNotFound(LookupError):
    """Candidate does not exist on this thesis in this workspace."""


class CandidateTransitionError(ValueError):
    """Requested candidate state transition violates a thesis/basket rule."""


class ThesisCandidate(BaseModel):
    """One durable ``thesis_candidate`` row."""

    id: UUID
    tenant_id: UUID
    thesis_id: UUID
    security_id: UUID | None = None
    ticker: str | None = None
    company_name: str = ""
    state: CandidateState
    triage_tier: int = 2
    proposed_segments: list[str] = Field(default_factory=list)
    discovery_sources: list[str] = Field(default_factory=list)
    matched_terms: list[str] = Field(default_factory=list)
    filing_hit_count: int = 0
    operating_hits: int = 0
    non_operating_hits: int = 0
    latest_filing_date: date | None = None
    latest_form: str | None = None
    evidence_json: dict[str, Any] = Field(default_factory=dict)
    fit_summary: str = ""
    off_thesis: bool = False
    off_thesis_reason: str = ""
    est_purity_pct: float | None = None
    est_purity_segment: str | None = None
    est_purity_source_ref: str | None = None
    est_purity_basis: str | None = None
    decision_reason: str | None = None
    retired_source_ref: str | None = None
    lifecycle_alert_json: dict[str, Any] | None = None
    seen_by_user: bool = False
    first_seen_at: datetime
    updated_at: datetime


class CandidateUpsert(BaseModel):
    """Input row for ``upsert_candidates``."""

    security_id: UUID | None = None
    ticker: str | None = None
    company_name: str = ""
    state: CandidateState = "inbox"
    triage_tier: int = 2
    proposed_segments: list[str] = Field(default_factory=list)
    discovery_sources: list[str] = Field(default_factory=list)
    matched_terms: list[str] = Field(default_factory=list)
    filing_hit_count: int = 0
    operating_hits: int = 0
    non_operating_hits: int = 0
    latest_filing_date: date | None = None
    latest_form: str | None = None
    evidence_json: dict[str, Any] = Field(default_factory=dict)
    fit_summary: str = ""
    off_thesis: bool = False
    off_thesis_reason: str = ""
    est_purity_pct: float | None = None
    est_purity_segment: str | None = None
    est_purity_source_ref: str | None = None
    est_purity_basis: str | None = None
    decision_reason: str | None = None
    retired_source_ref: str | None = None
    lifecycle_alert_json: dict[str, Any] | None = None
    seen_by_user: bool = False


class TransitionResult(BaseModel):
    """Outcome of ``transition_candidate`` (returned so routers can kick off member data loading)."""

    candidate: ThesisCandidate
    added_security_ids: list[UUID] = Field(default_factory=list)
    thesis: Thesis


def _dedup_str_list(*lists: Sequence[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for seq in lists:
        for raw in seq:
            s = raw.strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return out


def _row_to_candidate(row: Mapping[str, Any]) -> ThesisCandidate:
    return ThesisCandidate(
        id=row["id"],
        tenant_id=row["tenant_id"],
        thesis_id=row["thesis_id"],
        security_id=row["security_id"],
        ticker=row["ticker"],
        company_name=row["company_name"] or "",
        state=row["state"],
        triage_tier=int(row["triage_tier"]),
        proposed_segments=list(row["proposed_segments"] or []),
        discovery_sources=list(row["discovery_sources"] or []),
        matched_terms=list(row["matched_terms"] or []),
        filing_hit_count=int(row["filing_hit_count"]),
        operating_hits=int(row["operating_hits"]),
        non_operating_hits=int(row["non_operating_hits"]),
        latest_filing_date=row["latest_filing_date"],
        latest_form=row["latest_form"],
        evidence_json=dict(row["evidence_json"] or {}),
        fit_summary=row["fit_summary"] or "",
        off_thesis=bool(row["off_thesis"]),
        off_thesis_reason=row["off_thesis_reason"] or "",
        est_purity_pct=row["est_purity_pct"],
        est_purity_segment=row["est_purity_segment"],
        est_purity_source_ref=row["est_purity_source_ref"],
        est_purity_basis=row["est_purity_basis"],
        decision_reason=row["decision_reason"],
        retired_source_ref=row["retired_source_ref"],
        lifecycle_alert_json=(
            dict(row["lifecycle_alert_json"]) if row["lifecycle_alert_json"] is not None else None
        ),
        seen_by_user=bool(row["seen_by_user"]),
        first_seen_at=row["first_seen_at"],
        updated_at=row["updated_at"],
    )


def list_candidates(
    conn: psycopg.Connection,
    thesis_id: UUID,
    workspace: WorkspaceScope,
    state: str | Sequence[str] | None = None,
) -> list[ThesisCandidate]:
    """List ``thesis_candidate`` rows for ``thesis_id`` in ``workspace``, optionally filtered by state(s)."""
    clause, w_params = workspace_filter(workspace)
    params: list[Any] = [thesis_id, *w_params]
    state_clause = ""
    if isinstance(state, str):
        if state not in VALID_STATES:
            raise ValueError(f"invalid candidate state: {state!r}")
        state_clause = " AND state = %s"
        params.append(state)
    elif state is not None:
        states = list(state)
        if not states:
            return []
        invalid = set(states) - VALID_STATES
        if invalid:
            raise ValueError(f"invalid candidate state(s): {sorted(invalid)}")
        state_clause = " AND state = ANY(%s)"
        params.append(states)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT *
            FROM thesis_candidate
            WHERE thesis_id = %s{clause}{state_clause}
            ORDER BY
                triage_tier ASC,
                operating_hits DESC,
                filing_hit_count DESC,
                ticker NULLS LAST,
                first_seen_at ASC
            """,  # noqa: S608 — static parameterized clauses
            tuple(params),
        )
        return [_row_to_candidate(r) for r in cur.fetchall()]


def get_candidate(
    conn: psycopg.Connection,
    thesis_id: UUID,
    candidate_id: UUID,
    workspace: WorkspaceScope,
) -> ThesisCandidate | None:
    """Return one candidate by id on ``thesis_id`` in ``workspace``, or ``None``."""
    clause, w_params = workspace_filter(workspace)
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM thesis_candidate WHERE id = %s AND thesis_id = %s{clause}",  # noqa: S608
            (candidate_id, thesis_id, *w_params),
        )
        row = cur.fetchone()
    return _row_to_candidate(row) if row is not None else None


def get_candidate_by_security(
    conn: psycopg.Connection,
    thesis_id: UUID,
    security_id: UUID,
    workspace: WorkspaceScope,
) -> ThesisCandidate | None:
    """Return the bound candidate for ``(thesis_id, security_id)`` in ``workspace``, or ``None``."""
    clause, w_params = workspace_filter(workspace)
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM thesis_candidate WHERE thesis_id = %s AND security_id = %s{clause}",  # noqa: S608
            (thesis_id, security_id, *w_params),
        )
        row = cur.fetchone()
    return _row_to_candidate(row) if row is not None else None


def upsert_candidates(
    conn: psycopg.Connection,
    thesis_id: UUID,
    workspace: UUID,
    rows: Sequence[CandidateUpsert | Mapping[str, Any]],
) -> list[ThesisCandidate]:
    """Insert or refresh discovered candidates for ``thesis_id`` in ``workspace``.

    Human-decided states (``voting``, ``silent``, ``excluded``, ``retired``) are NEVER clobbered back
    to ``inbox`` on re-discovery: only evidence, matched terms/sources, fit summary, ephemeral ``~est``
    purity, and ``lifecycle_alert_json`` are refreshed.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT tenant_id FROM thesis WHERE id = %s FOR UPDATE", (thesis_id,))
        trow = cur.fetchone()
        if trow is None or trow["tenant_id"] != workspace:
            raise LookupError(f"thesis {thesis_id} not found in workspace {workspace}")

        results: list[ThesisCandidate] = []
        for raw in rows:
            item = raw if isinstance(raw, CandidateUpsert) else CandidateUpsert(**dict(raw))
            if item.triage_tier not in (1, 2, 3):
                raise ValueError(f"triage_tier must be 1, 2, or 3; got {item.triage_tier!r}")
            initial_state: CandidateState = "unresolved" if item.security_id is None else item.state

            existing_row: dict[str, Any] | None = None
            if item.security_id is not None:
                cur.execute(
                    """
                    SELECT * FROM thesis_candidate
                    WHERE thesis_id = %s AND tenant_id = %s AND security_id = %s
                    FOR UPDATE
                    """,
                    (thesis_id, workspace, item.security_id),
                )
                existing_row = cur.fetchone()
            else:
                cur.execute(
                    """
                    SELECT * FROM thesis_candidate
                    WHERE thesis_id = %s
                      AND tenant_id = %s
                      AND security_id IS NULL
                      AND lower(coalesce(ticker, '')) = lower(%s)
                      AND lower(company_name) = lower(%s)
                    ORDER BY first_seen_at ASC
                    LIMIT 1
                    FOR UPDATE
                    """,
                    (thesis_id, workspace, item.ticker or "", item.company_name.strip()),
                )
                existing_row = cur.fetchone()

            if existing_row is None:
                cur.execute(
                    """
                    INSERT INTO thesis_candidate (
                        tenant_id, thesis_id, security_id, ticker, company_name, state, triage_tier,
                        proposed_segments, discovery_sources, matched_terms,
                        filing_hit_count, operating_hits, non_operating_hits,
                        latest_filing_date, latest_form, evidence_json,
                        fit_summary, off_thesis, off_thesis_reason,
                        est_purity_pct, est_purity_segment, est_purity_source_ref, est_purity_basis,
                        decision_reason, retired_source_ref, lifecycle_alert_json, seen_by_user
                    )
                    VALUES (
                        %(tenant_id)s, %(thesis_id)s, %(security_id)s, %(ticker)s, %(company_name)s,
                        %(state)s, %(triage_tier)s, %(proposed_segments)s, %(discovery_sources)s,
                        %(matched_terms)s, %(filing_hit_count)s, %(operating_hits)s,
                        %(non_operating_hits)s, %(latest_filing_date)s, %(latest_form)s,
                        %(evidence_json)s, %(fit_summary)s, %(off_thesis)s, %(off_thesis_reason)s,
                        %(est_purity_pct)s, %(est_purity_segment)s, %(est_purity_source_ref)s,
                        %(est_purity_basis)s, %(decision_reason)s, %(retired_source_ref)s,
                        %(lifecycle_alert_json)s, %(seen_by_user)s
                    )
                    RETURNING *
                    """,
                    {
                        "tenant_id": workspace,
                        "thesis_id": thesis_id,
                        "security_id": item.security_id,
                        "ticker": item.ticker.strip().upper() if item.ticker else None,
                        "company_name": item.company_name.strip(),
                        "state": initial_state,
                        "triage_tier": item.triage_tier,
                        "proposed_segments": _dedup_str_list(item.proposed_segments),
                        "discovery_sources": _dedup_str_list(item.discovery_sources),
                        "matched_terms": _dedup_str_list(item.matched_terms),
                        "filing_hit_count": item.filing_hit_count,
                        "operating_hits": item.operating_hits,
                        "non_operating_hits": item.non_operating_hits,
                        "latest_filing_date": item.latest_filing_date,
                        "latest_form": item.latest_form,
                        "evidence_json": Json(item.evidence_json),
                        "fit_summary": item.fit_summary.strip(),
                        "off_thesis": item.off_thesis,
                        "off_thesis_reason": item.off_thesis_reason.strip(),
                        "est_purity_pct": item.est_purity_pct,
                        "est_purity_segment": item.est_purity_segment,
                        "est_purity_source_ref": item.est_purity_source_ref,
                        "est_purity_basis": item.est_purity_basis,
                        "decision_reason": item.decision_reason,
                        "retired_source_ref": item.retired_source_ref,
                        "lifecycle_alert_json": (
                            Json(item.lifecycle_alert_json)
                            if item.lifecycle_alert_json is not None
                            else None
                        ),
                        "seen_by_user": item.seen_by_user,
                    },
                )
                results.append(_row_to_candidate(cur.fetchone()))
                continue  # quiet: inserted just above; the rest updates an existing row

            existing = _row_to_candidate(existing_row)
            is_human = existing.state in HUMAN_STATES

            # Never clobber a human decision (voting/silent/excluded/retired) back to inbox,
            # and never auto-promote an inbox/unresolved candidate during discovery.
            next_state = existing.state
            next_tier = existing.triage_tier if is_human else item.triage_tier
            next_ticker = (
                item.ticker.strip().upper()
                if item.ticker and item.ticker.strip()
                else existing.ticker
            )
            next_company_name = item.company_name.strip() or existing.company_name
            next_segments = (
                existing.proposed_segments
                if is_human and existing.proposed_segments
                else _dedup_str_list(existing.proposed_segments, item.proposed_segments)
            )
            next_sources = _dedup_str_list(existing.discovery_sources, item.discovery_sources)
            next_terms = _dedup_str_list(existing.matched_terms, item.matched_terms)

            has_new_counts = (
                item.filing_hit_count > 0 or item.operating_hits > 0 or item.non_operating_hits > 0
            )
            next_filing_hits = (
                item.filing_hit_count if has_new_counts else existing.filing_hit_count
            )
            next_op_hits = item.operating_hits if has_new_counts else existing.operating_hits
            next_non_op_hits = (
                item.non_operating_hits if has_new_counts else existing.non_operating_hits
            )

            if item.latest_filing_date is not None and (
                existing.latest_filing_date is None
                or item.latest_filing_date >= existing.latest_filing_date
            ):
                next_filing_date = item.latest_filing_date
                next_form = item.latest_form or existing.latest_form
            else:
                next_filing_date = existing.latest_filing_date
                next_form = existing.latest_form or item.latest_form

            next_evidence = (
                {**existing.evidence_json, **item.evidence_json}
                if item.evidence_json
                else existing.evidence_json
            )
            next_fit = item.fit_summary.strip() or existing.fit_summary
            next_off_thesis = (
                item.off_thesis
                if (item.fit_summary.strip() or item.off_thesis)
                else existing.off_thesis
            )
            next_off_reason = (
                item.off_thesis_reason.strip()
                if item.off_thesis_reason.strip()
                else ("" if not next_off_thesis else existing.off_thesis_reason)
            )
            if item.est_purity_pct is not None:
                next_est_pct = item.est_purity_pct
                next_est_seg = item.est_purity_segment
                next_est_ref = item.est_purity_source_ref
                next_est_basis = item.est_purity_basis
            else:
                next_est_pct = existing.est_purity_pct
                next_est_seg = existing.est_purity_segment
                next_est_ref = existing.est_purity_source_ref
                next_est_basis = existing.est_purity_basis

            next_alert = (
                item.lifecycle_alert_json
                if item.lifecycle_alert_json is not None
                else existing.lifecycle_alert_json
            )

            cur.execute(
                """
                UPDATE thesis_candidate
                SET ticker = %(ticker)s,
                    company_name = %(company_name)s,
                    state = %(state)s,
                    triage_tier = %(triage_tier)s,
                    proposed_segments = %(proposed_segments)s,
                    discovery_sources = %(discovery_sources)s,
                    matched_terms = %(matched_terms)s,
                    filing_hit_count = %(filing_hit_count)s,
                    operating_hits = %(operating_hits)s,
                    non_operating_hits = %(non_operating_hits)s,
                    latest_filing_date = %(latest_filing_date)s,
                    latest_form = %(latest_form)s,
                    evidence_json = %(evidence_json)s,
                    fit_summary = %(fit_summary)s,
                    off_thesis = %(off_thesis)s,
                    off_thesis_reason = %(off_thesis_reason)s,
                    est_purity_pct = %(est_purity_pct)s,
                    est_purity_segment = %(est_purity_segment)s,
                    est_purity_source_ref = %(est_purity_source_ref)s,
                    est_purity_basis = %(est_purity_basis)s,
                    lifecycle_alert_json = %(lifecycle_alert_json)s,
                    updated_at = now()
                WHERE id = %(id)s
                RETURNING *
                """,
                {
                    "id": existing.id,
                    "ticker": next_ticker,
                    "company_name": next_company_name,
                    "state": next_state,
                    "triage_tier": next_tier,
                    "proposed_segments": next_segments,
                    "discovery_sources": next_sources,
                    "matched_terms": next_terms,
                    "filing_hit_count": next_filing_hits,
                    "operating_hits": next_op_hits,
                    "non_operating_hits": next_non_op_hits,
                    "latest_filing_date": next_filing_date,
                    "latest_form": next_form,
                    "evidence_json": Json(next_evidence),
                    "fit_summary": next_fit,
                    "off_thesis": next_off_thesis,
                    "off_thesis_reason": next_off_reason,
                    "est_purity_pct": next_est_pct,
                    "est_purity_segment": next_est_seg,
                    "est_purity_source_ref": next_est_ref,
                    "est_purity_basis": next_est_basis,
                    "lifecycle_alert_json": (Json(next_alert) if next_alert is not None else None),
                },
            )
            results.append(_row_to_candidate(cur.fetchone()))

    return results


def _resolve_ticker(
    conn: psycopg.Connection,
    candidate: ThesisCandidate,
    existing_member: BasketMember | None,
) -> str:
    if candidate.ticker and candidate.ticker.strip():
        return candidate.ticker.strip().upper()
    if existing_member and existing_member.ticker.strip():
        return existing_member.ticker.strip().upper()
    if candidate.security_id is not None:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT ticker FROM security_master WHERE id = %s", (candidate.security_id,)
            )
            row = cur.fetchone()
            if row and row["ticker"]:
                return str(row["ticker"]).strip().upper()
    return ""


def _resolve_context_role(
    context_role: ContextRole | str | None,
    existing_member: BasketMember | None,
) -> ContextRole | None:
    if context_role is UNSET:
        return existing_member.context_role if existing_member is not None else None
    if context_role is None:
        return None
    return context_role if isinstance(context_role, ContextRole) else ContextRole(context_role)


def _sync_exclusions(
    conn: psycopg.Connection,
    thesis: Thesis,
    workspace: UUID,
    *,
    security_id: UUID,
    include_exclusion: bool,
    ticker: str | None = None,
    reason: str | None = None,
) -> list[ExcludedName]:
    kept = [e for e in thesis.exclusions if e.security_id != security_id]
    if include_exclusion:
        kept.append(ExcludedName(security_id=security_id, ticker=ticker, reason=reason))
        thesis_repo.set_exclusions(conn, thesis.id, kept, tenant_id=workspace)
        return kept
    if len(kept) != len(thesis.exclusions):
        thesis_repo.set_exclusions(conn, thesis.id, kept, tenant_id=workspace)
    return kept


def transition_candidate(
    conn: psycopg.Connection,
    thesis: Thesis,
    candidate_id: UUID,
    *,
    target_state: CandidateState,
    segments: Sequence[str] | None = None,
    context_role: ContextRole | str | None = UNSET,
    conviction: int | None = UNSET,
    thesis_fit: str | None = None,
    signed_off: bool | None = None,
    reason: str | None = None,
    retired_source_ref: str | None = None,
) -> TransitionResult:
    """Atomically transition a candidate and sync ``basket_member``, ``basket_snapshot``, and ``thesis_exclusion``.

    Enforces ``workspace_caps.check`` before entering ``voting`` or ``silent``. Returns the updated
    ``ThesisCandidate``, the newly-added ``security_id``s (for triggering ``start_member_load``), and
    the updated ``Thesis``.
    """
    if thesis.tenant_id is None:
        raise ValueError("thesis.tenant_id is required")
    workspace = thesis.tenant_id
    if target_state not in VALID_STATES:
        raise ValueError(f"invalid target_state: {target_state!r}")

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT * FROM thesis_candidate
            WHERE id = %s AND thesis_id = %s AND tenant_id = %s
            FOR UPDATE
            """,
            (candidate_id, thesis.id, workspace),
        )
        row = cur.fetchone()
    if row is None:
        raise CandidateNotFound(f"candidate {candidate_id} not found on thesis {thesis.id}")
    candidate = _row_to_candidate(row)

    if target_state == "unresolved":
        if candidate.security_id is not None:
            raise CandidateTransitionError(
                "A resolved candidate with a security_id cannot transition to unresolved."
            )
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE thesis_candidate
                SET state = 'unresolved', seen_by_user = true, updated_at = now()
                WHERE id = %s
                RETURNING *
                """,
                (candidate.id,),
            )
            return TransitionResult(
                candidate=_row_to_candidate(cur.fetchone()),
                added_security_ids=[],
                thesis=thesis,
            )

    if candidate.security_id is None:
        raise CandidateTransitionError(
            f"Unresolved candidate {candidate.id} has no security_id and cannot transition to {target_state!r}."
        )
    sid = candidate.security_id
    prior_security_ids = {m.security_id for m in thesis.basket if m.security_id is not None}
    existing_rows = [m for m in thesis.basket if m.security_id == sid]
    existing_member = existing_rows[0] if existing_rows else None
    other_members = [m for m in thesis.basket if m.security_id != sid]
    ticker = _resolve_ticker(conn, candidate, existing_member)
    thesis_segment_labels = {s.label for s in thesis.segments}

    updated_thesis = thesis
    added_security_ids: list[UUID] = []
    next_proposed_segments = list(candidate.proposed_segments)
    next_decision_reason: str | None = candidate.decision_reason
    next_retired_ref: str | None = candidate.retired_source_ref
    next_fit_summary = thesis_fit.strip() if thesis_fit is not None else candidate.fit_summary
    clear_alert = False

    if target_state in ("voting", "silent"):
        target_segments: list[str | None]
        if target_state == "voting":
            if segments is not None:
                cleaned_segs = _dedup_str_list(segments)
                target_segments = []
                for seg in cleaned_segs:
                    canon = reserved_label(seg)
                    if canon is not None:
                        raise CandidateTransitionError(
                            f"Voting candidate cannot be placed in silent link {canon!r}."
                        )
                    if seg not in thesis_segment_labels:
                        raise CandidateTransitionError(
                            f"Segment {seg!r} is not defined on thesis {thesis.id}."
                        )
                    target_segments.append(seg)
                if not target_segments:
                    target_segments = [None]
            else:
                existing_voting_segs = [
                    m.segment for m in existing_rows if m.segment is not None and not is_silent(m)
                ]
                proposed_valid = [
                    s
                    for s in candidate.proposed_segments
                    if reserved_label(s) is None and s in thesis_segment_labels
                ]
                chosen = _dedup_str_list(existing_voting_segs or proposed_valid)
                target_segments = chosen if chosen else [None]
            adding_kind = workspace_caps.Adding.COMPANY
        else:
            # Silent state: exactly one of Context / ETFs / Bench.
            if segments is not None:
                cleaned_segs = _dedup_str_list(segments)
                if len(cleaned_segs) != 1:
                    raise CandidateTransitionError(
                        "Silent candidate must target exactly one silent link (Context, ETFs, or Bench)."
                    )
                canon = reserved_label(cleaned_segs[0])
                if canon is None:
                    raise CandidateTransitionError(
                        f"Silent candidate requires one of {SILENT_LABELS}, got {cleaned_segs[0]!r}."
                    )
                silent_seg = canon
            else:
                existing_silent = next(
                    (m.segment for m in existing_rows if m.segment in SILENT_LABELS), None
                )
                silent_seg = existing_silent or CONTEXT_LABEL
            target_segments = [silent_seg]
            adding_kind = (
                workspace_caps.Adding.FUND
                if silent_seg == ETFS_LABEL
                else workspace_caps.Adding.COMPANY
            )

        resolved_fit = (
            thesis_fit
            if thesis_fit is not None
            else (
                existing_member.thesis_fit
                if existing_member and existing_member.thesis_fit
                else (candidate.fit_summary or None)
            )
        )
        if thesis_fit is not None and thesis_fit.strip() != candidate.fit_summary.strip():
            resolved_authorship = Authorship.OPERATOR_EDITED
        elif existing_member is not None:
            resolved_authorship = existing_member.authored_by
        else:
            resolved_authorship = Authorship.SYSTEM_DRAFTED

        resolved_conviction = (
            (existing_member.conviction if existing_member is not None else None)
            if conviction is UNSET
            else conviction
        )
        resolved_signed_off = (
            bool(signed_off)
            if signed_off is not None
            else (existing_member.signed_off if existing_member is not None else False)
        )
        resolved_context_role = _resolve_context_role(context_role, existing_member)
        resolved_surfaced = (
            list(existing_member.surfaced_terms)
            if existing_member is not None and existing_member.surfaced_terms
            else list(candidate.matched_terms)
        )
        resolved_role = (
            existing_member.role
            if existing_member is not None
            else (candidate.company_name or ticker or "member")
        )
        resolved_detail = existing_member.detail if existing_member is not None else None

        new_member_rows = [
            BasketMember(
                ticker=ticker,
                role=resolved_role,
                security_id=sid,
                detail=resolved_detail,
                segment=seg,
                thesis_fit=resolved_fit,
                conviction=resolved_conviction,
                surfaced_terms=resolved_surfaced,
                authored_by=resolved_authorship,
                signed_off=resolved_signed_off,
                context_role=resolved_context_role,
            )
            for seg in target_segments
        ]
        new_basket = [*other_members, *new_member_rows]
        if conflicts := silent_conflicts(new_basket):
            raise CandidateTransitionError("; ".join(conflicts))
        if conflicts := context_role_conflicts(new_basket):
            raise CandidateTransitionError("; ".join(conflicts))
        basket_sids = [m.security_id for m in new_basket if m.security_id is not None]
        secs = master.get_many(conn, basket_sids, tenant_id=DATA_TENANT_ID) if basket_sids else {}
        fund_ids = {
            sec_id for sec_id, sec in secs.items() if sec.instrument_kind is InstrumentKind.ETF
        }
        if conflicts := fund_conflicts(new_basket, fund_ids):
            raise CandidateTransitionError("; ".join(conflicts))

        company_ids_after = {m.security_id for m in new_basket if m.security_id is not None}
        workspace_caps.check(
            conn,
            workspace,
            thesis_id=thesis.id,
            adding=adding_kind,
            company_ids_after=company_ids_after,
        )

        updated_exclusions = _sync_exclusions(
            conn, thesis, workspace, security_id=sid, include_exclusion=False
        )
        updated_thesis = thesis.model_copy(
            update={"basket": new_basket, "exclusions": updated_exclusions}
        )
        thesis_repo.upsert(conn, updated_thesis)
        if sid not in prior_security_ids:
            added_security_ids = [sid]
        next_proposed_segments = [s for s in target_segments if s is not None]
        next_decision_reason = None
        next_retired_ref = None
    elif target_state == "excluded":
        updated_exclusions = _sync_exclusions(
            conn,
            thesis,
            workspace,
            security_id=sid,
            include_exclusion=True,
            ticker=ticker or None,
            reason=reason,
        )
        updated_thesis = thesis.model_copy(
            update={"basket": other_members, "exclusions": updated_exclusions}
        )
        if len(other_members) != len(thesis.basket):
            thesis_repo.upsert(conn, updated_thesis)
        next_decision_reason = reason
    elif target_state == "retired":
        updated_exclusions = _sync_exclusions(
            conn, thesis, workspace, security_id=sid, include_exclusion=False
        )
        updated_thesis = thesis.model_copy(
            update={"basket": other_members, "exclusions": updated_exclusions}
        )
        if len(other_members) != len(thesis.basket):
            thesis_repo.upsert(conn, updated_thesis)
        next_decision_reason = reason
        next_retired_ref = retired_source_ref
        clear_alert = True
    elif target_state == "inbox":
        updated_exclusions = _sync_exclusions(
            conn, thesis, workspace, security_id=sid, include_exclusion=False
        )
        updated_thesis = thesis.model_copy(
            update={"basket": other_members, "exclusions": updated_exclusions}
        )
        if len(other_members) != len(thesis.basket):
            thesis_repo.upsert(conn, updated_thesis)
        next_decision_reason = None
        next_retired_ref = None

    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE thesis_candidate
            SET state = %(state)s,
                proposed_segments = %(proposed_segments)s,
                fit_summary = %(fit_summary)s,
                decision_reason = %(decision_reason)s,
                retired_source_ref = %(retired_source_ref)s,
                lifecycle_alert_json = CASE
                    WHEN %(clear_alert)s THEN NULL
                    ELSE lifecycle_alert_json
                END,
                seen_by_user = true,
                updated_at = now()
            WHERE id = %(id)s
            RETURNING *
            """,
            {
                "id": candidate.id,
                "state": target_state,
                "proposed_segments": next_proposed_segments,
                "fit_summary": next_fit_summary,
                "decision_reason": next_decision_reason,
                "retired_source_ref": next_retired_ref,
                "clear_alert": clear_alert,
            },
        )
        updated_candidate = _row_to_candidate(cur.fetchone())

    return TransitionResult(
        candidate=updated_candidate,
        added_security_ids=added_security_ids,
        thesis=updated_thesis,
    )


def mark_seen(
    conn: psycopg.Connection,
    thesis_id: UUID,
    workspace: UUID,
    *,
    candidate_ids: Sequence[UUID] | None = None,
) -> int:
    """Mark inbox/candidate rows as ``seen_by_user = true``; returns updated row count."""
    with conn.cursor() as cur:
        if candidate_ids is not None:
            ids = list(candidate_ids)
            if not ids:
                return 0
            cur.execute(
                """
                UPDATE thesis_candidate
                SET seen_by_user = true, updated_at = now()
                WHERE thesis_id = %s
                  AND tenant_id = %s
                  AND id = ANY(%s)
                  AND seen_by_user = false
                """,
                (thesis_id, workspace, ids),
            )
        else:
            cur.execute(
                """
                UPDATE thesis_candidate
                SET seen_by_user = true, updated_at = now()
                WHERE thesis_id = %s AND tenant_id = %s AND seen_by_user = false
                """,
                (thesis_id, workspace),
            )
        return cur.rowcount


def inbox_counts_for_workspace(
    conn: psycopg.Connection,
    workspace: WorkspaceScope,
    *,
    unseen_only: bool = False,
) -> dict[UUID, int]:
    """Return ``{thesis_id: count}`` of ``state = 'inbox'`` candidates for ``workspace``."""
    clause, params = workspace_filter(workspace)
    seen_clause = " AND seen_by_user = false" if unseen_only else ""
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT thesis_id, count(*) AS n
            FROM thesis_candidate
            WHERE state = 'inbox'{seen_clause}{clause}
            GROUP BY thesis_id
            """,  # noqa: S608 — static clause fragments
            params,
        )
        return {r["thesis_id"]: int(r["n"]) for r in cur.fetchall()}


def clear_lifecycle_alert(
    conn: psycopg.Connection,
    thesis_id: UUID,
    candidate_id: UUID,
    workspace: UUID,
) -> ThesisCandidate | None:
    """Dismiss a candidate's ``lifecycle_alert_json`` without changing its state.

    Marks any cached ``evidence_json->'lifecycle_alert'`` entry as ``dismissed: true`` so read
    paths that fall back to ``evidence_json`` respect the dismissal while Gardener still sees
    the ``(event_kind, accession)`` fingerprint and does not re-fire the same filing.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE thesis_candidate
            SET lifecycle_alert_json = NULL,
                evidence_json = CASE
                    WHEN COALESCE(evidence_json, '{}'::jsonb) ? 'lifecycle_alert'
                        THEN jsonb_set(
                            evidence_json,
                            '{lifecycle_alert,dismissed}',
                            'true'::jsonb,
                            true
                        )
                    ELSE evidence_json
                END,
                updated_at = now()
            WHERE id = %s AND thesis_id = %s AND tenant_id = %s
            RETURNING *
            """,
            (candidate_id, thesis_id, workspace),
        )
        row = cur.fetchone()
    return _row_to_candidate(row) if row is not None else None


def set_lifecycle_alert(
    conn: psycopg.Connection,
    *,
    thesis_id: UUID,
    security_id: UUID,
    alert: Mapping[str, Any],
    tenant_id: UUID,
) -> bool:
    """Set the Gardener's lifecycle alert on the candidate for ``(thesis_id, security_id)``.

    Writes nothing when the stored ``evidence_json->'lifecycle_alert'`` already carries the same
    ``(event_kind, accession)``, dismissed or not, so a dismissed filing never re-fires. Returns
    whether a row changed.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE thesis_candidate
            SET lifecycle_alert_json = %(alert)s,
                evidence_json = COALESCE(evidence_json, '{}'::jsonb)
                    || jsonb_build_object('lifecycle_alert', %(alert)s::jsonb),
                updated_at = now()
            WHERE tenant_id = %(tenant_id)s
              AND thesis_id = %(thesis_id)s
              AND security_id = %(security_id)s
              AND (
                  (evidence_json->'lifecycle_alert'->>'event_kind') IS DISTINCT FROM %(event_kind)s
                  OR (evidence_json->'lifecycle_alert'->>'accession') IS DISTINCT FROM %(accession)s
              )
            """,
            {
                "alert": Json(dict(alert)),
                "tenant_id": tenant_id,
                "thesis_id": thesis_id,
                "security_id": security_id,
                "event_kind": alert.get("event_kind"),
                "accession": alert.get("accession"),
            },
        )
        return cur.rowcount > 0


def set_mention_drop(
    conn: psycopg.Connection,
    *,
    thesis_id: UUID,
    security_id: UUID,
    alert: Mapping[str, Any],
    tenant_id: UUID,
) -> bool:
    """Set the Gardener's mention-drop badge in the candidate's ``evidence_json``.

    Keyed on ``current_accession`` when the alert has one, otherwise on ``prior_matched_terms``: a
    re-run over the same filings writes nothing, so the first ``detected_date`` stands. Returns
    whether a row changed.
    """
    current_accession = alert.get("current_accession")
    if current_accession:
        unchanged = "(evidence_json->'mention_drop'->>'current_accession') IS DISTINCT FROM %(key)s"
        key: Any = current_accession
    else:
        unchanged = (
            "NOT (COALESCE(evidence_json, '{}'::jsonb) ? 'mention_drop'"
            " AND (evidence_json->'mention_drop'->'prior_matched_terms') = %(key)s::jsonb)"
        )
        key = Json(list(alert.get("prior_matched_terms") or []))
    with conn.cursor() as cur:
        cur.execute(
            f"""
            UPDATE thesis_candidate
            SET evidence_json = COALESCE(evidence_json, '{{}}'::jsonb)
                    || jsonb_build_object('mention_drop', %(alert)s::jsonb),
                updated_at = now()
            WHERE tenant_id = %(tenant_id)s
              AND thesis_id = %(thesis_id)s
              AND security_id = %(security_id)s
              AND {unchanged}
            """,  # noqa: S608 — static clause fragments
            {
                "alert": Json(dict(alert)),
                "tenant_id": tenant_id,
                "thesis_id": thesis_id,
                "security_id": security_id,
                "key": key,
            },
        )
        return cur.rowcount > 0


def delete_inbox_candidates(
    conn: psycopg.Connection,
    thesis_id: UUID,
    tenant_id: UUID,
) -> int:
    """Delete ONLY ``state = 'inbox'`` candidates for ``thesis_id`` in ``tenant_id``.

    NEVER touches human-decided states (``voting``, ``silent``, ``excluded``, ``retired``) or
    ``unresolved`` rows. Returns the number of deleted rows.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM thesis_candidate
            WHERE thesis_id = %s AND tenant_id = %s AND state = 'inbox'
            """,
            (thesis_id, tenant_id),
        )
        return cur.rowcount
