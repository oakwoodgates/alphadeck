from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from domain.config import short_hash
from replay.metrics import compute_metrics
from replay.schema import CallSnapshot, Episode, Outcome
from scoreboard.assemble import _censor_leading_warming
from scoreboard.cells import MIN_N
from scoreboard.schema import ReplaySnapshot, ReplayThesisHistory, ScoredEpisode

# The replay snapshot builder: a replay run, flattened into the Scoreboard's own vocabulary (replayed,
# scored arm episodes with the record-honesty flags). ``build_snapshot()`` is PURE and duckdb-free (testable
# without the .[replay] extra), and this module must keep importing in the lean prod image (the lean-import
# test pins it).
#
# Its caller is the backtest ledger (``backtest/ledger.py``): `/backtest` renders its drill-down
# through the Scoreboard's components, so its rows are built here.


class _Realized(Protocol):  # what compute_metrics' withheld leg needs — duck-typed like the scorer
    def first_close_on_or_after(self, security_id: UUID, d: date) -> tuple[date, float] | None: ...
    def last_close_through(self, security_id: UUID, through: date) -> tuple[date, float] | None: ...


@dataclass(frozen=True)
class ThesisMeta:
    """The display metadata the artifact carries per thesis (resolved at snapshot time)."""

    tenant_id: UUID | None
    name: str
    ticker: str | None
    basket_size: int


def _triggers_at_arm(snaps: list[CallSnapshot], ep: Episode):
    """The member's fired evidence on the ARM-DATE snapshot (MemberRow now carries triggers) —
    the same WHY the forward record reads from the arm-date card (invariant #6)."""
    for s in snaps:
        if s.asof == ep.arm_date:
            for m in s.members:
                if m.security_id == ep.security_id and m.tier == "armed":
                    return list(m.triggers)
    return []


def build_snapshot(
    timeline: dict[UUID, list[CallSnapshot]],
    scored: list[tuple[Episode, Outcome]],
    *,
    thesis_meta: dict[UUID, ThesisMeta],
    window_start: date,
    window_end: date,
    pin: datetime,
    generated_at: datetime,
    matured_asof: date,
    record_began: date | None,
    realized: _Realized | None = None,
    single_name_security: dict[UUID, UUID] | None = None,
    roster_fallback_theses: int = 0,
    roster_source_note: str | None = None,
    config_hash: str | None = None,
    code_sha: str | None = None,
) -> ReplaySnapshot:
    """Flatten a replay run into the artifact. Pure (no DB, no duckdb, no clock).

    ``censored_start`` = armed on the thesis's first replayed day; ``matured`` = ``exit_by`` on or
    before ``matured_asof`` (replay reads forward without bound, so maturity is judged at the data
    edge). Metrics judge only matured, non-censored episodes, the live summary's rule."""
    by_thesis: dict[UUID, list[tuple[Episode, Outcome]]] = {}
    for ep, out in scored:
        by_thesis.setdefault(ep.thesis_id, []).append((ep, out))

    theses: list[ReplayThesisHistory] = []
    eligible: list[Outcome] = []
    n_censored = 0
    for tid, meta in thesis_meta.items():
        snaps = timeline.get(tid, [])
        first_replayed = snaps[0].asof if snaps else None
        episodes: list[ScoredEpisode] = []
        for ep, out in by_thesis.get(tid, []):
            censored = first_replayed is not None and ep.arm_date == first_replayed
            matured = ep.exit_by is not None and ep.exit_by <= matured_asof
            if censored:
                n_censored += 1
            elif matured:
                eligible.append(out)
            episodes.append(
                ScoredEpisode(
                    episode=ep,
                    outcome=out,
                    status="open" if ep.dearm_date is None else "closed",
                    matured=matured,
                    censored_start=censored,
                    triggers_at_arm=_triggers_at_arm(snaps, ep),
                )
            )
        theses.append(
            ReplayThesisHistory(
                thesis_id=tid,
                tenant_id=meta.tenant_id,
                name=meta.name,
                ticker=meta.ticker,
                basket_size=meta.basket_size,
                episodes=episodes,
            )
        )

    metrics = compute_metrics(
        eligible,
        timeline={tid: _censor_leading_warming(s) for tid, s in timeline.items()},
        realized=realized,
        single_name_security=single_name_security,
    )
    overlaps = record_began is not None and window_end >= record_began
    # The banner names which dials (the policy hash, shortened here by `domain.config.short_hash` so
    # the frontend computes nothing) and which roster the run used. Policy comes first: it is the
    # stronger claim about what the numbers mean. The roster note is composed lowercase and is cased
    # on its first character only: `str.capitalize()` would lowercase the rest of it.
    policy_label = f"policy {short_hash(config_hash)}" if config_hash else None
    policy = f" {policy_label.capitalize()}." if policy_label else ""
    roster_clause = (
        f" {roster_source_note[0].upper()}{roster_source_note[1:]}."
        if roster_source_note
        else " Rosters are point-in-time."
    )
    banner = (
        f"REPLAYED — today's code + dials over historical facts (window {window_start} → "
        f"{window_end}, pinned {pin.date()}); NOT the record."
        + policy
        + roster_clause
        + f" {len(eligible)} episodes eligible for metrics "
        f"(matured + non-censored; gate n<{MIN_N})."
        + (
            " WARNING: the window overlaps the forward record — arms may appear in both sections."
            if overlaps
            else ""
        )
    )
    n_episodes = sum(len(t.episodes) for t in theses)
    return ReplaySnapshot(
        generated_at=generated_at.isoformat(),
        window_start=window_start,
        window_end=window_end,
        known_at_pin=pin.isoformat(),
        record_began=record_began,
        window_overlaps_record=overlaps,
        roster_fallback_theses=roster_fallback_theses,
        roster_source_note=roster_source_note,
        config_hash=config_hash,
        code_sha=code_sha,
        policy_label=policy_label,
        banner=banner,
        min_n=MIN_N,
        n_theses=len(theses),
        n_episodes=n_episodes,
        n_censored=n_censored,
        n_eligible=len(eligible),
        metrics=metrics.metrics,
        theses=theses,
    )
