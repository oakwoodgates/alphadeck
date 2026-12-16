from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

import duckdb
import psycopg

from db.session import DEFAULT_TENANT_ID
from domain.config import DEFAULT_CONFIG, CallConfig
from domain.market_time import known_at_for_asof
from domain.scopes import DATA_TENANT_ID
from domain.thesis import Thesis
from domain.trading_days import is_scheduled_day
from pipeline.core import assemble_from_pit
from replay.pit import ReplayPointInTimeData
from replay.schema import CallSnapshot
from repositories import thesis_repo
from signals.horizons import call_bounds


def trading_sessions(
    con: duckdb.DuckDBPyConnection,
    security_ids: list[UUID],
    start: date,
    end: date,
    tenant_id: UUID,
) -> list[date]:
    """The EOD sessions to sweep: the dates of ``fact_price_eod`` bars for ``security_ids`` within
    ``[start, end]``, kept only when ``domain.trading_days.is_scheduled_day`` says the market was
    open, so a stray bar dated a closure never becomes a session.
    """
    if not security_ids:
        return []
    placeholders = ", ".join("?" for _ in security_ids)
    rows = con.execute(
        f"SELECT DISTINCT d FROM fact_price_eod "
        f"WHERE tenant_id = ? AND security_id IN ({placeholders}) AND d BETWEEN ? AND ? "
        f"ORDER BY d",
        [str(tenant_id), *[str(s) for s in security_ids], start, end],
    ).fetchall()
    return [r[0] for r in rows if is_scheduled_day(r[0])]


# --- The roster clock -----------------------------------------------------------------------------
# Which names were in the basket at T. The roster is resolved per session, not once per run, at
#
#     known_at_for_asof(T, pin)      (the end of T's night, never later than the run's pin)
#
# so a member added after T is never replayed at T (invariant #1). With ``known_at_mode="pin"`` the
# facts stay capped at the run's pin, so a fact can be known sooner than a membership; that
# direction never invents a member. A session with no basket snapshot falls back to the live roster,
# and ``RosterSource`` says so in the run output.


@dataclass(frozen=True)
class RosterSource:
    """Where one thesis's roster came from across the sweep.

    - ``"snapshot"``: at least one session replayed and every one resolved a point-in-time roster.
    - ``"live_fallback"``: at least one session used the live roster (always, when no ``conn``).
    - ``"no_sessions"``: nothing replayed (an empty basket or no bars), so no roster claim either
      way.
    """

    source: str  # "snapshot" | "live_fallback" | "no_sessions"
    fallback_days: int  # replayed sessions with NO qualifying snapshot (the live roster stood in)
    total_days: int  # replayed sessions in the window (0 => source is "no_sessions")


@dataclass(frozen=True)
class ReplayResult:
    """A whole replay: the per-thesis call timeline PLUS where each thesis's roster came from.

    A named pair rather than a bare tuple so a caller cannot silently unpack it the wrong way round, and so
    the roster provenance is impossible to drop on the floor — every consumer that wants the timelines has
    the label in the same object."""

    timelines: dict[UUID, list[CallSnapshot]]
    roster_sources: dict[UUID, RosterSource]

    @property
    def fallback_theses(self) -> int:
        """How many theses replayed on the live roster for at least one session."""
        return sum(1 for r in self.roster_sources.values() if r.source == "live_fallback")

    @property
    def replayed_theses(self) -> int:
        """How many theses swept at least one session: the denominator for ``note``."""
        return sum(1 for r in self.roster_sources.values() if r.source != "no_sessions")

    def note(self) -> str | None:
        """The one-line roster caption for a run report, or ``None`` when every thesis that replayed
        did so on a point-in-time roster. Both halves of the ratio count only theses with
        sessions."""
        n, m = self.fallback_theses, self.replayed_theses
        if not n:
            return None
        days = sum(
            r.fallback_days for r in self.roster_sources.values() if r.source == "live_fallback"
        )
        which = f"all {m} replayed theses" if n == m else f"{n} of {m} replayed theses"
        return (
            f"{which} recomputed on TODAY's basket for {days} session(s) — no roster snapshot existed "
            "that far back, so their membership is a labeled counterfactual, not the roster of record"
        )


def replay_thesis(
    con: duckdb.DuckDBPyConnection,
    thesis: Thesis,
    *,
    start: date,
    end: date,
    known_at: datetime,
    cfg: CallConfig = DEFAULT_CONFIG,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    conn: psycopg.Connection | None = None,
    known_at_mode: str = "pin",
    data_tenant: UUID = DATA_TENANT_ID,
) -> list[CallSnapshot]:
    """One thesis's call timeline over the window: ``replay_thesis_with_roster`` without the roster
    source. Pass ``conn`` for the per-session roster read."""
    return replay_thesis_with_roster(
        con,
        thesis,
        start=start,
        end=end,
        known_at=known_at,
        cfg=cfg,
        tenant_id=tenant_id,
        conn=conn,
        known_at_mode=known_at_mode,
        data_tenant=data_tenant,
    )[0]


