"""CLI & runner for the 10-Year Quiet Thesis Gardener (`backend/pipeline/gardener.py`).

    python -m pipeline.gardener                          # dry-run across all active theses
    python -m pipeline.gardener --apply                  # persist quiet Inbox items & lifecycle alerts
    python -m pipeline.gardener --thesis <uuid> --apply  # single thesis
    python -m pipeline.gardener --no-live                # cache-only EDGAR reads

100% deterministic (ZERO LLM, ZERO Slack push — Invariants #3 & #7). Writes quiet
``thesis_candidate`` Inbox items and ``lifecycle_alert_json`` / ``evidence_json`` updates
via ``candidate_repo`` and appends shared lifecycle facts into ``fact_security_lifecycle``
strictly under ``DATA_TENANT_ID``.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

from db.session import connect
from domain.enums import TermTier
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID, WORKSPACE_ANY
from gardener.detectors import (
    EntrantSignal,
    LifecycleSignal,
    MentionDropSignal,
    ProfileSnapshot,
    RadarInboxSignal,
    ScopedTerm,
    detect_lifecycle_events,
    detect_mention_drop,
    detect_new_entrants_from_profiles,
    detect_radar_matches,
    make_form25_checker,
)
from ingest import CacheMiss
from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from ingest.edgar.submissions import fetch_submissions
from radar import fund_cards, fund_repo, fund_stage
from radar import repo as spac_repo
from repositories import thesis_repo
from securities import master

_log = logging.getLogger("alphadeck.pipeline.gardener")


@dataclass
class GardenerRunResult:
    """Structured summary of one quiet Thesis Gardener pass."""

    applied: bool
    theses_scanned: int = 0
    lifecycle_events_detected: int = 0
    lifecycle_alerts_written: int = 0
    mention_drops_detected: int = 0
    mention_drops_written: int = 0
    entrants_detected: int = 0
    entrants_written: int = 0
    radar_matches_detected: int = 0
    radar_matches_written: int = 0
    skipped_cache_miss: int = 0
    errors: list[str] = field(default_factory=list)
    edgar_fetches: int = 0

    @property
    def summary(self) -> str:
        verb = "applied" if self.applied else "dry-run"
        parts = [
            f"gardener ({verb})",
            f"{self.theses_scanned} theses",
            f"lifecycle={self.lifecycle_events_detected} ({self.lifecycle_alerts_written} written)",
            f"mention_drops={self.mention_drops_detected} ({self.mention_drops_written} written)",
            f"entrants={self.entrants_detected} ({self.entrants_written} written)",
            f"radar={self.radar_matches_detected} ({self.radar_matches_written} written)",
            f"{self.edgar_fetches} EDGAR fetches",
        ]
        if self.skipped_cache_miss:
            parts.append(f"{self.skipped_cache_miss} cache_miss")
        if self.errors:
            parts.append(f"{len(self.errors)} ERRORS")
        return " · ".join(parts)


def _load_candidate_repo() -> Any | None:
    try:
        from repositories import candidate_repo

        return candidate_repo
    except ImportError:
        return None


def _load_term_repo() -> Any | None:
    try:
        from repositories import term_repo

        return term_repo
    except ImportError:
        return None


def _load_scoped_signal_terms(conn: Any, thesis: Any) -> list[ScopedTerm]:
    """Read card-wide + per-link SIGNAL terms (preferring ``term_repo``, falling back to ``thesis.term_set``)."""
    repo = _load_term_repo()
    if repo is not None:
        list_fn = getattr(repo, "list_terms", None)
        if list_fn is not None and thesis.tenant_id is not None:
            rows = list_fn(conn, thesis.id, thesis.tenant_id)
            out: list[ScopedTerm] = []
            for r in rows:
                get = r.get if isinstance(r, dict) else lambda k, d=None: getattr(r, k, d)
                raw_tier = get("tier")
                tier = (
                    raw_tier.value if hasattr(raw_tier, "value") else str(raw_tier or "")
                ).lower()
                if tier != "signal":
                    continue
                term = str(get("term") or "").strip()
                if term:
                    out.append(ScopedTerm(term=term, scope_segment=get("scope_segment")))
            if out:
                return out

    return [
        ScopedTerm(term=e.term.strip(), scope_segment=None)
        for e in (thesis.term_set or [])
        if e.tier is TermTier.SIGNAL and e.term.strip()
    ]


def _load_existing_candidate_sids(conn: Any, thesis: Any) -> set[UUID]:
    """Return every ``security_id`` already on the card (basket, excluded, inbox, or retired)."""
    sids: set[UUID] = {m.security_id for m in thesis.basket if m.security_id is not None}
    sids.update(ex.security_id for ex in (thesis.exclusions or []) if ex.security_id is not None)

    repo = _load_candidate_repo()
    if repo is not None and thesis.tenant_id is not None:
        list_fn = getattr(repo, "list_candidates", None)
        if list_fn is not None:
            for r in list_fn(conn, thesis.id, thesis.tenant_id):
                sid = (
                    r.get("security_id") if isinstance(r, dict) else getattr(r, "security_id", None)
                )
                if sid is not None:
                    sids.add(sid)
            return sids

    return sids


def _load_recent_profiles(conn: Any, since_date: date) -> list[ProfileSnapshot]:
    """Load recent ``security_business_profile`` rows under ``DATA_TENANT_ID``."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT DISTINCT ON (security_id)
                   security_id, cik, form, filing_accession, filing_date,
                   source_url, item1_text, segment_text
            FROM security_business_profile
            WHERE tenant_id = %s
              AND extract_status = 'ok'
              AND item1_text IS NOT NULL
              AND (filing_date >= %s OR extracted_at::date >= %s)
            ORDER BY security_id, filing_date DESC NULLS LAST, extracted_at DESC
            """,
            (DATA_TENANT_ID, since_date, since_date),
        )
        rows = cur.fetchall()
    out: list[ProfileSnapshot] = []
    for r in rows:
        get = r.get if isinstance(r, dict) else lambda k, d=None: getattr(r, k, d)
        out.append(
            ProfileSnapshot(
                security_id=get("security_id"),
                cik=str(get("cik") or ""),
                form=str(get("form") or ""),
                filing_accession=str(get("filing_accession") or ""),
                filing_date=get("filing_date"),
                source_url=str(get("source_url") or ""),
                item1_text=str(get("item1_text") or ""),
                segment_text=get("segment_text"),
            )
        )
    return out


def _load_two_latest_annual_item1s(conn: Any, security_id: UUID) -> tuple[str, str, str] | None:
    """Return ``(prior_item1, current_item1, current_accession)`` when a company has >=2 distinct valid annual profiles."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT filing_accession, item1_text
            FROM (
                SELECT DISTINCT ON (filing_accession)
                       filing_accession, filing_date, extracted_at, item1_text
                FROM security_business_profile
                WHERE tenant_id = %s
                  AND security_id = %s
                  AND form IN ('10-K', '20-F', '40-F')
                  AND extract_status = 'ok'
                  AND item1_text IS NOT NULL
                  AND btrim(item1_text) <> ''
                ORDER BY filing_accession, extracted_at DESC
            ) latest
            ORDER BY filing_date DESC NULLS LAST, extracted_at DESC
            LIMIT 2
            """,
            (DATA_TENANT_ID, security_id),
        )
        rows = cur.fetchall()
    if len(rows) < 2:
        return None
    current_accn = rows[0]["filing_accession"] if isinstance(rows[0], dict) else rows[0][0]
    current_text = rows[0]["item1_text"] if isinstance(rows[0], dict) else rows[0][1]
    prior_text = rows[1]["item1_text"] if isinstance(rows[1], dict) else rows[1][1]
    if not prior_text or not current_text:
        return None
    return str(prior_text), str(current_text), str(current_accn or "")


def _record_lifecycle_fact(conn: Any, security_id: UUID, signal: LifecycleSignal) -> bool:
    """Append one deterministic lifecycle event to ``fact_security_lifecycle`` under ``DATA_TENANT_ID``."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1 FROM fact_security_lifecycle
            WHERE tenant_id = %s
              AND security_id = %s
              AND event_kind = %s
              AND accession = %s
            LIMIT 1
            """,
            (DATA_TENANT_ID, security_id, signal.event_kind, signal.accession),
        )
        if cur.fetchone() is not None:
            return False
        cur.execute(
            """
            INSERT INTO fact_security_lifecycle (
                id, tenant_id, security_id, cik, event_kind, form,
                accession, source_ref, valid_from, accepted_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                uuid4(),
                DATA_TENANT_ID,
                security_id,
                signal.cik,
                signal.event_kind,
                signal.form,
                signal.accession,
                signal.source_ref,
                signal.filed,
                signal.accepted_at,
            ),
        )
    return True


