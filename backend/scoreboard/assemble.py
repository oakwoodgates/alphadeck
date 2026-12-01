from __future__ import annotations

from datetime import date, datetime, timedelta
from uuid import UUID

import psycopg

from domain.enums import State
from domain.scopes import DATA_TENANT_ID, WorkspaceScope
from replay.metrics import MIN_N, compute_metrics
from replay.schema import CallSnapshot
from repositories import calls_repo
from repositories.editions_repo import Edition
from scoreboard.late import late_nights
from scoreboard.prices import PgRealizedPrices
from scoreboard.record import scoreboard_records
from scoreboard.schema import ScoreboardResult, ScoreboardSummary

# The full assembly: the record walk + replay's claim-tied metric set over ELIGIBLE outcomes only —
# matured (the episode's own exit_by elapsed; a running return must never drift inside a metric
# before the claim's own deadline) AND non-censored (the record saw the arm) AND clean-ingest (2d:
# the arm's provenance is un-flagged — a freeze-era/partial/thawed-late arm stays ledger-visible but
# never shapes an aggregate). The timeline handed to the withheld-arm metric is censor-trimmed the
# same way: a warming run already open on the record's FIRST card has an unknowable start — dropped,
# never guessed (deliberate, named limitation: those warming-run timelines are NOT provenance-
# filtered — episodes are the provenance unit; see docs/SCOREBOARD.md). The banner keeps the whole
# layer honest: an instrument, not a claim, until n accrues.


class _RoutedPrices:
    """``compute_metrics`` takes ONE realized reader; tenants are per-thesis. Routes each read to
    the owning name's tenant (single-name sids — the withheld metric's whole universe)."""

    def __init__(
        self,
        conn: psycopg.Connection,
        sid_tenant: dict[UUID, UUID],
        cap: date,
        known_at: datetime | None,
        *,
        reader: PgRealizedPrices | None = None,
        market_edge: date | None = None,
    ) -> None:
        self._conn = conn
        self._sid_tenant = sid_tenant
        self._cap = cap
        self._known_at = known_at
        self._market_edge = market_edge
        self._readers: dict[UUID, PgRealizedPrices] = {}
        if reader is not None:
            self._readers[reader.tenant_id] = reader

    def _for(self, security_id: UUID) -> PgRealizedPrices:
        # the price tape is DATA (domain.scopes): one data-tenant reader, whichever workspace holds the name
        tenant = DATA_TENANT_ID
        if tenant not in self._readers:
            self._readers[tenant] = PgRealizedPrices(
                self._conn,
                tenant_id=tenant,
                cap=self._cap,
                known_at=self._known_at,
                market_edge=self._market_edge,
            )
        return self._readers[tenant]

    def first_close_on_or_after(self, security_id: UUID, d: date):
        return self._for(security_id).first_close_on_or_after(security_id, d)

    def last_close_through(self, security_id: UUID, through: date):
        return self._for(security_id).last_close_through(security_id, through)

    def closes_between(self, security_id: UUID, start: date, end: date):
        return self._for(security_id).closes_between(security_id, start, end)

    def bars_between(self, security_id: UUID, start: date, end: date):
        # Protocol completeness only: this shim serves the WITHHELD-arm metric, which never calls
        # ``score_episode``. Present so the routed reader stays a full duck-typed peer of both
        # ``RealizedPrices`` twins rather than a partial double that fails the day it is passed one.
        return self._for(security_id).bars_between(security_id, start, end)

    def tape_edge(self, security_id: UUID, on_or_after: date):
        # Protocol completeness, as above — and it routes by tenant like every other read, so it can
        # never answer from the wrong tenant's tape if a future caller does reach it.
        return self._for(security_id).tape_edge(security_id, on_or_after)

    def market_tape_edge(self, security_id: UUID):
        # The one method on this protocol whose answer is per-TENANT rather than per-security, which
        # is exactly why it still takes the security: this shim is the multi-tenant peer, and it has
        # nothing else to route on. Each underlying reader caches its own, so a repeated call costs
        # one scan per tenant, not per call.
        return self._for(security_id).market_tape_edge(security_id)


def _censor_leading_warming(snaps: list[CallSnapshot]) -> list[CallSnapshot]:
    """Drop a warming-with-conviction run that is already OPEN on the record's first card — its
    start is unknowable (the record began mid-warm), so the withheld metric never prices it.
    Later runs are untouched (they have a visible non-warming boundary before them)."""
    i = 0
    while (
        i < len(snaps) and snaps[i].state is State.WARMING and snaps[i].conviction_grade is not None
    ):
        i += 1
    return snaps[i:]


