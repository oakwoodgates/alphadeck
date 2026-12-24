"""CLI and runner for the 10-Year Quiet Thesis Gardener.

    python -m pipeline.gardener                          # dry-run across all active theses
    python -m pipeline.gardener --apply                  # persist quiet Inbox items & lifecycle alerts
    python -m pipeline.gardener --thesis <uuid> --apply  # single thesis
    python -m pipeline.gardener --no-live                # cache-only EDGAR reads

Deterministic: no LLM, no Slack push (invariants #3 and #7). Writes quiet ``thesis_candidate`` Inbox
items through ``candidate_repo`` and shared lifecycle facts through ``corpus_repo.record_lifecycle_event``
(scope-checked; docs/TENANT_SCOPES.md).
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from db.session import connect
from domain.enums import TermTier
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID, WORKSPACE_ANY
from gardener import gaps
from gardener.detectors import (
    UNREAD_FORM25,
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
from repositories import candidate_repo, corpus_repo, thesis_repo
from securities import master

_log = logging.getLogger("alphadeck.pipeline.gardener")


@dataclass
class GardenerRunResult:
    """Structured summary of one quiet Thesis Gardener pass. ``skips`` is what it did not check, in words a
    user may read; ``errors`` is the raw error text, for the operator's shell only."""

    applied: bool
    theses_scanned: int = 0
    lifecycle_events_detected: int = 0
    lifecycle_alerts_written: int = 0
    lifecycle_facts_recorded: int = 0
    mention_drops_detected: int = 0
    mention_drops_written: int = 0
    entrants_detected: int = 0
    entrants_written: int = 0
    radar_matches_detected: int = 0
    radar_matches_written: int = 0
    skipped_cache_miss: int = 0
    errors: list[str] = field(default_factory=list)
    skips: gaps.GapSkips = field(default_factory=gaps.GapSkips)
    edgar_fetches: int = 0

    @property
    def summary(self) -> str:
        verb = "applied" if self.applied else "dry-run"
        short = self.skips.unfinished_parts

        def written(part: str, words: str) -> str:
            return f"({words}, not fully checked)" if part in short else f"({words})"

        parts = [
            f"gardener ({verb})",
            f"{self.theses_scanned} theses",
            f"lifecycle={self.lifecycle_events_detected} "
            + written(
                gaps.LIFECYCLE,
                f"{self.lifecycle_alerts_written} written,"
                f" {self.lifecycle_facts_recorded} facts recorded",
            ),
            f"mention_drops={self.mention_drops_detected} "
            + written(gaps.MENTION_DROPS, f"{self.mention_drops_written} written"),
            f"entrants={self.entrants_detected} "
            + written(gaps.ENTRANTS, f"{self.entrants_written} written"),
            f"radar={self.radar_matches_detected} "
            + written(gaps.RADAR, f"{self.radar_matches_written} written"),
            f"{self.edgar_fetches} EDGAR fetches",
        ]
        if self.skipped_cache_miss:
            parts.append(f"{self.skipped_cache_miss} cache_miss")
        if self.errors:
            parts.append(f"{len(self.errors)} ERRORS")
        return " · ".join(parts)