def _write_lifecycle_alert(
    conn: Any,
    *,
    thesis_id: UUID,
    tenant_id: UUID,
    security_id: UUID,
    signal: LifecycleSignal,
) -> bool:
    payload = {
        "event_kind": signal.event_kind,
        "form": signal.form,
        "accession": signal.accession,
        "filed": signal.filed.isoformat(),
        "source_ref": signal.source_ref,
        "detail": signal.detail,
    }
    repo = _load_candidate_repo()
    if repo is not None:
        for fn_name in ("set_lifecycle_alert", "update_lifecycle_alert"):
            fn = getattr(repo, fn_name, None)
            if fn is not None:
                res = fn(
                    conn,
                    thesis_id=thesis_id,
                    security_id=security_id,
                    alert=payload,
                    tenant_id=tenant_id,
                )
                return True if res is None else bool(res)

    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE thesis_candidate
            SET lifecycle_alert_json = %s::jsonb,
                evidence_json = COALESCE(evidence_json, '{}'::jsonb) || jsonb_build_object('lifecycle_alert', %s::jsonb),
                updated_at = now()
            WHERE tenant_id = %s
              AND thesis_id = %s
              AND security_id = %s
              AND (
                  (evidence_json->'lifecycle_alert'->>'event_kind') IS DISTINCT FROM %s
                  OR (evidence_json->'lifecycle_alert'->>'accession') IS DISTINCT FROM %s
              )
            """,
            (
                json.dumps(payload),
                json.dumps(payload),
                tenant_id,
                thesis_id,
                security_id,
                signal.event_kind,
                signal.accession,
            ),
        )
        rc = getattr(cur, "rowcount", None)
        return True if rc is None else rc > 0


def _write_mention_drop_alert(
    conn: Any,
    *,
    thesis_id: UUID,
    tenant_id: UUID,
    security_id: UUID,
    drop: MentionDropSignal,
    detected_date: date | None = None,
    current_accession: str | None = None,
) -> bool:
    payload: dict[str, Any] = {
        "badge": "Mention dropped in latest 10-K",
        "prior_matched_terms": list(drop.prior_matched_terms),
        "prior_total_hits": drop.prior_total_hits,
        "current_total_hits": drop.current_total_hits,
        "detected_date": (detected_date or market_today()).isoformat(),
    }
    if current_accession:
        payload["current_accession"] = current_accession
    repo = _load_candidate_repo()
    if repo is not None and hasattr(repo, "set_mention_drop"):
        res = repo.set_mention_drop(
            conn,
            thesis_id=thesis_id,
            security_id=security_id,
            alert=payload,
            tenant_id=tenant_id,
        )
        return True if res is None else bool(res)

    with conn.cursor() as cur:
        if current_accession:
            cur.execute(
                """
                UPDATE thesis_candidate
                SET evidence_json = COALESCE(evidence_json, '{}'::jsonb) || jsonb_build_object('mention_drop', %s::jsonb),
                    updated_at = now()
                WHERE tenant_id = %s
                  AND thesis_id = %s
                  AND security_id = %s
                  AND (evidence_json->'mention_drop'->>'current_accession') IS DISTINCT FROM %s
                """,
                (json.dumps(payload), tenant_id, thesis_id, security_id, current_accession),
            )
        else:
            cur.execute(
                """
                UPDATE thesis_candidate
                SET evidence_json = COALESCE(evidence_json, '{}'::jsonb) || jsonb_build_object('mention_drop', %s::jsonb),
                    updated_at = now()
                WHERE tenant_id = %s
                  AND thesis_id = %s
                  AND security_id = %s
                  AND NOT (
                      COALESCE(evidence_json, '{}'::jsonb) ? 'mention_drop'
                      AND (evidence_json->'mention_drop'->'prior_matched_terms') = %s::jsonb
                  )
                """,
                (
                    json.dumps(payload),
                    tenant_id,
                    thesis_id,
                    security_id,
                    json.dumps(list(drop.prior_matched_terms)),
                ),
            )
        rc = getattr(cur, "rowcount", None)
        return True if rc is None else rc > 0


def _upsert_inbox_entrant(
    conn: Any,
    *,
    thesis_id: UUID,
    tenant_id: UUID,
    entrant: EntrantSignal,
) -> None:
    evidence = {
        "gardener_badge": entrant.badge,
        "excerpt": entrant.excerpt,
        "source_url": entrant.source_url,
        "filing_accession": entrant.filing_accession,
    }
    repo = _load_candidate_repo()
    if repo is not None and hasattr(repo, "upsert_candidates"):
        sec = master.get(conn, entrant.security_id, tenant_id=DATA_TENANT_ID)
        repo.upsert_candidates(
            conn,
            thesis_id,
            tenant_id,
            [
                repo.CandidateUpsert(
                    security_id=entrant.security_id,
                    ticker=sec.ticker if sec else None,
                    company_name=(sec.name or "") if sec else "",
                    state="inbox",
                    triage_tier=entrant.triage_tier,
                    proposed_segments=list(entrant.matched_segments),
                    discovery_sources=["gardener"],
                    matched_terms=list(entrant.matched_terms),
                    latest_filing_date=entrant.filing_date,
                    latest_form=entrant.form,
                    evidence_json=evidence,
                    seen_by_user=False,
                )
            ],
        )
        return

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO thesis_candidate (
                id, thesis_id, tenant_id, security_id, state, triage_tier,
                proposed_segments, discovery_sources, matched_terms,
                latest_filing_date, latest_form, evidence_json,
                first_seen_at, updated_at, seen_by_user
            )
            VALUES (
                %s, %s, %s, %s, 'inbox', %s,
                %s, ARRAY['gardener'], %s,
                %s, %s, %s::jsonb,
                now(), now(), false
            )
            ON CONFLICT (thesis_id, security_id)
            WHERE security_id IS NOT NULL
            DO UPDATE SET
                matched_terms = EXCLUDED.matched_terms,
                proposed_segments = EXCLUDED.proposed_segments,
                latest_filing_date = EXCLUDED.latest_filing_date,
                latest_form = EXCLUDED.latest_form,
                evidence_json = COALESCE(thesis_candidate.evidence_json, '{}'::jsonb) || EXCLUDED.evidence_json,
                updated_at = now()
            WHERE thesis_candidate.state = 'inbox'
            """,
            (
                uuid4(),
                thesis_id,
                tenant_id,
                entrant.security_id,
                entrant.triage_tier,
                list(entrant.matched_segments),
                list(entrant.matched_terms),
                entrant.filing_date,
                entrant.form,
                json.dumps(evidence),
            ),
        )


