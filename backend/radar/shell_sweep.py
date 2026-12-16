"""The SPAC shell sweep: facts-only blank-check enrichment for the master's un-enriched
SPAC-structured names.

A CIK with a NULL ``sector`` never flags as a blank check and its radar events drop, so the sweep
stores its SEC SIC through ``enrich_for_ciks``. The name pattern only selects which CIKs to fetch;
SEC's ``sicDescription`` is the sole authority (invariant #3). No LLM. A per-CIK fault goes on
``errors`` and the CIK is re-selected next run (invariant #9). Never imports ``calls/``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

import psycopg

from domain.scopes import DATA_TENANT_ID
from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from radar import repo
from securities import master
from workbench.enrichment import enrich_for_ciks


@dataclass
class ShellSweepResult:
    """One sweep pass's receipt. Loudness marks the exception: ``admitted`` (the coverage gap
    closing) and ``flipped`` (a de-SPAC caught — it stops flagging) are CIK lists; the common
    quiet outcomes (``other`` — an operating "...Acquisition Corp" enriched to its real SIC;
    ``reconfirmed`` — a re-swept shell still 6770) are counts."""

    candidates: int = 0  # selected this run, pre-cap (un-enriched + known shells when reenrich)
    attempted: int = 0  # after the cap
    enriched: int = 0
    admitted: list[str] = field(default_factory=list)  # NULL sector -> Blank Checks
    flipped: list[str] = field(default_factory=list)  # Blank Checks -> other (reenrich only)
    other: int = 0  # NULL sector -> a non-6770 SIC (the FACT II shape; correct + quiet)
    reconfirmed: int = 0  # Blank Checks -> still Blank Checks (reenrich; quiet)
    skipped: int = 0  # per-CIK faults; == len(errors)
    remaining: int = 0  # candidates beyond the cap (self-continues next run)
    errors: list[str] = field(default_factory=list)
    edgar_fetches: int = 0

    @property
    def summary(self) -> str:
        parts = [
            f"{self.candidates} candidates",
            f"{self.enriched} enriched (+{len(self.admitted)} Blank Checks, {self.other} other)",
            f"{self.edgar_fetches} EDGAR fetches",
        ]
        if self.reconfirmed:
            parts.append(f"{self.reconfirmed} reconfirmed")
        if self.flipped:
            parts.append(f"{len(self.flipped)} de-SPAC'd (no longer flag)")
        if self.remaining:
            parts.append(f"remaining={self.remaining} (capped — self-continues next run)")
        if self.errors:
            parts.append(f"{len(self.errors)} ERRORS")
        return " · ".join(parts)


def select_unenriched_candidates(
    conn: psycopg.Connection, *, tenant_id: UUID = DATA_TENANT_ID
) -> list[str]:
    """CIKs that look SPAC-structured (a units ``U`` ticker sibling or an "acquisition corp" name)
    with no non-NULL ``sector`` on any row: the fetch selector, never a classifier.

    Liberal by design (invariant #9); the SEC SIC decides. Enriched CIKs drop out. Ordered by CIK so
    the cap defers a deterministic tail. No ``valid_to`` filter: identity rows update in place.
    """
    with conn.cursor() as cur:
        cur.execute(
            """WITH cur AS (
                   SELECT cik, ticker, name, sector FROM security_master
                   WHERE tenant_id = %s AND cik IS NOT NULL
               ),
               units AS (
                   SELECT DISTINCT m1.cik FROM cur m1
                   JOIN cur m2 ON m2.cik = m1.cik AND m2.ticker = m1.ticker || 'U'
                   WHERE m1.ticker IS NOT NULL
               ),
               acq  AS (SELECT DISTINCT cik FROM cur WHERE name ~* 'acquisition (corp|holdings|company)'),
               cand AS (SELECT cik FROM units UNION SELECT cik FROM acq),
               sect AS (SELECT cik, max(sector) AS sector FROM cur GROUP BY cik)
               SELECT c.cik FROM cand c JOIN sect s USING (cik)
               WHERE s.sector IS NULL
               ORDER BY c.cik""",
            (tenant_id,),
        )
        return [row["cik"] for row in cur.fetchall()]


def select_known_shells_lru(
    conn: psycopg.Connection, *, tenant_id: UUID = DATA_TENANT_ID
) -> list[str]:
    """The re-enrich pool: every CIK enriched ``Blank Checks``, least recently enriched first.

    The order is load-bearing: re-enrich is not incremental, so a capped pass in any other order
    would redo the same first rows forever. ``NULLS FIRST`` re-checks never-enriched rows soonest.
    """
    with conn.cursor() as cur:
        cur.execute(
            """SELECT cik FROM (
                   SELECT cik, min(enriched_at) AS oldest
                   FROM security_master
                   WHERE tenant_id = %s AND sector = %s AND cik IS NOT NULL
                   GROUP BY cik
               ) shells ORDER BY oldest ASC NULLS FIRST, cik""",
            (tenant_id, repo.BLANK_CHECKS),
        )
        return [row["cik"] for row in cur.fetchall()]


def run_shell_sweep(
    conn: psycopg.Connection,
    *,
    allow_live: bool = True,
    cap: int = 300,
    reenrich: bool = False,
    user_agent: str | None = None,
    edgar_client: EdgarClient | None = None,
    tenant_id: UUID = DATA_TENANT_ID,
) -> ShellSweepResult:
    """One sweep pass: select, enrich through ``enrich_for_ciks`` (per CIK), and classify the
    outcome for the receipt.

    ``reenrich=True`` adds the known-shell set after the un-enriched candidates, so a de-SPAC'd
    shell's SIC flip is caught. ``cap`` bounds the run; a capped run reports ``remaining`` and
    continues next run. Commits per CIK, so a crash keeps its progress. Idempotent:
    ``master.enrich`` updates in place.
    """
    # The recurring TTL: a recurring pass never reads a daytime-warm mutable key (rationale at
    # ``ingest.edgar.client.RECURRING_CACHE_TTL_S``). This leg reads a CIK's current
    # ``submissions/CIK<10>.json`` for its ``sicDescription``, so a warm index would hide a
    # de-SPAC'd shell's SIC flip. The selector bounds the cost (``cap``; enriched CIKs drop out).
    client = edgar_client or EdgarClient(
        allow_live=allow_live, user_agent=user_agent, cache_ttl_s=RECURRING_CACHE_TTL_S
    )
    result = ShellSweepResult()

    unenriched = select_unenriched_candidates(conn, tenant_id=tenant_id)
    shell_pool = select_known_shells_lru(conn, tenant_id=tenant_id) if reenrich else []
    shell_set = set(shell_pool)
    # disjoint by construction (NULL vs non-NULL sector); dedup defensively, order preserved
    cands: list[str] = []
    seen: set[str] = set()
    for cik in [*unenriched, *shell_pool]:
        if cik not in seen:
            seen.add(cik)
            cands.append(cik)

    result.candidates = len(cands)
    to_sweep = cands[: max(cap, 0)]
    result.attempted = len(to_sweep)
    result.remaining = len(cands) - len(to_sweep)

    # canonical row per CIK (identity is company-level — one submissions doc enriches the
    # ``is_primary`` row, the row every CIK->id read resolves to; the enrich_identity pattern)
    sid_by_cik = master.ids_for_ciks(conn, to_sweep, tenant_id=tenant_id)

    for cik in to_sweep:
        sid = sid_by_cik.get(cik)
        if sid is None:  # can't happen for selector-sourced CIKs — loud, never silent (#9)
            result.skipped += 1
            result.errors.append(f"CIK {cik}: no canonical master id resolved")
            continue
        # one-entry map per candidate: the shared writer's semantics unchanged (genuine-doc
        # guard, commit-per-CIK), but the outcome is attributable to THIS cik for the receipt
        counts = enrich_for_ciks(conn, client, {cik: sid}, tenant_id=tenant_id)
        if counts["enriched"]:
            result.enriched += 1
            sec = master.get(conn, sid, tenant_id=tenant_id)
            now_blank = sec is not None and sec.sector == repo.BLANK_CHECKS
            if cik in shell_set:  # was Blank Checks before this run (the re-enrich pool)
                if now_blank:
                    result.reconfirmed += 1
                else:
                    result.flipped.append(cik)
            else:  # was un-enriched (NULL sector)
                if now_blank:
                    result.admitted.append(cik)
                else:
                    result.other += 1
        else:
            result.skipped += 1
            result.errors.append(
                f"CIK {cik}: enrich skipped (fetch/parse/write fault — "
                "left un-enriched, retried next run)"
            )

    result.edgar_fetches = client.live_fetches
    return result
