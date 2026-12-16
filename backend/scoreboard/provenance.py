from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

import psycopg

from domain.call import TriggerRef
from domain.config import short_hash
from repositories.calls_repo import RunIdentity

# The Scoreboard's record provenance: did an episode's arm rest on trustworthy ingest? Three marks:
#
#   run stamp       — the arm-date call row's ``ingest_fresh``/``ingest_errors``: an explicit
#                     False = a partial ingest; ``None`` = unknown, never a judgment.
#   freeze window   — the arm date falls inside the EDGAR cache-freeze window, when older facts
#                     could be read while newer filings were hidden.
#   disclosure lag  — how late the insider filings the arm cited became public, keyed on SEC
#                     acceptance (``accepted``, else ``recorded_at``), not our fetch time.
#
# The Scoreboard's honesty layer, never a call or scoring input: composed after ``score_episode``,
# and nothing in ``calls/``, ``pipeline/`` or the write path imports this module. A flag only
# annotates and excludes an episode from the aggregate metrics.

# Max calendar days between an insider fact's event date and its public disclosure: a compliant
# Form 4 is accepted within 2 business days, so beyond 7 is not a promptly disclosed filing.
THAW_LAG_DAYS = 7

# The EDGAR cache-freeze window, inclusive both ends
# (docs/archive/POSTMORTEM_CRON_FREEZE_2026-07.md). Tenant-independent: the freeze was process-wide.
FREEZE_WINDOW = (date(2026, 7, 10), date(2026, 7, 17))


@dataclass(frozen=True)
class EpisodeProvenance:
    """The five per-episode provenance fields (additive on ``ScoredEpisode``)."""

    arm_ingest_fresh: bool | None  # run stamp — None = legacy/unknown, never a judgment
    freeze_era: bool  # arm_date inside FREEZE_WINDOW
    thaw_lag_days: int | None  # disclosure lag — None = no form4 sources / no fact rows (unknown)
    ingest_flagged: bool  # the rollup the badge + the metric-exclusion read
    ingest_note: str | None  # the composed human "why" (invariant #6) — None when clean


def form4_accessions(triggers: list[TriggerRef]) -> list[str]:
    """The form4 accessions cited by these triggers' provenance, the disclosure-lag join key into
    ``fact_insider_txn``. Sorted and deduped so callers batch deterministically.
    """
    return sorted({s.ref for t in triggers for s in t.sources if s.source == "form4" and s.ref})


def thaw_lags(
    conn: psycopg.Connection,
    accessions: list[str],
    *,
    tenant_id: UUID,
    known_at: datetime | None = None,
) -> dict[str, int]:
    """Per-accession disclosure lag in calendar days: ``MIN(COALESCE(accepted, recorded_at))::date
    - MAX(valid_from)``, keyed on public knowability, not our fetch time. ``known_at`` drops rows
    not yet knowable at the pin. Accessions with no fact rows are absent (unknown, so un-flagged).
    """
    if not accessions:
        return {}
    query = (
        "SELECT accession, (MIN(COALESCE(accepted, recorded_at))::date - MAX(valid_from)) AS lag_days "
        "FROM fact_insider_txn "
        "WHERE tenant_id = %(tenant_id)s AND accession = ANY(%(accessions)s)"
    )
    params: dict[str, object] = {"tenant_id": tenant_id, "accessions": accessions}
    if known_at is not None:
        query += " AND COALESCE(accepted, recorded_at) <= %(known_at)s"
        params["known_at"] = known_at
    query += " GROUP BY accession"
    with conn.cursor() as cur:
        cur.execute(query, params)
        return {r["accession"]: r["lag_days"] for r in cur.fetchall()}


def derive_episode_provenance(
    arm_date: date,
    triggers_at_arm: list[TriggerRef],
    *,
    health: dict[date, tuple[bool | None, int | None]],
    lags: dict[str, int],
) -> EpisodeProvenance:
    """Compose one episode's five provenance fields from the arm-date run stamp, the freeze window
    and the batched disclosure-lag map. Pure; called after scoring, never inside it. Each ``None``
    degrades to un-flagged (unknown is not a judgment)."""
    fresh, errors = health.get(arm_date, (None, None))
    freeze_era = FREEZE_WINDOW[0] <= arm_date <= FREEZE_WINDOW[1]
    ep_lags = [lags[a] for a in form4_accessions(triggers_at_arm) if a in lags]
    thaw = max(ep_lags) if ep_lags else None
    thawed_late = thaw is not None and thaw > THAW_LAG_DAYS

    notes: list[str] = []
    if fresh is False:
        count = f" ({errors} name{'s' if errors != 1 else ''} errored)" if errors else ""
        notes.append(f"partial ingest on the arm-date run{count}")
    if freeze_era:
        notes.append("armed inside the 2026-07 EDGAR freeze window")
    if thawed_late:
        notes.append(f"insider source disclosed {thaw}d after its event date")

    return EpisodeProvenance(
        arm_ingest_fresh=fresh,
        freeze_era=freeze_era,
        thaw_lag_days=thaw,
        ingest_flagged=fresh is False or freeze_era or thawed_late,
        ingest_note=" · ".join(notes) if notes else None,
    )


# --- the run identity line ------------------------------------------------------------------------
# Separate from EpisodeProvenance: it answers which policy and code produced a row, and feeds no
# flag, badge or metric exclusion. The frontend renders this string as is, so the hash is shortened
# in one place (``domain.config.short_hash``); the raw values still ride the wire beside it
# (invariant #6).


def run_identity_note(identity: RunIdentity | None) -> str | None:
    """The drawer's one-line "which run wrote this" caption, built from whichever parts are known;
    ``None`` when none are. Not gated on a flag: it is provenance on a drill-down surface.
    """
    if identity is None:
        return None
    parts: list[str] = []
    if identity.config_hash:
        parts.append(f"policy {short_hash(identity.config_hash)}")
    if identity.run_kind:
        parts.append(identity.run_kind)
    if identity.code_sha:
        parts.append(f"code {short_hash(identity.code_sha)}")
    return " · ".join(parts) if parts else None