def _upsert_inbox_radar(
    conn: Any,
    *,
    thesis_id: UUID,
    tenant_id: UUID,
    signal: RadarInboxSignal,
) -> None:
    if signal.security_id is None:
        return  # Invariant #11: never guess a security_id; unresolved radar rows stay out of bound inbox
    evidence = {
        "gardener_badge": signal.badge,
        "radar_title": signal.title,
        "source_ref": signal.source_ref,
        "accession": signal.accession,
        "symbols": list(signal.symbols),
    }
    proposed = [signal.proposed_segment] if signal.proposed_segment else []
    repo = _load_candidate_repo()
    if repo is not None and hasattr(repo, "upsert_candidates"):
        sec = master.get(conn, signal.security_id, tenant_id=DATA_TENANT_ID)
        repo.upsert_candidates(
            conn,
            thesis_id,
            tenant_id,
            [
                repo.CandidateUpsert(
                    security_id=signal.security_id,
                    ticker=sec.ticker if sec else (signal.symbols[0] if signal.symbols else None),
                    company_name=(sec.name or signal.title) if sec else signal.title,
                    state="inbox",
                    triage_tier=signal.triage_tier,
                    proposed_segments=proposed,
                    discovery_sources=[signal.source, "gardener"],
                    matched_terms=list(signal.matched_terms),
                    latest_filing_date=signal.filed,
                    latest_form=signal.badge,
                    evidence_json=evidence,
                    seen_by_user=False,
                )
            ],
        )
        return

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO thesis_candidate (
                id, thesis_id, tenant_id, security_id, state, triage_tier,
                proposed_segments, discovery_sources, matched_terms,
                latest_filing_date, latest_form, evidence_json,
                first_seen_at, updated_at, seen_by_user
            )
            VALUES (
                %s, %s, %s, %s, 'inbox', %s,
                %s, %s, %s,
                %s, %s, %s::jsonb,
                now(), now(), false
            )
            ON CONFLICT (thesis_id, security_id)
            WHERE security_id IS NOT NULL
            DO UPDATE SET
                matched_terms = EXCLUDED.matched_terms,
                latest_filing_date = EXCLUDED.latest_filing_date,
                evidence_json = COALESCE(thesis_candidate.evidence_json, '{}'::jsonb) || EXCLUDED.evidence_json,
                updated_at = now()
            WHERE thesis_candidate.state = 'inbox'
            """,
            (
                uuid4(),
                thesis_id,
                tenant_id,
                signal.security_id,
                signal.triage_tier,
                proposed,
                [signal.source, "gardener"],
                list(signal.matched_terms),
                signal.filed,
                signal.badge,
                json.dumps(evidence),
            ),
        )


def run_gardener(
    conn: Any,
    *,
    apply: bool = False,
    allow_live: bool = True,
    thesis_id: UUID | None = None,
    days: int = 7,
    lifecycle_lookback_days: int = 180,
    today: date | None = None,
    edgar_client: EdgarClient | None = None,
) -> GardenerRunResult:
    """Run all deterministic 10-Year Thesis Gardener detectors.

    Dry-run by default (``apply=False``). Emits ZERO Slack push notifications (Invariant #7).
    """
    result = GardenerRunResult(applied=apply)
    client = edgar_client or EdgarClient(
        allow_live=allow_live,
        cache_ttl_s=RECURRING_CACHE_TTL_S,
    )
    asof = today or market_today()
    cutoff = asof - timedelta(days=max(1, days))
    lifecycle_cutoff = asof - timedelta(days=max(1, lifecycle_lookback_days))

    if thesis_id is not None:
        one = thesis_repo.get(conn, thesis_id, workspace=WORKSPACE_ANY)
        if one is None:
            raise LookupError(f"thesis {thesis_id} not found")
        theses = [one]
    else:
        theses = thesis_repo.list_all(conn, workspace=WORKSPACE_ANY)

    if not theses:
        return result

    # Load shared recent corpus profiles & radar launches once per run.
    try:
        recent_profiles = _load_recent_profiles(conn, cutoff)
    except Exception as exc:  # noqa: BLE001 — tolerate absent corpus table during staged rollout
        _log.warning("gardener: skipping corpus entrant scan (%s)", exc)
        conn.rollback()
        recent_profiles = []

    try:
        views = fund_repo.series_views(conn, launches_only=True)
        symbols = fund_repo.symbol_rows(conn)
        recent_funds = [
            lc for lc in fund_stage.derive_launches(views, symbols) if lc.public_date >= cutoff
        ]
    except Exception as exc:  # noqa: BLE001 — fail-visible
        result.errors.append(f"fund radar read: {exc}")
        conn.rollback()
        recent_funds = []

    fund_syms = {sym for lc in recent_funds for sym in lc.symbols}
    sid_by_symbol = (
        master.ids_for_tickers(conn, fund_syms, tenant_id=DATA_TENANT_ID) if fund_syms else {}
    )
    card_inputs_by_id = {
        UUID(ci.thesis_id): ci
        for ci in fund_cards.card_inputs(conn, theses, tenant_id=DATA_TENANT_ID)
    }

    try:
        spac_events = spac_repo.list_events(conn, days=days, tenant_id=DATA_TENANT_ID)
    except Exception as exc:  # noqa: BLE001
        result.errors.append(f"spac radar read: {exc}")
        conn.rollback()
        spac_events = []

    spac_accessions = [e["accession"] for e in spac_events if e.get("accession")]
    event_company_by_acc = {
        e["accession"]: e["company_name"]
        for e in spac_events
        if e.get("accession") and e.get("company_name")
    }
    spac_matches_by_ws: dict[UUID, list[dict[str, Any]]] = {}
    spac_ciks: set[str] = set()
    if spac_accessions:
        for ws_id in dict.fromkeys(t.tenant_id or DATA_TENANT_ID for t in theses):
            try:
                raw_matches = spac_repo.latest_matches(conn, spac_accessions, tenant_id=ws_id)
                enriched: list[dict[str, Any]] = []
                for m in raw_matches:
                    row = dict(m)
                    if not row.get("company_name"):
                        cname = event_company_by_acc.get(str(row.get("accession") or ""))
                        if cname:
                            row["company_name"] = cname
                    enriched.append(row)
                    cik_val = str(row.get("cik") or "")
                    if cik_val:
                        spac_ciks.add(cik_val)
                spac_matches_by_ws[ws_id] = enriched
            except Exception as exc:  # noqa: BLE001
                result.errors.append(f"spac radar read {ws_id}: {exc}")
                conn.rollback()
                spac_matches_by_ws[ws_id] = []

    sid_by_spac_cik = (
        master.ids_for_ciks(conn, sorted(spac_ciks), tenant_id=DATA_TENANT_ID) if spac_ciks else {}
    )
    conn.rollback()

    # Deduplicate submissions fetches across all theses by CIK.
    lifecycle_by_cik: dict[str, list[LifecycleSignal]] = {}

    for thesis in theses:
        result.theses_scanned += 1
        ws_id = thesis.tenant_id or DATA_TENANT_ID
        member_sids = sorted({m.security_id for m in thesis.basket if m.security_id is not None})
        ciks_by_sid = (
            master.ciks_for(conn, member_sids, tenant_id=DATA_TENANT_ID) if member_sids else {}
        )
        scoped_terms = _load_scoped_signal_terms(conn, thesis)
        signal_term_strings = [st.term for st in scoped_terms]
        existing_sids = _load_existing_candidate_sids(conn, thesis)
        # Release the read transaction before outbound EDGAR HTTP requests.
        conn.rollback()

        # 1. Lifecycle events on existing basket members.
        for sid in member_sids:
            cik = ciks_by_sid.get(sid)
            if not cik:
                continue
            if cik not in lifecycle_by_cik:
                try:
                    subs = fetch_submissions(client, cik)
                    checker = make_form25_checker(client, subs, label=f"CIK {cik}")
                    lifecycle_by_cik[cik] = detect_lifecycle_events(
                        subs, form25_is_other=checker, since=lifecycle_cutoff
                    )
                except CacheMiss:
                    result.skipped_cache_miss += 1
                    lifecycle_by_cik[cik] = []
                    continue
                except Exception as exc:  # noqa: BLE001 — per-CIK isolation
                    result.errors.append(f"lifecycle CIK {cik}: {exc}")
                    lifecycle_by_cik[cik] = []
                    continue

            events = lifecycle_by_cik[cik]
            if not events:
                continue
            result.lifecycle_events_detected += len(events)
            if apply:
                try:
                    for ev in events:
                        _record_lifecycle_fact(conn, sid, ev)
                    wrote = _write_lifecycle_alert(
                        conn,
                        thesis_id=thesis.id,
                        tenant_id=ws_id,
                        security_id=sid,
                        signal=events[0],
                    )
                    conn.commit()
                    if wrote:
                        result.lifecycle_alerts_written += 1
                except Exception as exc:  # noqa: BLE001
                    conn.rollback()
                    result.errors.append(f"lifecycle write {thesis.id}/{sid}: {exc}")

        # 2. Mention drops on existing basket members with >=2 annual profiles.
        if signal_term_strings:
            for sid in member_sids:
                try:
                    annual = _load_two_latest_annual_item1s(conn, sid)
                except Exception:  # noqa: BLE001
                    conn.rollback()
                    break
                if annual is None:
                    continue
                prior_text, current_text, current_accession = annual
                drop = detect_mention_drop(prior_text, current_text, signal_term_strings)
                if drop is None:
                    continue
                result.mention_drops_detected += 1
                if apply:
                    try:
                        wrote = _write_mention_drop_alert(
                            conn,
                            thesis_id=thesis.id,
                            tenant_id=ws_id,
                            security_id=sid,
                            drop=drop,
                            detected_date=asof,
                            current_accession=current_accession or None,
                        )
                        conn.commit()
                        if wrote:
                            result.mention_drops_written += 1
                    except Exception as exc:  # noqa: BLE001
                        conn.rollback()
                        result.errors.append(f"mention_drop write {thesis.id}/{sid}: {exc}")

        # 3. New entrants / IPOs from recent SEC business profiles.
        entrants = detect_new_entrants_from_profiles(recent_profiles, scoped_terms, existing_sids)
        result.entrants_detected += len(entrants)
        if apply and entrants:
            for ent in entrants:
                try:
                    _upsert_inbox_entrant(conn, thesis_id=thesis.id, tenant_id=ws_id, entrant=ent)
                    conn.commit()
                    result.entrants_written += 1
                except Exception as exc:  # noqa: BLE001
                    conn.rollback()
                    result.errors.append(f"entrant write {thesis.id}/{ent.security_id}: {exc}")

        # 4. Radar matches (Fund Launch Radar + SPAC Radar).
        radar_signals = detect_radar_matches(
            thesis_id=thesis.id,
            card_input=card_inputs_by_id.get(thesis.id),
            fund_launches=recent_funds,
            spac_matches=spac_matches_by_ws.get(ws_id, ()),
            sid_by_cik=sid_by_spac_cik,
            sid_by_symbol=sid_by_symbol,
            existing_sids=existing_sids,
        )
        result.radar_matches_detected += len(radar_signals)
        if apply and radar_signals:
            for sig in radar_signals:
                try:
                    _upsert_inbox_radar(conn, thesis_id=thesis.id, tenant_id=ws_id, signal=sig)
                    conn.commit()
                    result.radar_matches_written += 1
                except Exception as exc:  # noqa: BLE001
                    conn.rollback()
                    result.errors.append(f"radar write {thesis.id}/{sig.accession}: {exc}")

    result.edgar_fetches = client.live_fetches
    return result


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Run the 10-Year Quiet Thesis Gardener (dry-run by default; zero Slack push)."
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="persist quiet Inbox candidates and lifecycle alerts (default is dry-run)",
    )
    p.add_argument(
        "--no-live",
        action="store_true",
        help="cache-only mode (make zero live EDGAR requests)",
    )
    p.add_argument(
        "--thesis",
        type=UUID,
        default=None,
        help="run Gardener for a single thesis UUID only",
    )
    p.add_argument(
        "--days",
        type=int,
        default=7,
        help="lookback window in calendar days for new profiles and radar matches (default 7)",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    conn = connect()
    try:
        result = run_gardener(
            conn,
            apply=args.apply,
            allow_live=not args.no_live,
            thesis_id=args.thesis,
            days=args.days,
        )
    finally:
        conn.close()

    print(result.summary)
    for err in result.errors:
        print(f"  ERROR: {err}")
    return 1 if result.errors else 0


if __name__ == "__main__":
    sys.exit(main())
