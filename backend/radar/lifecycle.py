"""Cross-card Lifecycle Alerts reader — display-only roll-up of Thesis Gardener alerts.

Reads stored ``fact_security_lifecycle`` rows (shared ``DATA_TENANT_ID``) and 10-K mention drop
alerts from ``thesis_candidate`` (caller's private workspace) across all live cards in the
caller's workspace. ZERO live SEC calls; never imports ``calls/``, ``signals/``, or ``llm/``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal
from uuid import UUID

import psycopg

from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID
from domain.thesis import Thesis
from repositories import corpus_repo
from securities import master

AlertSeverity = Literal["high", "medium", "low"]
AlertKind = Literal[
    "bankruptcy_8k",
    "delisting_form25",
    "deregistration_form15",
    "merger_close_8k",
    "feed_stopped",
    "mention_drop",
]

_SEVERITY_BY_KIND: dict[str, AlertSeverity] = {
    "bankruptcy_8k": "high",
    "delisting_form25": "high",
    "deregistration_form15": "high",
    "merger_close_8k": "medium",
    "feed_stopped": "medium",
    "mention_drop": "low",
}

_SEVERITY_RANK: dict[str, int] = {"high": 0, "medium": 1, "low": 2}

_DEFAULT_SUMMARY_BY_KIND: dict[str, str] = {
    "bankruptcy_8k": "8-K Item 1.03 — Bankruptcy or receivership",
    "delisting_form25": "Form 25 — Exchange delisting",
    "deregistration_form15": "Form 15 — SEC deregistration",
    "merger_close_8k": "8-K Item 2.01 / 5.01 — Merger close or change in control",
    "feed_stopped": "Price feed stopped",
    "mention_drop": "10-K mention drop — prior SIGNAL terms absent in latest annual report",
}


@dataclass(frozen=True)
class LifecycleAlertRow:
    thesis_id: UUID
    thesis_name: str
    security_id: UUID
    ticker: str | None
    company_name: str
    segment: str | None
    event_kind: AlertKind
    severity: AlertSeverity
    form: str | None
    accession: str | None
    detected_date: date
    summary: str
    source_ref: str | None
    cik: str | None


@dataclass(frozen=True)
class LifecycleRollupResult:
    alerts: list[LifecycleAlertRow]
    counts_by_kind: dict[str, int]


def read_lifecycle_alerts(
    conn: psycopg.Connection,
    theses: list[Thesis],
    *,
    workspace: UUID,
    days: int = 90,
    data_tenant_id: UUID = DATA_TENANT_ID,
) -> LifecycleRollupResult:
    """Roll up Thesis Gardener lifecycle events and 10-K mention drops across ``theses``."""
    if not theses:
        return LifecycleRollupResult(alerts=[], counts_by_kind={})

    cutoff = market_today() - timedelta(days=days)
    thesis_by_id = {t.id: t for t in theses}

    # Map security_id -> list of (thesis, ticker, segment) across all live cards in the workspace.
    members_by_sid: dict[UUID, list[tuple[Thesis, str | None, str | None]]] = {}
    for t in theses:
        seen_for_card: set[UUID] = set()
        for m in t.basket:
            if m.security_id is None or m.security_id in seen_for_card:
                continue
            seen_for_card.add(m.security_id)
            members_by_sid.setdefault(m.security_id, []).append((t, m.ticker, m.segment))

    if not members_by_sid:
        return LifecycleRollupResult(alerts=[], counts_by_kind={})

    all_sids = list(members_by_sid.keys())
    secs = master.get_many(conn, all_sids, tenant_id=data_tenant_id)
    events_by_sid = corpus_repo.list_lifecycle_events_for_securities(
        conn, all_sids, since=cutoff, tenant_id=data_tenant_id
    )

    alerts: list[LifecycleAlertRow] = []
    seen_keys: set[tuple[UUID, UUID, str, str | None]] = set()

    # 1. Shared fact_security_lifecycle rows joined onto the workspace's live cards.
    for sid, evs in events_by_sid.items():
        sec = secs.get(sid)
        for ev in evs:
            if ev.event_kind not in _SEVERITY_BY_KIND:
                continue
            kind: AlertKind = ev.event_kind  # type: ignore[assignment]
            severity = _SEVERITY_BY_KIND[kind]
            summary = (ev.detail or "").strip() or _DEFAULT_SUMMARY_BY_KIND[kind]
            for thesis, m_ticker, m_seg in members_by_sid.get(sid, []):
                dedup = (thesis.id, sid, kind, ev.accession)
                if dedup in seen_keys:
                    continue
                seen_keys.add(dedup)
                ticker = (sec.ticker if sec and sec.ticker else m_ticker) or None
                company_name = (sec.name if sec and sec.name else ticker) or ev.cik
                alerts.append(
                    LifecycleAlertRow(
                        thesis_id=thesis.id,
                        thesis_name=thesis.name,
                        security_id=sid,
                        ticker=ticker,
                        company_name=company_name,
                        segment=m_seg,
                        event_kind=kind,
                        severity=severity,
                        form=ev.form or None,
                        accession=ev.accession or None,
                        detected_date=ev.valid_from,
                        summary=summary,
                        source_ref=ev.source_ref or None,
                        cik=ev.cik or (sec.cik if sec else None),
                    )
                )

    # 2. Workspace-scoped 10-K mention drop alerts on active members (thesis_candidate.evidence_json->'mention_drop').
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT thesis_id, security_id, ticker, company_name, evidence_json, updated_at
            FROM thesis_candidate
            WHERE tenant_id = %s
              AND thesis_id = ANY(%s)
              AND security_id IS NOT NULL
              AND state IN ('voting', 'silent')
              AND evidence_json ? 'mention_drop'
              AND updated_at::date >= %s
            """,
            (workspace, list(thesis_by_id.keys()), cutoff),
        )
        drop_rows = list(cur.fetchall())

    for row in drop_rows:
        tid = row["thesis_id"]
        sid = row["security_id"]
        thesis = thesis_by_id.get(tid)
        if thesis is None or sid is None:
            continue
        dedup = (tid, sid, "mention_drop", None)
        if dedup in seen_keys:
            continue
        seen_keys.add(dedup)
        ev_json = row.get("evidence_json") or {}
        md = ev_json.get("mention_drop") if isinstance(ev_json, dict) else None
        if not isinstance(md, dict):
            continue
        prior_terms = [str(x) for x in (md.get("prior_matched_terms") or []) if x]
        if prior_terms:
            summary = (
                f"10-K mention drop — dropped prior SIGNAL terms: {', '.join(prior_terms[:5])}"
            )
        else:
            summary = _DEFAULT_SUMMARY_BY_KIND["mention_drop"]
        sec = secs.get(sid)
        member_seg = next((m.segment for m in thesis.basket if m.security_id == sid), None)
        ticker = (sec.ticker if sec and sec.ticker else row.get("ticker")) or None
        company_name = (
            sec.name if sec and sec.name else (row.get("company_name") or ticker)
        ) or str(sid)
        detected = row["updated_at"].date() if row.get("updated_at") is not None else market_today()
        alerts.append(
            LifecycleAlertRow(
                thesis_id=tid,
                thesis_name=thesis.name,
                security_id=sid,
                ticker=ticker,
                company_name=company_name,
                segment=member_seg,
                event_kind="mention_drop",
                severity="low",
                form="10-K",
                accession=None,
                detected_date=detected,
                summary=summary,
                source_ref=None,
                cik=sec.cik if sec else None,
            )
        )

    alerts.sort(
        key=lambda a: (
            -a.detected_date.toordinal(),
            _SEVERITY_RANK.get(a.severity, 9),
            a.thesis_name.lower(),
            (a.ticker or a.company_name).lower(),
        )
    )
    counts_by_kind: dict[str, int] = {}
    for a in alerts:
        counts_by_kind[a.event_kind] = counts_by_kind.get(a.event_kind, 0) + 1
    return LifecycleRollupResult(alerts=alerts, counts_by_kind=counts_by_kind)