def assemble_scoreboard(
    conn: psycopg.Connection,
    *,
    asof: date,
    include_archived: bool = True,
    known_at: datetime | None = None,
    exclude_late: bool | None = None,
    edition: Edition | None = None,
    workspace: WorkspaceScope,
) -> ScoreboardResult:
    """The Scoreboard, assembled: every thesis's scored record + the aggregate metric summary.
    Read-only end to end (compute-on-read; the walk and the metric pass write nothing).
    ``exclude_late`` is the L1 late-night read policy (None = the setting) — resolved once by
    ``scoreboard_records`` and reported back on the summary (``late_policy``).

    ``edition`` (editions S4): ``None`` = Edition 0, the record, exactly as above. A stored edition is read
    from its frozen pages; a re-run has no reconstructed or late rows, so those lists come back
    empty and the policy reads ``n/a``, and the banner names the edition rather than the record.
    """
    # ONE shared price reader across scoreboard_records + compute_metrics so prefetched price tapes
    # and the cached market_tape_edge are reused with zero duplicate fact_price_eod scans.
    prices = PgRealizedPrices(conn, tenant_id=DATA_TENANT_ID, cap=asof, known_at=known_at)
    result, timelines, single_name = scoreboard_records(
        conn,
        asof,
        include_archived=include_archived,
        known_at=known_at,
        exclude_late=exclude_late,
        edition=edition,
        workspace=workspace,
        prices=prices,
    )
    eligible = [
        e.outcome
        for t in result.theses
        for e in t.episodes
        if e.matured and not e.censored_start and not e.ingest_flagged
    ]
    trimmed = {tid: _censor_leading_warming(snaps) for tid, snaps in timelines.items()}
    withheld_sids = {
        single_name[tid]
        for tid, snaps in trimmed.items()
        if tid in single_name
        and any(s.state is State.WARMING and s.conviction_grade is not None for s in snaps)
    }
    prices.prefetch(withheld_sids)
    # the price tape is DATA (domain.scopes): every single-name security reads its bars from the data tenant
    sid_tenant = {sid: DATA_TENANT_ID for sid in single_name.values()}
    metrics = compute_metrics(
        eligible,
        timeline=trimmed,
        realized=_RoutedPrices(conn, sid_tenant, asof, known_at, reader=prices),
        single_name_security=single_name,
    )
    record_began = min(
        (t.first_call_asof for t in result.theses if t.first_call_asof), default=None
    )
    began = f"record began {record_began}" if record_began else "no call-of-record yet"
    # 2e — the maturity horizon: the countdown behind the mute gate, derived from episodes already
    # in hand (asof-pure — a scrubbed view's countdown is coherent from that asof). next_maturity /
    # n_maturing_30d are LEDGER-WIDE (open or closed, flagged or not: every episode is still judged
    # at its own deadline); the PROJECTION respects the eligibility rule — only non-censored,
    # non-flagged future maturities can advance the eligible pool toward MIN_N. A projection over
    # currently-recorded episodes, never a promise.
    future = sorted(
        e.episode.exit_by
        for t in result.theses
        for e in t.episodes
        if e.episode.exit_by is not None and e.episode.exit_by > asof
    )
    candidates = sorted(
        e.episode.exit_by
        for t in result.theses
        for e in t.episodes
        if e.episode.exit_by is not None
        and e.episode.exit_by > asof
        and not e.censored_start
        and not e.ingest_flagged
    )
    need = MIN_N - len(eligible)
    if edition is not None:
        first = f"first night {record_began}" if record_began else "no page yet"
        result.summary = ScoreboardSummary(
            banner=(
                f"EDITION {edition.number} — today's rules re-run from each "
                f"company's join date, judged on the public clock; NOT A CLAIM — {first}; "
                f"{len(eligible)} episodes eligible for metrics (matured + non-censored; gate "
                f"n<{MIN_N}); open, immature and censored episodes (an arm on an estimated join night "
                "included) are ledger-only."
            ),
            min_n=MIN_N,
            n_eligible=len(eligible),
            record_began=record_began,
            metrics=metrics.metrics,
            next_maturity=future[0] if future else None,
            n_maturing_30d=sum(1 for d in future if d <= asof + timedelta(days=30)),
            projected_min_n_date=candidates[need - 1] if 0 < need <= len(candidates) else None,
            # a re-run computes every page the same way: nothing reconstructed or late
            reconstructed_nights=[],
            late_policy="n/a",
            late_nights=[],
        )
        return result
    result.summary = ScoreboardSummary(
        banner=(
            f"FORWARD RECORD, NOT A CLAIM — {began}; {len(eligible)} episodes eligible for "
            f"metrics (matured + non-censored + clean-ingest; gate n<{MIN_N}); open, immature, "
            "censored, and ingest-flagged episodes are ledger-only."
        ),
        min_n=MIN_N,
        n_eligible=len(eligible),
        record_began=record_began,
        metrics=metrics.metrics,
        next_maturity=future[0] if future else None,
        n_maturing_30d=sum(1 for d in future if d <= asof + timedelta(days=30)),
        projected_min_n_date=candidates[need - 1] if 0 < need <= len(candidates) else None,
        # the nights the record walk had NOTHING honest for (every row reconstructed — the rule in
        # scoreboard/record.py): scoped to this workspace and capped at asof, so a scrubbed view
        # names only nights it can see and never leaks another workspace's nights; a night with an
        # honest row beside a reconstruction is scored, not listed
        reconstructed_nights=calls_repo.reconstructed_asofs(conn, upto=asof, workspace=workspace),
        # L1 — WHICH late reading this is, and the nights holding a row recorded after the next EDGAR
        # open (asof-capped, workspace-scoped — the same scope). Listed in BOTH readings, like the above.
        late_policy="excluded" if result.exclude_late else "included",
        late_nights=late_nights(conn, upto=asof, workspace=workspace),
    )
    return result
