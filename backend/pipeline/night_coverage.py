"""Per-(thesis, night) coverage and the on-time window: does each thesis have that night's record?

- on time: a non-reconstructed row in ``[RUN_AT on D, next EDGAR open)``; weekdays, holidays
  included, because EDGAR, not the NYSE, ends the window;
- late: recorded at or after that end;
- covered: a non-reconstructed row after the cutoff, late rows included;
- resolved: covered, or filled by a reconstructed row;
- expected: created before the cutoff, not archived before it.

Pure judgment, read-only reads.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, tzinfo
from typing import Literal
from uuid import UUID

import psycopg

# EDGAR's next open, the on-time window's upper bound, is defined once in ``domain.market_time``.
# Re-exported here for existing ``from pipeline.night_coverage import next_edgar_open`` callers.
from domain.market_time import next_edgar_open
from domain.scopes import WORKSPACE_ANY
from repositories import calls_repo, thesis_repo


def night_cutoff(asof: date, run_at: time, tz: tzinfo) -> datetime:
    """That night's ``RUN_AT`` in market time: the covered-night cutoff."""
    return datetime.combine(asof, run_at, tzinfo=tz)


def on_time_window(asof: date, run_at: time, tz: tzinfo) -> tuple[datetime, datetime]:
    """``[start, end)``: a row for ``asof`` is on time when recorded in it, from that night's
    ``RUN_AT`` to the next weekday's EDGAR open. Shared by the catch-up skip and ``is_late``."""
    return night_cutoff(asof, run_at, tz), next_edgar_open(asof, tz)


def is_on_time(recorded_at: datetime, asof: date, *, run_at: time, tz: tzinfo) -> bool:
    """Was a row for ``asof`` recorded inside its on-time window? (Reconstructed-ness is the caller's.)"""
    start, end = on_time_window(asof, run_at, tz)
    return start <= recorded_at < end


def is_late(recorded_at: datetime, asof: date, *, tz: tzinfo) -> bool:
    """Was a row for ``asof`` recorded at or after the next weekday's EDGAR open? Such a row can
    have read a filing accepted after the night. A row before ``RUN_AT`` is a daytime row, not a
    late one. Reconstructed-ness is the caller's."""
    return recorded_at >= next_edgar_open(asof, tz)


NightTiming = Literal["current", "past", "late"]


def night_timing(asof: date, at: datetime, *, tz: tzinfo) -> NightTiming:
    """How a record made at ``at`` for night ``asof`` relates to that night, for a push's label.

    ``"late"`` past the on-time window (``is_late``); ``"past"`` on time but ``asof`` is no longer
    today in market time; ``"current"`` otherwise (no label). Pure."""
    if is_late(at, asof, tz=tz):
        return "late"
    if asof < at.astimezone(tz).date():
        return "past"
    return "current"


@dataclass(frozen=True)
class ThesisSpan:
    """When a thesis existed: ``created_at`` (aware) and ``archived_at`` (aware, ``None`` = live)."""

    thesis_id: UUID
    created_at: datetime
    archived_at: datetime | None = None

    def expected_at(self, cutoff: datetime) -> bool:
        """Was this thesis in the roster of the pass due at ``cutoff``? Created before it, and not
        archived before it: archiving after a missed night must not hide that hole."""
        if self.created_at >= cutoff:
            return False
        return self.archived_at is None or self.archived_at >= cutoff


@dataclass(frozen=True)
class CallStamp:
    """One ``calls`` row, reduced to what coverage reads — ``calls_repo.thesis_night_stamps``."""

    thesis_id: UUID
    asof: date
    reconstructed: bool
    recorded_at: datetime


@dataclass(frozen=True)
class NightCoverage:
    """One scheduled night, judged per thesis. ``covered`` is a subset of ``expected`` (late rows
    count); ``on_time`` a subset of ``covered``. ``reconstructed_only`` and ``daytime_only`` explain
    some missing theses. ``any_post_cutoff``: some thesis, expected or not, has a non-reconstructed
    row after the cutoff."""

    asof: date
    expected: frozenset[UUID]
    covered: frozenset[UUID]
    on_time: frozenset[UUID] = frozenset()
    reconstructed_only: frozenset[UUID] = frozenset()
    daytime_only: frozenset[UUID] = frozenset()
    any_post_cutoff: bool = False

    @property
    def missing(self) -> frozenset[UUID]:
        return self.expected - self.covered

    @property
    def complete(self) -> bool:
        """Every expected thesis is covered. A night with NO expected thesis is vacuously complete — there
        was nothing to record (a night before every current thesis existed)."""
        return not self.missing

    @property
    def unresolved(self) -> frozenset[UUID]:
        """The missing theses a backfill has NOT resolved — no post-cutoff row and no reconstructed row. The
        Admin partial check's set (a reconstructed-only thesis is the operator's resolved hole)."""
        return self.missing - self.reconstructed_only

    @property
    def resolved(self) -> bool:
        """No unresolved thesis: every expected thesis is covered or was backfilled. The Admin verdict's
        "this night is fine" — quiet even when some of it is reconstructed."""
        return not self.unresolved

    def describe(self) -> str:
        """``"4 of 12 theses"`` plus what explains the gap, when anything does — counts only, never a thesis
        name (the line rides the Admin detail and may ride a page)."""
        out = f"{len(self.covered)} of {len(self.expected)} theses"
        bits = []
        if self.reconstructed_only:
            bits.append(f"{len(self.reconstructed_only)} reconstructed only")
        if self.daytime_only:
            bits.append(f"{len(self.daytime_only)} with a daytime row only")
        late = len(self.covered - self.on_time)
        if late:
            bits.append(f"{late} recorded late")
        return out + (f" ({', '.join(bits)})" if bits else "")