def _load_term_repo() -> Any | None:
    try:
        from repositories import term_repo

        return term_repo
    except ImportError:  # quiet: the card's own signal terms are read instead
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
                    continue  # quiet: only signal-tier terms are matched against filings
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

    if thesis.tenant_id is not None:
        for c in candidate_repo.list_candidates(conn, thesis.id, thesis.tenant_id):
            if c.security_id is not None:
                sids.add(c.security_id)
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
    """Append one lifecycle event to the shared ``fact_security_lifecycle``; ``False`` when already recorded."""
    row = corpus_repo.record_lifecycle_event(
        conn,
        security_id=security_id,
        cik=signal.cik,
        event_kind=signal.event_kind,
        form=signal.form,
        accession=signal.accession,
        source_ref=signal.source_ref,
        valid_from=signal.filed,
        detail=signal.detail,
        accepted_at=signal.accepted_at,
        tenant_id=DATA_TENANT_ID,
    )
    return row is not None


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
    return candidate_repo.set_lifecycle_alert(
        conn,
        thesis_id=thesis_id,
        security_id=security_id,
        alert=payload,
        tenant_id=tenant_id,
    )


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
    return candidate_repo.set_mention_drop(
        conn,
        thesis_id=thesis_id,
        security_id=security_id,
        alert=payload,
        tenant_id=tenant_id,
    )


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
    sec = master.get(conn, entrant.security_id, tenant_id=DATA_TENANT_ID)
    candidate_repo.upsert_candidates(
        conn,
        thesis_id,
        tenant_id,
        [
            candidate_repo.CandidateUpsert(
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


def _upsert_inbox_radar(
    conn: Any,
    *,
    thesis_id: UUID,
    tenant_id: UUID,
    signal: RadarInboxSignal,
) -> bool:
    """Upsert one radar match into the Inbox; ``False`` (nothing written) for an unresolved security."""
    if signal.security_id is None:
        return False  # Invariant #11: never guess a security_id; unresolved radar rows stay out of bound inbox
    evidence = {
        "gardener_badge": signal.badge,
        "radar_title": signal.title,
        "source_ref": signal.source_ref,
        "accession": signal.accession,
        "symbols": list(signal.symbols),
    }
    proposed = [signal.proposed_segment] if signal.proposed_segment else []
    sec = master.get(conn, signal.security_id, tenant_id=DATA_TENANT_ID)
    candidate_repo.upsert_candidates(
        conn,
        thesis_id,
        tenant_id,
        [
            candidate_repo.CandidateUpsert(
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
    return True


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
        result.errors.append(f"business profile read: {exc}")
        result.skips.add("profiles_unread")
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
        result.skips.add("funds_unread")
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
        result.skips.add("spacs_unread")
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
                result.skips.add("spacs_unread")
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
        names = {m.security_id: m.ticker for m in thesis.basket if m.security_id is not None}
        member_sids = sorted(names)
        for m in thesis.basket:
            if m.security_id is None:
                result.skips.add("no_company", m.ticker)
        ciks_by_sid = (
            master.ciks_for(conn, member_sids, tenant_id=DATA_TENANT_ID) if member_sids else {}
        )
        scoped_terms = _load_scoped_signal_terms(conn, thesis)
        signal_term_strings = [st.term for st in scoped_terms]
        if not scoped_terms:
            result.skips.add("no_terms")
        existing_sids = _load_existing_candidate_sids(conn, thesis)
        # Release the read transaction before outbound EDGAR HTTP requests.
        conn.rollback()

        # 1. Lifecycle events on existing basket members.
        for sid in member_sids:
            cik = ciks_by_sid.get(sid)
            if not cik:
                result.skips.add("no_cik", names[sid])
                continue
            if cik not in lifecycle_by_cik:
                unread: set[str] = set()
                try:
                    subs = fetch_submissions(client, cik)
                    checker = make_form25_checker(client, subs, label=f"CIK {cik}")
                    lifecycle_by_cik[cik] = detect_lifecycle_events(
                        subs, form25_is_other=checker, since=lifecycle_cutoff, unread=unread
                    )
                    for why in unread:
                        kind = "form25_unread" if why == UNREAD_FORM25 else "filing_unread"
                        result.skips.add(kind, names[sid])
                except CacheMiss:
                    result.skipped_cache_miss += 1
                    result.skips.add("list_not_stored", names[sid])
                    lifecycle_by_cik[cik] = []
                    continue
                except Exception as exc:  # noqa: BLE001 — per-CIK isolation
                    result.errors.append(f"lifecycle CIK {cik}: {exc}")
                    result.skips.add("list_unread", names[sid])
                    lifecycle_by_cik[cik] = []
                    continue

            events = lifecycle_by_cik[cik]
            if not events:
                continue  # quiet: this company filed no lifecycle event in the window
            result.lifecycle_events_detected += len(events)
            if apply:
                try:
                    facts = sum(_record_lifecycle_fact(conn, sid, ev) for ev in events)
                    wrote = _write_lifecycle_alert(
                        conn,
                        thesis_id=thesis.id,
                        tenant_id=ws_id,
                        security_id=sid,
                        signal=events[0],
                    )
                    conn.commit()
                    result.lifecycle_facts_recorded += facts
                    if wrote:
                        result.lifecycle_alerts_written += 1
                except Exception as exc:  # noqa: BLE001
                    conn.rollback()
                    result.errors.append(f"lifecycle write {thesis.id}/{sid}: {exc}")
                    result.skips.add("lifecycle_unsaved", names[sid])

        # 2. Mention drops on existing basket members with >=2 annual profiles.
        if signal_term_strings:
            for i, sid in enumerate(member_sids):
                try:
                    annual = _load_two_latest_annual_item1s(conn, sid)
                except Exception as exc:  # noqa: BLE001 — one failed read ends this check
                    conn.rollback()
                    result.errors.append(f"annual report read {thesis.id}/{sid}: {exc}")
                    for left in member_sids[i:]:
                        result.skips.add("annual_unread", names[left])
                    break
                if annual is None:
                    continue  # quiet: fewer than two annual profiles, so there is no earlier one to compare
                prior_text, current_text, current_accession = annual
                drop = detect_mention_drop(prior_text, current_text, signal_term_strings)
                if drop is None:
                    continue  # quiet: the latest annual report still mentions the terms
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
                        result.skips.add("mention_drop_unsaved", names[sid])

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
                    result.skips.add("entrant_unsaved", f"CIK {ent.cik}")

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
                    wrote = _upsert_inbox_radar(
                        conn, thesis_id=thesis.id, tenant_id=ws_id, signal=sig
                    )
                    conn.commit()
                    if wrote:
                        result.radar_matches_written += 1
                except Exception as exc:  # noqa: BLE001
                    conn.rollback()
                    result.errors.append(f"radar write {thesis.id}/{sig.accession}: {exc}")
                    result.skips.add("radar_unsaved", sig.title)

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
    for sentence in result.skips.sentences():
        print(f"  not checked: {sentence}")
    for err in result.errors:
        print(f"  ERROR: {err}")
    return 1 if result.errors else 0


if __name__ == "__main__":
    sys.exit(main())