def replay_thesis_with_roster(
    con: duckdb.DuckDBPyConnection,
    thesis: Thesis,
    *,
    start: date,
    end: date,
    known_at: datetime,
    cfg: CallConfig = DEFAULT_CONFIG,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    conn: psycopg.Connection | None = None,
    known_at_mode: str = "pin",
    data_tenant: UUID = DATA_TENANT_ID,
) -> tuple[list[CallSnapshot], RosterSource]:
    """Sweep one thesis's call across the window's sessions through ``assemble_from_pit``, recording
    snapshots only; scoring is a separate pass.

    With ``conn`` the basket is re-resolved per session through ``thesis_repo.get_asof``; without it
    the passed thesis's roster serves every day and reports ``live_fallback``. Sessions come once
    from the passed roster. ``known_at_mode="lockstep"`` caps the facts per session too."""
    sids = [m.security_id for m in thesis.basket if m.security_id is not None]
    sessions = trading_sessions(con, sids, start, end, data_tenant)  # the tape is DATA
    snapshots: list[CallSnapshot] = []
    fallback_days = 0
    # The pit's read bounds, from the same cfg the assembler runs with, so a dial sweep that widens
    # a lookback widens the read with it. Derived once per sweep: it iterates every registered
    # detector.
    bounds = call_bounds(cfg)
    for t in sessions:
        roster = thesis
        if conn is not None:
            roster_known_at = known_at_for_asof(t, known_at)
            if thesis_repo.snapshot_exists_asof(conn, thesis.id, roster_known_at):
                roster = (
                    thesis_repo.get_asof(conn, thesis.id, roster_known_at, workspace=tenant_id)
                    or thesis
                )
            else:
                fallback_days += 1  # no snapshot that far back — the live roster stands in, LOUDLY
        # The prefetch scope is the roster as resolved at T, so the batch never reads a member the
        # call at T cannot see. "pin" caps the facts at the run-wide pin; "lockstep" caps them at
        # the same per-session instant as the roster ("what was disclosed by the end of day T?").
        pit = ReplayPointInTimeData(
            con,
            asof=t,
            known_at=known_at_for_asof(t, known_at) if known_at_mode == "lockstep" else known_at,
            data_tenant=data_tenant,
            workspace=tenant_id,
            basket=[m.security_id for m in roster.basket if m.security_id is not None],
            bounds=bounds,
        )
        snapshots.append(CallSnapshot.from_card(assemble_from_pit(pit, roster, t, cfg)))
    total_days = len(sessions)
    # A thesis that swept NO sessions made no roster claim — it must not read as a clean point-in-time
    # run just because its fallback count is vacuously zero. `snapshot` therefore REQUIRES having
    # actually replayed something.
    if total_days == 0:
        label = "no_sessions"
    elif conn is not None and fallback_days == 0:
        label = "snapshot"
    else:
        label = "live_fallback"
    source = RosterSource(
        source=label,
        fallback_days=fallback_days if conn is not None else total_days,
        total_days=total_days,
    )
    return snapshots, source


def replay_all(
    conn: psycopg.Connection,
    con: duckdb.DuckDBPyConnection,
    *,
    start: date,
    end: date,
    known_at: datetime,
    cfg: CallConfig = DEFAULT_CONFIG,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    known_at_mode: str = "pin",
    data_tenant: UUID = DATA_TENANT_ID,
) -> ReplayResult:
    """Replay every thesis in the workspace over the window, resolving each roster per session.
    Returns the per-thesis timelines and roster sources. ``cfg`` lets a caller sweep the dials.

    Beyond the basket and the mirrored ``fact_thesis_catalyst``, the thesis definition (narrative,
    kill criteria) is read from the current database (``docs/REPLAY.md``, "Known limitation").
    """
    timelines: dict[UUID, list[CallSnapshot]] = {}
    roster_sources: dict[UUID, RosterSource] = {}
    for thesis in thesis_repo.list_all(conn, workspace=tenant_id):
        snaps, source = replay_thesis_with_roster(
            con,
            thesis,
            start=start,
            end=end,
            known_at=known_at,
            cfg=cfg,
            tenant_id=tenant_id,
            conn=conn,
            known_at_mode=known_at_mode,
            data_tenant=data_tenant,
        )
        timelines[thesis.id] = snaps
        roster_sources[thesis.id] = source
    return ReplayResult(timelines=timelines, roster_sources=roster_sources)