def judge_coverage(
    nights: Iterable[date],
    spans: Iterable[ThesisSpan],
    stamps: Iterable[CallStamp],
    *,
    run_at: time,
    tz: tzinfo,
) -> dict[date, NightCoverage]:
    """PURE: each night in ``nights`` judged per thesis (the module docstring's rules)."""
    spans = list(spans)
    post: dict[date, set[UUID]] = {}
    on_time: dict[date, set[UUID]] = {}
    pre: dict[date, set[UUID]] = {}
    recon: dict[date, set[UUID]] = {}
    for s in stamps:
        if s.reconstructed:
            recon.setdefault(s.asof, set()).add(s.thesis_id)
            continue  # quiet: a rebuilt row is no on-time record; it is kept as reconstructed
        start, end = on_time_window(s.asof, run_at, tz)
        if s.recorded_at >= start:
            post.setdefault(s.asof, set()).add(s.thesis_id)
            if s.recorded_at < end:
                on_time.setdefault(s.asof, set()).add(s.thesis_id)
        else:
            pre.setdefault(s.asof, set()).add(s.thesis_id)
    out: dict[date, NightCoverage] = {}
    for d in nights:
        cutoff = night_cutoff(d, run_at, tz)
        expected = frozenset(sp.thesis_id for sp in spans if sp.expected_at(cutoff))
        covered = expected & post.get(d, set())
        missing = expected - covered
        out[d] = NightCoverage(
            asof=d,
            expected=expected,
            covered=frozenset(covered),
            on_time=frozenset(expected & on_time.get(d, set())),
            reconstructed_only=frozenset(missing & recon.get(d, set())),
            daytime_only=frozenset((missing & pre.get(d, set())) - recon.get(d, set())),
            any_post_cutoff=bool(post.get(d)),
        )
    return out


def on_time_theses(
    stamps: Iterable[CallStamp], asof: date, *, run_at: time, tz: tzinfo
) -> dict[UUID, datetime]:
    """Pure: ``thesis_id -> earliest on-time recorded_at`` for ``asof``, over non-reconstructed
    rows. A thesis with only late, daytime or reconstructed rows is absent: a catch-up still owes it
    the night."""
    out: dict[UUID, datetime] = {}
    for s in stamps:
        if s.asof != asof or s.reconstructed:
            continue  # quiet: another night's row, or a rebuilt one that proves nothing on time
        if is_on_time(s.recorded_at, asof, run_at=run_at, tz=tz):
            prev = out.get(s.thesis_id)
            if prev is None or s.recorded_at < prev:
                out[s.thesis_id] = s.recorded_at
    return out


def _spans(rows: Iterable[Mapping]) -> list[ThesisSpan]:
    return [
        ThesisSpan(thesis_id=r["id"], created_at=r["created_at"], archived_at=r["archived_at"])
        for r in rows
    ]


def _stamps(rows: Iterable[Mapping]) -> list[CallStamp]:
    return [
        CallStamp(
            thesis_id=r["thesis_id"],
            asof=r["asof"],
            reconstructed=bool(r["reconstructed"]),
            recorded_at=r["recorded_at"],
        )
        for r in rows
    ]


def read_night_coverage(
    conn: psycopg.Connection, nights: Sequence[date], *, run_at: time, tz: tzinfo
) -> dict[date, NightCoverage]:
    """Two read-only queries (the thesis roster + the ``calls`` rows for those nights), then
    ``judge_coverage``. ``{}`` for no nights. The caller owns the connection and its transaction."""
    nights = list(nights)
    if not nights:
        return {}
    spans = _spans(thesis_repo.lifespans(conn, workspace=WORKSPACE_ANY))
    stamps = _stamps(calls_repo.thesis_night_stamps(conn, asofs=nights))
    return judge_coverage(nights, spans, stamps, run_at=run_at, tz=tz)


def read_on_time_theses(
    conn: psycopg.Connection, asof: date, *, run_at: time, tz: tzinfo
) -> dict[UUID, datetime]:
    """One read-only query, then ``on_time_theses``: the catch-up's skip set for ``asof``."""
    stamps = _stamps(calls_repo.thesis_night_stamps(conn, asofs=[asof]))
    return on_time_theses(stamps, asof, run_at=run_at, tz=tz)
