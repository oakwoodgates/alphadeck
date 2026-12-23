"""Identity coherence: does a row's shown ticker agree with the security it is bound to?

The standing check that a path pairing a label with the wrong id is loud, never silent: the read-side
audit (``pipeline.audit_identity``) classifies through here, so shown-vs-bound disagreement has one
definition. Diagnosis only: a finding mutates nothing; the
caller decides."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

import psycopg

from db.session import DEFAULT_TENANT_ID
from securities import master


class CoherenceKind(StrEnum):
    OK = "ok"  # shown == bound (or nothing shown / nothing bound to disagree with)
    SIBLING = (
        "sibling"  # same company (CIK), different instrument line (warrant/preferred/F-ordinary)
    )
    RENAMED = (
        "renamed"  # the shown ticker is the bound row's FORMER ticker (the company-list refresh
    )
    #   renamed that row in place — security_ticker_history): the same row, an old label — alignable
    #   exactly like a sibling, so a basket that predates the rename still saves
    CROSS_COMPANY = (
        "cross_company"  # the shown ticker belongs to a DIFFERENT company than the bound row
    )
    LABEL_DRIFT = "label_drift"  # the shown ticker matches NO current master row (rename artifact /
    #   non-equity line / breakage — the audit CLI sub-classifies; MNMD→DFTX is this class)
    UNBOUND = "unbound"  # no security_id — not a coherence question
    MISSING_ROW = (
        "missing_row"  # security_id has no master row under this tenant (exists() territory)
    )


@dataclass(frozen=True)
class CoherenceFinding:
    """One (shown ticker, bound security) verdict. ``bound_*`` carry the master row's identity so a caller
    can say BOTH sides out loud ("shown SIMO — bound MXL 'MAXLINEAR, INC', CIK 0001288469"): a mismatch is
    only actionable when the operator can see who the row actually is."""

    kind: CoherenceKind
    shown_ticker: str | None
    bound_ticker: str | None = None
    bound_name: str | None = None
    bound_cik: str | None = None
    detail: str = ""


def classify_members(
    conn: psycopg.Connection,
    pairs: list[tuple[str | None, UUID | None]],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
) -> list[CoherenceFinding]:
    """Classify ``(shown_ticker, security_id)`` pairs against this tenant's master,
    order-preserving: UNBOUND (no id), MISSING_ROW, OK (no shown ticker, or it matches), RENAMED (a
    former ticker of the row), SIBLING (same CIK, another line), CROSS_COMPANY (only other CIKs
    carry it) or LABEL_DRIFT (no current row carries it). Read-only; each finding carries both
    identities."""
    sids = [sid for _, sid in pairs if sid is not None]
    secs = master.get_many(conn, sids, tenant_id=tenant_id)
    shown_set = {t.strip().upper() for t, sid in pairs if t and sid is not None}
    ciks_by_ticker: dict[str, set[str]] = {}
    former: dict[UUID, set[str]] = {}
    if shown_set:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ticker, cik FROM security_master "
                "WHERE tenant_id = %s AND ticker = ANY(%s) AND cik IS NOT NULL",
                (tenant_id, list(shown_set)),
            )
            for r in cur.fetchall():
                ciks_by_ticker.setdefault(r["ticker"], set()).add(r["cik"])
            cur.execute(
                "SELECT security_id, old_ticker FROM security_ticker_history "
                "WHERE tenant_id = %s AND security_id = ANY(%s) AND old_ticker = ANY(%s)",
                (tenant_id, sids, list(shown_set)),
            )
            for r in cur.fetchall():
                former.setdefault(r["security_id"], set()).add(r["old_ticker"])

    out: list[CoherenceFinding] = []
    for shown, sid in pairs:
        shown_norm = (shown or "").strip().upper()
        if sid is None:
            out.append(CoherenceFinding(kind=CoherenceKind.UNBOUND, shown_ticker=shown))
            continue  # quiet: reported as UNBOUND just above
        row = secs.get(sid)
        if row is None:
            out.append(
                CoherenceFinding(
                    kind=CoherenceKind.MISSING_ROW,
                    shown_ticker=shown,
                    detail="security_id has no master row under this tenant",
                )
            )
            continue  # quiet: reported as MISSING_ROW just above
        bound = dict(
            bound_ticker=row.ticker, bound_name=row.name, bound_cik=row.cik, shown_ticker=shown
        )
        if not shown_norm or (row.ticker or "").upper() == shown_norm:
            out.append(CoherenceFinding(kind=CoherenceKind.OK, **bound))
            continue  # quiet: reported as OK just above
        if shown_norm in former.get(sid, ()):
            out.append(
                CoherenceFinding(
                    kind=CoherenceKind.RENAMED,
                    **bound,
                    detail=f"the same row, renamed {shown_norm} -> {row.ticker} by the company list",
                )
            )
            continue  # quiet: reported as RENAMED just above
        shown_ciks = ciks_by_ticker.get(shown_norm, set())
        if row.cik and row.cik in shown_ciks:
            out.append(
                CoherenceFinding(
                    kind=CoherenceKind.SIBLING,
                    **bound,
                    detail=f"same company (CIK {row.cik}), different instrument line",
                )
            )
        elif shown_ciks:
            out.append(
                CoherenceFinding(
                    kind=CoherenceKind.CROSS_COMPANY,
                    **bound,
                    detail=(
                        f"shown ticker {shown_norm} belongs to CIK "
                        f"{'/'.join(sorted(shown_ciks))}, not the bound row's CIK {row.cik}"
                    ),
                )
            )
        else:
            out.append(
                CoherenceFinding(
                    kind=CoherenceKind.LABEL_DRIFT,
                    **bound,
                    detail=f"shown ticker {shown_norm} matches no current master row",
                )
            )
    return out
