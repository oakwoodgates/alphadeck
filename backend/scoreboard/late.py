"""The late-row reading: a call-of-record recorded after its night closed never defines an episode.

A late row is a non-reconstructed ``calls`` row recorded at or after its night's on-time window
closed (``pipeline.night_coverage.is_late``); it may have read a filing accepted after that night.
Under ``Settings.scoreboard_exclude_late`` Scoreboard reads drop late rows before the per-as-of
dedup, so an on-time row wins and a late-only night reads like a cron gap. Lateness is derived on
read; nothing is deleted or marked.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, tzinfo
from uuid import UUID

import psycopg

from domain.market_time import market_tz
from domain.scopes import WORKSPACE_ANY, WorkspaceScope
from domain.settings import get_settings
from pipeline.night_coverage import is_late, next_edgar_open
from repositories import calls_repo
from scoreboard.schema import LateNight


def resolve_exclude_late(exclude_late: bool | None = None) -> bool:
    """The Scoreboard's late-night read policy for one read: an explicit bool wins (the request's
    ``include_late`` override, inverted by the router), ``None`` = the configured
    ``Settings.scoreboard_exclude_late``. One resolution per
    request, threaded down, so every read in that request applies the same policy."""
    if exclude_late is None:
        return get_settings().scoreboard_exclude_late
    return exclude_late


def _late(stamp: Mapping, tz: tzinfo) -> bool:
    """One ``calls_repo.call_stamps`` row judged: non-reconstructed AND recorded at/after its night's
    on-time window closed. A reconstructed row is never "late" — it is set aside on its own marker.
    """
    return not stamp["reconstructed"] and is_late(stamp["recorded_at"], stamp["asof"], tz=tz)


def late_call_ids(
    conn: psycopg.Connection, thesis_id: UUID, *, tz: tzinfo | None = None
) -> frozenset[UUID]:
    """The ids of one thesis's LATE rows — what its record reads drop under the late-excluding reading.
    One read of the thesis's row stamps (never the cards). ``tz`` defaults to the market timezone.
    """
    tz = tz or market_tz()
    return frozenset(
        s["id"] for s in calls_repo.call_stamps(conn, thesis_id=thesis_id) if _late(s, tz)
    )


def late_call_ids_by_thesis(
    conn: psycopg.Connection,
    thesis_ids: Sequence[UUID],
    *,
    upto: date | None = None,
    tz: tzinfo | None = None,
) -> dict[UUID, frozenset[UUID]]:
    """Batch form of ``late_call_ids``: ``thesis_id -> frozenset of late call ids`` in ONE stamps
    query. ``upto`` optionally caps at ``asof <= upto`` (matching a Scoreboard / diff read). Read-only.
    """
    ids = list(dict.fromkeys(thesis_ids))
    if not ids:
        return {}
    tz = tz or market_tz()
    grouped: dict[UUID, set[UUID]] = {tid: set() for tid in ids}
    for s in calls_repo.call_stamps(conn, thesis_ids=ids, upto=upto):
        if _late(s, tz):
            grouped[s["thesis_id"]].add(s["id"])
    return {tid: frozenset(v) for tid, v in grouped.items()}


def judge_late_nights(stamps: Iterable[Mapping], *, tz: tzinfo) -> list[LateNight]:
    """PURE: every (thesis, as-of) holding at least one late row, from ``call_stamps``-shaped rows, ordered
    by as-of then thesis name. ``earlier_recorded_at`` = the stamp of the night's winning row under the
    late-excluding reading (the highest-``seq`` non-late, non-reconstructed row) — ``None`` when the night
    has none and reads like a cron gap."""
    by_night: dict[tuple[UUID, date], list[Mapping]] = {}
    for s in stamps:
        by_night.setdefault((s["thesis_id"], s["asof"]), []).append(s)
    out: list[LateNight] = []
    for (thesis_id, asof), rows in by_night.items():
        late = [r for r in rows if _late(r, tz)]
        if not late:
            continue  # quiet: no late row that night
        kept = [r for r in rows if not r["reconstructed"] and not _late(r, tz)]
        winner = max(kept, key=lambda r: r["seq"]) if kept else None
        out.append(
            LateNight(
                thesis_id=thesis_id,
                thesis_name=late[0]["thesis_name"],
                asof=asof,
                recorded_at=min(r["recorded_at"] for r in late),
                edgar_open=next_edgar_open(asof, tz),
                n_rows=len(late),
                earlier_recorded_at=winner["recorded_at"] if winner else None,
            )
        )
    out.sort(key=lambda n: (n.asof, n.thesis_name, str(n.thesis_id)))
    return out


def late_nights(
    conn: psycopg.Connection,
    *,
    upto: date,
    tz: tzinfo | None = None,
    workspace: WorkspaceScope = WORKSPACE_ANY,
) -> list[LateNight]:
    """The banner's list: every (thesis, as-of <= ``upto``) holding a late row, scoped to ``workspace``
    (defaulting to ``WORKSPACE_ANY`` for ledger-wide reads), listed under BOTH readings.
    Capped at ``upto`` so a scrubbed-back view names only nights it can see. Read-only."""
    return judge_late_nights(
        calls_repo.call_stamps(conn, upto=upto, workspace=workspace), tz=tz or market_tz()
    )


def judge_late_only_nights(stamps: Iterable[Mapping], *, tz: tzinfo) -> list[LateNight]:
    """PURE: the entries of ``judge_late_nights`` with ``earlier_recorded_at is None``: a late row
    and no row the late-excluding reading would score. Admin coverage counts such a night as
    recorded while the Scoreboard shows a gap, so the Admin readout lists them. A night with any
    non-late, non-reconstructed row is not listed."""
    return [n for n in judge_late_nights(stamps, tz=tz) if n.earlier_recorded_at is None]


def late_only_nights(
    conn: psycopg.Connection, *, asofs: Sequence[date], tz: tzinfo | None = None
) -> list[LateNight]:
    """``judge_late_only_nights`` over every thesis's rows for the nights in ``asofs`` (the Admin coverage
    window; all tenants, every thesis — the coverage read's scope). One read of the row stamps, never the
    cards; ``[]`` for no nights. Read-only; the caller owns the connection."""
    if not asofs:
        return []
    return judge_late_only_nights(calls_repo.call_stamps(conn, asofs=asofs), tz=tz or market_tz())
