"""Missing closes: did every live basket company get the session's closing price by the night's run?

A monitor: never on the CallCard, never paged. Quiet on a normal night. Loud for a
close still missing after a later session's pass, and the same night when more than
``SHORT_NIGHT_SHARE`` of the judged companies have none. The market calendar decides whether a night
is judged. Stale, onboarding and tape-less names are excluded.
``judge`` is pure; ``run_missing_closes`` is the fail-open nightly unit.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any
from uuid import UUID

import psycopg

from domain.feed_kinds import PRICE, feed_kind
from domain.trading_days import why_not_a_session
from ingest.prices import gap_fill as gf
from ingest.prices.session_pick import HELD_OTHER_SCALE, HELD_SPLIT_SIZED

# A night is short, and loud the same night, when MORE than this share of the judged companies have no close.
SHORT_NIGHT_SHARE = 0.10

# The carried history the usual-late marker reads: the newest N judged sessions, tonight's included.
USUAL_LATE_WINDOW = 20
# ...and the floor before anyone is marked: on a fresh history every name missing tonight would otherwise
# read "late on 1 of 1 nights" — usually late off one night.
USUAL_LATE_MIN_NIGHTS = 5

REASON_NO_BAR = "no_bar"
REASON_FETCH_ERROR = "fetch_error"
REASON_NOT_INGESTED = "not_ingested"

NOT_SETTLED = "the session had not settled at the run"

RESOLVED_STALE = "stale"
RESOLVED_LEFT = "left_basket"

# The master's per-instrument venue for the over-the-counter market (``securities/sec_tickers.py``: the SEC's
# exchange field reads "OTC"); the vendor's own codes (PNK = OTC Pink, OQB = OTCQB, OQX = OTCQX) are accepted
# too should one ever reach the master. Display only — the known-issue marker, never a rule input.
_OTC_VENUES = frozenset({"OTC", "PNK", "OQB", "OQX"})

# why a benchmark has no close: the code on the record -> the words on the line. ``file_*`` = the status of
# Massive.com's file that night. An unknown code shows no reason.
WHY_REFRESH_FAILED = "refresh_failed"
_SPLITS_ONLY = "the Massive.com fill is on for splits only"
_NO_FILE = "no Massive.com file was read"
_SPLIT_APART = "not stored: Yahoo's last price and Massive.com's close are a split apart"
BENCHMARK_WHY: dict[str, str] = {
    WHY_REFRESH_FAILED: "the benchmark refresh failed",
    "pull_failed": "the pull from Yahoo failed",
    "store_failed": "storing the prices failed",
    "busy": "another job was writing the prices",
    "file_not_served": "Massive.com had not served the night's file",
    "file_failed": "Massive.com's file could not be read",
    "file_uncached": _NO_FILE,
    "file_off": _NO_FILE,
    gf.WHY_NOT_READ: _NO_FILE,
    gf.WHY_NO_TRADE: "Massive.com's file shows no trade",
    gf.WHY_UNREADABLE: "the row in Massive.com's file could not be read",
    gf.WHY_PENDING_SPLIT: "not filled: a split is still under review",
    gf.WHY_BEFORE_SPLIT: "not filled: the night is before a split's first session",
    gf.WHY_STOPPED_TAPE: "not filled: the stored prices had already stopped",
    gf.WHY_NO_TAPE: "not filled: no earlier price is stored",
    gf.WHY_NO_SPLIT: _SPLITS_ONLY,
    gf.WHY_OUTSIDE_WINDOW: _SPLITS_ONLY,
    gf.WHY_FAULT: "the Massive.com fill failed",
    gf.WHY_OFF: "the Massive.com fill is switched off",
    gf.WHY_NO_KEY: "the Massive.com fill has no key",
    gf.WHY_NOT_STARTED: "the Massive.com fill could not start",
    HELD_SPLIT_SIZED: _SPLIT_APART,
    HELD_OTHER_SCALE: _SPLIT_APART,
}

_ERROR_CLIP = 200
_FILLED_SHOWN = 8  # filled companies named on the line before "+N more"


def is_otc(exchange: str | None) -> bool:
    """Does the master list this company on the OTC venue? (``None`` / blank = unknown = not OTC.)"""
    if not exchange or not exchange.strip():
        return False
    v = exchange.strip().upper()
    return v in _OTC_VENUES or v.startswith("OTC")


def fmt_day(d: date) -> str:
    """``Oct 23`` — the operator's wording for a session (the editions line's form; no zero pad)."""
    return f"{d:%b} {d.day}"


def label_of(ticker: str | None, security_id: UUID | str) -> str:
    """The ticker, else the security id — a ticker-less company is shown by id, never dropped (#9)."""
    return ticker or str(security_id)


@dataclass(frozen=True)
class MissingClose:
    """One company with no stored close for ``session``.

    ``first_seen_at`` is the start of the pass that first found it missing; ``checks`` how many
    later passes still found no bar (0 = found tonight); ``loud`` whether a pass for a later session
    re-checked it (once loud, loud until resolved); ``edge`` the newest stored bar at this pass."""

    security_id: UUID
    ticker: str | None
    session: date
    edge: date | None
    reason: str
    first_seen_at: datetime
    error: str | None = None
    checks: int = 0
    loud: bool = False
    late_nights: int = 0
    judged_nights: int = 0
    usual_late: bool = False
    otc: bool = False

    @property
    def label(self) -> str:
        return label_of(self.ticker, self.security_id)

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "session": self.session.isoformat(),
            "edge": self.edge.isoformat() if self.edge else None,
            "reason": self.reason,
            "error": self.error,
            "first_seen_at": self.first_seen_at.isoformat(),
            "checks": self.checks,
            "loud": self.loud,
            "late_nights": self.late_nights,
            "judged_nights": self.judged_nights,
            "usual_late": self.usual_late,
            "otc": self.otc,
        }


@dataclass(frozen=True)
class ArrivedClose:
    """A previously missing close whose bar is now stored — "late, arrived". ``arrived_at`` is the bar's FIRST
    ``recorded_at`` (when our store first held it); ``lag_h`` the hours from ``first_seen_at`` to it.
    """

    security_id: UUID
    ticker: str | None
    session: date
    first_seen_at: datetime
    arrived_at: datetime
    lag_h: float
    checks: int = 0
    otc: bool = False

    @property
    def label(self) -> str:
        return label_of(self.ticker, self.security_id)

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "session": self.session.isoformat(),
            "first_seen_at": self.first_seen_at.isoformat(),
            "arrived_at": self.arrived_at.isoformat(),
            "lag_h": self.lag_h,
            "checks": self.checks,
            "otc": self.otc,
        }


@dataclass(frozen=True)
class ResolvedClose:
    """A missing close that left this flag without arriving: ``why`` = ``stale`` (the tape went stale — the
    stale-tape flag has the company now) or ``left_basket`` (no active basket holds it any more)."""

    security_id: UUID
    ticker: str | None
    session: date
    first_seen_at: datetime
    why: str

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "session": self.session.isoformat(),
            "first_seen_at": self.first_seen_at.isoformat(),
            "why": self.why,
        }


@dataclass(frozen=True)
class Candidate:
    """One company the pass walked tonight, as this check sees it (``candidates_of``)."""

    security_id: UUID
    ticker: str | None
    edge: date | None
    reason: str
    error: str | None = None


@dataclass(frozen=True)
class Facts:
    """The DB facts the judgment reads (``read_facts``). ``stored``: ``(security_id, session) ->
    first recorded_at`` for each carried pair now stored; ``members``: the active basket union
    (``None`` = unread, so nothing is dropped as left); ``exchanges``: the master venue per listed
    company; ``filled`` / ``benchmarks_filled``: those whose bar for the session Massive.com supplied.
    """

    benchmarks: tuple[str, ...] = ()
    benchmarks_filled: tuple[str, ...] = ()
    stored: Mapping[tuple[UUID, date], datetime] = field(default_factory=dict)
    edges: Mapping[UUID, date | None] = field(default_factory=dict)
    members: Collection[UUID] | None = None
    exchanges: Mapping[UUID, str | None] = field(default_factory=dict)
    filled: Collection[UUID] = ()


@dataclass
class MissingCloses:
    """One pass's check (artifact key ``missing_closes``).

    ``is_session`` = judged (a scheduled, settled session), else ``not_judged`` says why;
    ``judged`` = companies judged for it, earlier passes included; ``missing`` = its missing
    closes; ``still_missing`` = older sessions'; ``arrived`` = closes stored since the previous
    check; ``resolved`` = handed to the stale flag or dropped with the basket; ``excluded`` = counts
    by reason."""

    evaluated: bool = False
    error: str | None = None
    session: date | None = None
    is_session: bool = False
    not_judged: str | None = None
    benchmarks: tuple[str, ...] = ()
    benchmarks_filled: tuple[str, ...] = ()
    # benchmark ticker -> its ``BENCHMARK_WHY`` code, for each one with no close
    benchmark_reasons: dict[str, str] = field(default_factory=dict)
    judged: int = 0
    excluded: dict[str, int] = field(default_factory=dict)
    missing: tuple[MissingClose, ...] = ()
    still_missing: tuple[MissingClose, ...] = ()
    arrived: tuple[ArrivedClose, ...] = ()
    resolved: tuple[ResolvedClose, ...] = ()
    # (company, ticker) per judged company whose close for the session came from Massive.com because the
    # vendor had none (``price_bar_fill``), earlier passes for the session included
    filled: tuple[tuple[UUID, str | None], ...] = ()
    # the previous check's open rows this one could not read, so they are no longer followed
    carried_unreadable: int = 0
    duration_s: float | None = None

    @property
    def loud(self) -> tuple[MissingClose, ...]:
        return tuple(m for m in self.still_missing if m.loud)

    def payload(self) -> dict:
        """The artifact block (``cron_run_log.build_run_payload``). Readers use ``.get`` throughout: an
        artifact written before this key existed carries none and reads as "not checked"."""
        return {
            "missing_closes": {
                "evaluated": self.evaluated,
                "error": self.error,
                "session": self.session.isoformat() if self.session else None,
                "is_session": self.is_session,
                "not_judged": self.not_judged,
                "benchmarks": list(self.benchmarks),
                "benchmarks_filled": list(self.benchmarks_filled),
                "benchmark_reasons": dict(self.benchmark_reasons),
                "judged": self.judged,
                "excluded": dict(self.excluded),
                "missing": [m.to_json() for m in self.missing],
                "still_missing": [m.to_json() for m in self.still_missing],
                "arrived": [a.to_json() for a in self.arrived],
                "resolved": [r.to_json() for r in self.resolved],
                "filled": [{"security_id": str(s), "ticker": t} for s, t in self.filled],
                "carried_unreadable": self.carried_unreadable,
                "usual_late_window": USUAL_LATE_WINDOW,
                "duration_s": self.duration_s,
            }
        }


# --- the facts off the pass's own results (pure) -----------------------------------------------------------


def _price_error(x: Any) -> str | None:
    for leg, msg in getattr(x, "leg_errors", ()) or ():
        if leg == "price":
            return " ".join(str(msg).split())[:_ERROR_CLIP]
    return None


def candidates_of(
    results: Iterable[Any],
) -> tuple[dict[UUID, Candidate], dict[str, int], set[UUID]]:
    """Tonight's judged companies off the per-thesis results: ``(candidates, excluded counts, stale ids)``.

    Deduped by security; the walk with the newest edge wins. Excluded, in this order: a company in
    tonight's price stale inventory (that flag owns it), one still onboarding, and one with no
    stored bar.
    """
    walked: dict[UUID, Any] = {}
    onboarding: set[UUID] = set()
    stale: set[UUID] = set()
    for r in results:
        for s in getattr(r, "tape_stale", ()) or ():
            if feed_kind(getattr(s, "kind", None)).key == PRICE.key:
                stale.add(s.security_id)
        for x in getattr(r, "ingested", ()) or ():
            sid = getattr(x, "security_id", None)
            if sid is None:
                continue  # quiet: a result that names no company has no close to miss
            if getattr(x, "onboarding", None) or getattr(x, "onboarding_deferred", False):
                onboarding.add(sid)
            prev = walked.get(sid)
            # the newest walk wins; an edge never moves backwards (a later walk only appends)
            if prev is None or (getattr(x, "tape_edge", None) or date.min) >= (
                getattr(prev, "tape_edge", None) or date.min
            ):
                walked[sid] = x
    excluded = {"stale": 0, "onboarding": 0, "no_tape": 0}
    out: dict[UUID, Candidate] = {}
    for sid, x in walked.items():
        if sid in stale:
            excluded["stale"] += 1
            continue
        if sid in onboarding:
            excluded["onboarding"] += 1
            continue
        edge = getattr(x, "tape_edge", None)
        if edge is None:
            excluded["no_tape"] += 1
            continue
        err = _price_error(x)
        if getattr(x, "lock_busy", None):
            reason = REASON_NOT_INGESTED
        elif err is not None:
            reason = REASON_FETCH_ERROR
        else:
            reason = REASON_NO_BAR
        out[sid] = Candidate(sid, getattr(x, "ticker", None), edge, reason, err)
    return out, excluded, stale


# --- the carried artifacts (pure) ------------------------------------------------------------------------


def evaluated_blocks(payloads: Sequence[Mapping]) -> list[Mapping]:
    """The ``missing_closes`` blocks of every FINISHED, LIVE pass that evaluated the check, newest-first
    (``payloads`` are ``cron_run_log.list_run_logs``, newest-first). A ``--no-live`` pass, a killed pass's
    start artifact and an artifact written before the check existed are skipped. Fail-open per artifact.
    """
    from pipeline.cron_run_log import is_finished  # lazy: the artifact module imports this one

    out: list[Mapping] = []
    for doc in payloads:
        if not isinstance(doc, Mapping) or doc.get("mode") != "live" or not is_finished(doc):
            continue  # quiet: a killed or cache-only pass judged no closes
        block = doc.get("missing_closes")
        if isinstance(block, Mapping) and block.get("evaluated"):
            out.append(block)
    return out


def _sid(v: object) -> UUID | None:
    try:
        return UUID(str(v))
    except (TypeError, ValueError):  # quiet: None = no readable id; the caller decides
        return None


def _day(v: object) -> date | None:
    try:
        return date.fromisoformat(str(v))
    except (TypeError, ValueError):  # quiet: None = no readable date; the caller decides
        return None


def _instant(v: object) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(v))
    except (TypeError, ValueError):  # quiet: None = no readable time; the caller decides
        return None
    return t if t.tzinfo is not None else None


def _count(v: object) -> int:
    """A stored count; anything else on a malformed artifact reads as 0."""
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def open_entries(block: Mapping | None, unreadable: list[str] | None = None) -> list[MissingClose]:
    """The previous evaluated pass's OPEN entries — its ``missing`` plus its ``still_missing`` — as rows to
    re-check. A malformed row is left out and appended to ``unreadable``, and so is one with no usable
    first-seen instant (its lag could not be measured honestly).
    """
    if not block:
        return []
    out: list[MissingClose] = []
    unreadable = [] if unreadable is None else unreadable
    for key in ("missing", "still_missing"):
        for m in block.get(key) or ():
            if not isinstance(m, Mapping):
                unreadable.append(repr(m))
                continue
            sid, session, seen = (
                _sid(m.get("security_id")),
                _day(m.get("session")),
                _instant(m.get("first_seen_at")),
            )
            if sid is None or session is None or seen is None:
                unreadable.append(repr(m))
                continue
            out.append(
                MissingClose(
                    security_id=sid,
                    ticker=m.get("ticker") if isinstance(m.get("ticker"), str) else None,
                    session=session,
                    edge=_day(m.get("edge")),
                    reason=str(m.get("reason") or REASON_NO_BAR),
                    first_seen_at=seen,
                    error=m.get("error") if isinstance(m.get("error"), str) else None,
                    checks=int(m.get("checks") or 0) if isinstance(m.get("checks"), int) else 0,
                    loud=bool(m.get("loud")),
                )
            )
    return out


def _judged_before(blocks: Sequence[Mapping], session: date) -> int:
    """The most companies an earlier pass judged for ``session`` (0 = none did)."""
    return max(
        (
            _count(b.get("judged"))
            for b in blocks
            if b.get("is_session") and _day(b.get("session")) == session
        ),
        default=0,
    )


def _filled_before(blocks: Sequence[Mapping], session: date) -> dict[UUID, str | None]:
    """The companies an earlier pass counted as filled for ``session``: a catch-up walks only some."""
    out: dict[UUID, str | None] = {}
    for b in blocks:
        if not b.get("is_session") or _day(b.get("session")) != session:
            continue  # quiet: another session's block
        for r in _filled_rows(b):
            sid = _sid(r.get("security_id"))
            if sid is not None:
                out.setdefault(sid, r.get("ticker") if isinstance(r.get("ticker"), str) else None)
    return out


def late_history(
    blocks: Sequence[Mapping], *, session: date, tonight: Collection[UUID] | None
) -> tuple[dict[UUID, int], int]:
    """``({security_id: late nights}, judged nights)`` over the newest ``USUAL_LATE_WINDOW`` judged sessions up
    to and including ``session``. ``tonight`` is the session's own missing set (``None`` = not a
    judged night). A session judged twice counts once. The denominator is per session, not per
    company, so a recently added company reads as late on fewer of its nights, never more."""
    sessions: dict[date, set[UUID]] = {session: set(tonight)} if tonight is not None else {}
    for b in blocks:  # newest-first: the first block seen for a session wins
        if not b.get("is_session"):
            continue  # quiet: no closes were due that night
        d = _day(b.get("session"))
        if d is None or d > session or d in sessions or (tonight is not None and d == session):
            continue  # quiet: a newer pass already spoke for this session, or it is outside the window
        sessions[d] = {
            s
            for m in (b.get("missing") or ())
            if isinstance(m, Mapping) and (s := _sid(m.get("security_id"))) is not None
        }
    window = sorted(sessions, reverse=True)[:USUAL_LATE_WINDOW]
    late: dict[UUID, int] = {}
    for d in window:
        for sid in sessions[d]:
            late[sid] = late.get(sid, 0) + 1
    return late, len(window)


def is_usual_late(late_nights: int, judged_nights: int) -> bool:
    """Late on MORE THAN HALF of the judged nights, once there are enough of them to say so."""
    return judged_nights >= USUAL_LATE_MIN_NIGHTS and late_nights * 2 > judged_nights


def _lag_h(first_seen_at: datetime, arrived_at: datetime) -> float:
    return round((arrived_at - first_seen_at).total_seconds() / 3600.0, 1)


# --- the judgment (pure) ----------------------------------------------------------------------------------


def judge(
    *,
    session: date,
    candidates: Mapping[UUID, Candidate],
    excluded: Mapping[str, int],
    stale_ids: Collection[UUID],
    previous: Sequence[MissingClose],
    history: Sequence[Mapping],
    facts: Facts,
    now: datetime,
    settled: bool,
) -> MissingCloses:
    """THE RULE (module docstring), pure. ``session`` = the pass's as-of; ``candidates`` / ``excluded`` /
    ``stale_ids`` = ``candidates_of``; ``previous`` = ``open_entries``; ``history`` = ``evaluated_blocks``,
    newest first; ``now`` = this pass's start (a new entry's ``first_seen_at``); ``settled`` = the session's
    closes were final by ``now``."""
    not_judged = why_not_a_session(session) or (None if settled else NOT_SETTLED)
    is_session = not_judged is None
    exch = facts.exchanges

    # (1) re-check every carried entry against the STORED bar for its own session
    arrived: list[ArrivedClose] = []
    resolved: list[ResolvedClose] = []
    carried_same: dict[UUID, MissingClose] = {}  # entries for tonight's session, still absent
    carried_older: list[MissingClose] = []
    seen_pairs: set[tuple[UUID, date]] = set()
    for e in previous:
        pair = (e.security_id, e.session)
        if pair in seen_pairs:
            continue  # quiet: the same company and session is already re-checked
        seen_pairs.add(pair)
        got = facts.stored.get(pair)
        if got is not None:
            arrived.append(
                ArrivedClose(
                    security_id=e.security_id,
                    ticker=e.ticker,
                    session=e.session,
                    first_seen_at=e.first_seen_at,
                    arrived_at=got,
                    lag_h=_lag_h(e.first_seen_at, got),
                    checks=e.checks + 1,
                    otc=is_otc(exch.get(e.security_id)),
                )
            )
            continue  # quiet: listed as arrived
        if e.security_id in stale_ids:
            resolved.append(
                ResolvedClose(e.security_id, e.ticker, e.session, e.first_seen_at, RESOLVED_STALE)
            )
            continue  # quiet: listed as resolved; the stale-price list has it now
        if facts.members is not None and e.security_id not in facts.members:
            resolved.append(
                ResolvedClose(e.security_id, e.ticker, e.session, e.first_seen_at, RESOLVED_LEFT)
            )
            continue  # quiet: listed as resolved; it left every live basket
        if e.session == session:
            carried_same[e.security_id] = e
            continue  # quiet: listed with tonight's missing closes below
        # still absent for an OLDER session: loud once a session pass for a later session re-checked it
        carried_older.append(
            MissingClose(
                security_id=e.security_id,
                ticker=e.ticker,
                session=e.session,
                edge=facts.edges.get(e.security_id, e.edge),
                reason=e.reason,
                first_seen_at=e.first_seen_at,
                error=e.error,
                checks=e.checks + 1,
                loud=e.loud or (is_session and session > e.session),
            )
        )

    # (2) tonight's missing set — judged only on a session
    judged = 0
    tonight: dict[UUID, MissingClose] = {}
    if is_session:
        # A catch-up walks only some theses but lists every close the session still lacks, so its count is out
        # of the night's companies, not the few it walked.
        unwalked = sum(1 for sid in carried_same if sid not in candidates)
        judged = max(len(candidates) + unwalked, _judged_before(history, session))
        for sid, c in candidates.items():
            if c.edge is not None and c.edge >= session:
                continue  # quiet: its close for the session is stored
            earlier = carried_same.get(sid)
            tonight[sid] = MissingClose(
                security_id=sid,
                ticker=c.ticker,
                session=session,
                edge=c.edge,
                reason=c.reason,
                first_seen_at=earlier.first_seen_at if earlier else now,
                error=c.error,
                checks=(earlier.checks + 1) if earlier else 0,
            )
    # a same-session carried entry tonight's walk did not judge (a thesis a catch-up skipped) stays listed
    for sid, e in carried_same.items():
        if sid not in tonight and sid not in candidates:
            tonight[sid] = MissingClose(
                security_id=sid,
                ticker=e.ticker,
                session=e.session,
                edge=facts.edges.get(sid, e.edge),
                reason=e.reason,
                first_seen_at=e.first_seen_at,
                error=e.error,
                checks=e.checks + 1,
            )

    # (3) the usual-late marker + the OTC venue on every open row
    late, nights = late_history(
        history, session=session, tonight=tonight.keys() if is_session else None
    )

    def mark(m: MissingClose) -> MissingClose:
        n = late.get(m.security_id, 0)
        return replace(
            m,
            late_nights=n,
            judged_nights=nights,
            usual_late=is_usual_late(n, nights),
            otc=is_otc(exch.get(m.security_id)),
        )

    filled: dict[UUID, str | None] = {}
    if is_session:
        filled = _filled_before(history, session)
        filled.update({sid: c.ticker for sid, c in candidates.items() if sid in facts.filled})

    order = lambda m: (m.session, (m.ticker or "").upper(), str(m.security_id))  # noqa: E731
    return MissingCloses(
        evaluated=True,
        session=session,
        is_session=is_session,
        not_judged=not_judged,
        benchmarks=tuple(facts.benchmarks),
        benchmarks_filled=tuple(facts.benchmarks_filled),
        judged=judged,
        excluded=dict(excluded),
        missing=tuple(sorted((mark(m) for m in tonight.values()), key=order)),
        still_missing=tuple(sorted((mark(m) for m in carried_older), key=order)),
        arrived=tuple(sorted(arrived, key=lambda a: (a.session, (a.ticker or "").upper()))),
        resolved=tuple(resolved),
        filled=tuple(sorted(filled.items(), key=lambda f: ((f[1] or "").upper(), str(f[0])))),
    )


# --- the DB facts (one read-only connection) ---------------------------------------------------------------

# The ACTIVE basket union — every resolved member of every non-archived thesis: the same set the nightly walks
# (``thesis_repo.list_all`` skips archived theses; ``ingest_thesis`` skips unresolved members) and the split
# monitor scans (``pipeline/split_basis._UNION``).
_UNION_SQL = """
    SELECT DISTINCT bm.security_id
      FROM basket_member bm JOIN thesis t ON t.id = bm.thesis_id
     WHERE t.archived_at IS NULL AND bm.security_id IS NOT NULL
"""


def card_members(cur: psycopg.Cursor) -> set[UUID]:
    """Every company on a live card."""
    cur.execute(_UNION_SQL)
    return {r["security_id"] for r in cur.fetchall()}


_BENCH_SQL = """
    SELECT DISTINCT sm.ticker
      FROM fact_price_eod p JOIN security_master sm ON sm.id = p.security_id
     WHERE p.security_id = ANY(%(ids)s) AND p.d = %(d)s
"""

# the exact (company, session) bars, each with its FIRST recorded_at (when our store first held it)
_STORED_SQL = """
    SELECT p.security_id, p.d, min(p.recorded_at) AS first_at
      FROM fact_price_eod p
      JOIN unnest(%(ids)s::uuid[], %(ds)s::date[]) AS q(sid, d)
        ON q.sid = p.security_id AND q.d = p.d
     GROUP BY p.security_id, p.d
"""

_EDGES_SQL = """
    SELECT security_id, max(d) AS d FROM fact_price_eod
     WHERE security_id = ANY(%(ids)s) GROUP BY security_id
"""

# any fill of the session's own night counts, whether or not a later vendor close has since re-versioned the
# bar; one made from the next night's re-read is counted there (``massive_reread``), and one chosen while Yahoo
# had a close, or could not be read, was no missing close (``price_session``)
_FILLED_SQL = """
    SELECT DISTINCT security_id FROM price_bar_fill
     WHERE tenant_id = %(tenant_id)s AND security_id = ANY(%(ids)s) AND d = %(d)s
       AND reason <> ALL(%(no_gap)s)
"""

_EXCHANGE_SQL = "SELECT id, exchange FROM security_master WHERE id = ANY(%(ids)s)"


def read_facts(
    conn: psycopg.Connection,
    *,
    session: date,
    tenant_id: UUID,
    carried: Sequence[MissingClose],
    listed: Collection[UUID],
    judged: Collection[UUID] = (),
) -> Facts:
    """The check's DB facts — SELECTs only (transaction control is the caller's). ``carried`` = the previous
    pass's open entries (their exact bars, current edges and membership are read); ``listed`` = every company
    the artifact may name tonight (its venue is read for the OTC marker); ``judged`` = the companies whose fills
    for ``session`` are read."""
    from securities.benchmarks import benchmark_ids  # lazy: keep the monitor's import graph narrow

    bench = benchmark_ids(conn, tenant_id=tenant_id)
    with conn.cursor() as cur:
        benchmarks: tuple[str, ...] = ()
        if bench:
            cur.execute(_BENCH_SQL, {"ids": list(bench.values()), "d": session})
            benchmarks = tuple(sorted(str(r["ticker"]) for r in cur.fetchall()))
        stored: dict[tuple[UUID, date], datetime] = {}
        edges: dict[UUID, date | None] = {}
        members: set[UUID] | None = None
        if carried:
            cur.execute(
                _STORED_SQL,
                {
                    "ids": [e.security_id for e in carried],
                    "ds": [e.session for e in carried],
                },
            )
            stored = {(r["security_id"], r["d"]): r["first_at"] for r in cur.fetchall()}
            cur.execute(_EDGES_SQL, {"ids": sorted({e.security_id for e in carried})})
            edges = {r["security_id"]: r["d"] for r in cur.fetchall()}
            members = card_members(cur)
        ids = sorted(set(listed) | {e.security_id for e in carried})
        exchanges: dict[UUID, str | None] = {}
        if ids:
            cur.execute(_EXCHANGE_SQL, {"ids": ids})
            exchanges = {r["id"]: r["exchange"] for r in cur.fetchall()}
        filled: set[UUID] = set()
        if judged or bench:
            ids = [*judged, *bench.values()]
            cur.execute(
                _FILLED_SQL,
                {
                    "tenant_id": tenant_id,
                    "ids": ids,
                    "d": session,
                    "no_gap": [gf.REASON_REREAD, gf.REASON_SESSION],
                },
            )
            filled = {r["security_id"] for r in cur.fetchall()}
    return Facts(
        benchmarks=benchmarks,
        benchmarks_filled=tuple(sorted(t for t, sid in bench.items() if sid in filled)),
        stored=stored,
        edges=edges,
        members=members,
        exchanges=exchanges,
        filled=filled,
    )


def benchmark_reasons(
    results: Iterable[Any], *, no_fill: str | None, file_status: str
) -> dict[str, str]:
    """Per benchmark, the code for why the pass could not store its close, had Yahoo none. ``results`` = the
    benchmark leg's, empty when the leg raised; ``no_fill`` = why the pass has no fill, ``None`` when it has
    one; ``file_status`` = the grouped read's status."""
    from securities.benchmarks import BENCHMARKS  # lazy: keep the monitor's import graph narrow

    out = dict.fromkeys(BENCHMARKS, WHY_REFRESH_FAILED)
    for r in results:
        why = r.why or no_fill or (None if file_status == "on" else f"file_{file_status}")
        out.pop(r.ticker, None)
        if why is not None:
            out[r.ticker] = why
    return out


def _fault(e: BaseException) -> str:
    msg = " ".join(str(e).split())[:_ERROR_CLIP]
    return f"{type(e).__name__}: {msg}" if msg else type(e).__name__


def run_missing_closes(
    *,
    results: Sequence[Any],
    asof: date,
    allow_live: bool,
    started_at: datetime,
    tenant_id: UUID,
    connect: Callable[[], psycopg.Connection],
    payloads: Callable[[], Sequence[Mapping]],
    clock: Callable[[], float],
    benchmark_why: Mapping[str, str] | None = None,
) -> MissingCloses:
    """The nightly unit: read the carried artifacts (before this pass's own is finalized), read the
    DB facts on a read-only connection, judge. Any fault returns ``evaluated=False`` with ``error``,
    never an exception. A ``--no-live`` pass does not evaluate. ``benchmark_why`` = ``benchmark_reasons``.
    """
    if not allow_live:
        return MissingCloses()
    t0 = clock()
    try:
        from ingest.prices.settle import is_settled  # lazy: keep the monitor's import graph narrow

        candidates, excluded, stale_ids = candidates_of(results)
        blocks = evaluated_blocks(payloads())
        unreadable: list[str] = []
        previous = open_entries(blocks[0] if blocks else None, unreadable)
        listed = [sid for sid, c in candidates.items() if c.edge is None or c.edge < asof]
        conn = connect()
        try:
            conn.read_only = True  # the monitor reads; structurally it cannot write a row
            facts = read_facts(
                conn,
                session=asof,
                tenant_id=tenant_id,
                carried=previous,
                listed=listed,
                judged=list(candidates),
            )
            conn.rollback()  # end the read-only transaction; nothing to keep
        finally:
            conn.close()
        out = judge(
            session=asof,
            candidates=candidates,
            excluded=excluded,
            stale_ids=stale_ids,
            previous=previous,
            history=blocks,
            facts=facts,
            now=started_at,
            settled=is_settled(asof, now=started_at),
        )
    except Exception as e:  # noqa: BLE001  # quiet: the block's error reports it
        return MissingCloses(session=asof, error=_fault(e), duration_s=round(clock() - t0, 3))
    out.carried_unreadable = len(unreadable)
    out.benchmark_reasons = {
        t: why for t, why in (benchmark_why or {}).items() if t not in out.benchmarks
    }
    out.duration_s = round(clock() - t0, 3)
    return out


# --- the words (the cron log + the Admin line) -------------------------------------------------------------


def _companies(n: int) -> str:
    return f"{n} company" if n == 1 else f"{n} companies"


def _benchmark_part(block: Mapping) -> str:
    """What the quiet line adds when a benchmark's close is missing, with why, or came from Massive.com,
    else ''."""
    from securities.benchmarks import BENCHMARKS  # lazy: keep the monitor's import graph narrow

    have = block.get("benchmarks") or ()
    lacking = [t for t in BENCHMARKS if t not in have]
    codes = block.get("benchmark_reasons")
    codes = codes if isinstance(codes, Mapping) else {}
    words = [BENCHMARK_WHY.get(str(codes.get(t))) for t in lacking]
    whys = [f" ({w})" if w else "" for w in words]
    if not have and len(set(whys)) == 1:
        return f" · neither SPY nor IWM had one{whys[0]}"
    filled = [t for t in BENCHMARKS if t in (block.get("benchmarks_filled") or ())]
    out = "".join(f" · {t} had none{w}" for t, w in zip(lacking, whys))
    if filled:
        out += f" · the {' and '.join(filled)} close came from Massive.com, because Yahoo had none"
    return out


def quiet_line(mc: MissingCloses | Mapping) -> str:
    """The QUIET nightly line, from a ``MissingCloses`` or its artifact block: how many of how many had no
    close, a benchmark whose close is missing or Massive.com's, or why the night was not judged. ONE builder for the Admin page and the cron log. An older
    artifact has no ``not_judged`` reason: the benchmarks' bars decided it."""
    block = mc.payload()["missing_closes"] if isinstance(mc, MissingCloses) else mc
    session = _day(block.get("session"))
    day = fmt_day(session) if session else "the session"
    if not block.get("is_session"):
        why = block.get("not_judged") or "neither SPY nor IWM has a close for it"
        return f"Closing prices · not judged for {day} — {why}"
    bench = _benchmark_part(block)
    missing = [m for m in (block.get("missing") or ()) if isinstance(m, Mapping)]
    judged = int(block.get("judged") or 0)
    if not missing:
        return f"Closing prices · all {judged} companies had a close for {day} at the night's run{bench}"
    otc = sum(1 for m in missing if m.get("otc"))
    otc_part = f" ({otc} OTC, a known issue)" if otc else ""
    return (
        f"Closing prices · {len(missing)} of {judged} companies had no close for {day} at the night's "
        f"run{otc_part} · usually arrive with the next night's pull{bench}"
    )


def short_night_line(mc: MissingCloses | Mapping) -> str | None:
    """The LOUD line of a night more than ``SHORT_NIGHT_SHARE`` of whose judged companies had no close, else
    ``None``. ONE builder for the cron log, Admin's Nightly issues, its cron verdict and the run history.
    """
    block = mc.payload()["missing_closes"] if isinstance(mc, MissingCloses) else mc
    judged, session = _count(block.get("judged")), _day(block.get("session"))
    rows = block.get("missing")
    missing = sum(1 for m in rows if isinstance(m, Mapping)) if isinstance(rows, list) else 0
    if not block.get("is_session") or session is None or judged <= 0:
        return None
    if missing / judged <= SHORT_NIGHT_SHARE:
        return None
    return (
        f"Closing prices missing: {missing} of {judged} companies had no close for {fmt_day(session)} at "
        "the night's run, so that night's calls used the prior close for them"
    )


def _filled_rows(block: Mapping) -> list[Mapping]:
    rows = block.get("filled")
    return [r for r in rows if isinstance(r, Mapping)] if isinstance(rows, list) else []


def filled_line(mc: MissingCloses | Mapping) -> str | None:
    """How many companies' closes came from Massive.com because the vendor had none, naming the first few;
    ``None`` when none did. ONE builder for the cron log and Admin."""
    block = mc.payload()["missing_closes"] if isinstance(mc, MissingCloses) else mc
    rows, session = _filled_rows(block), _day(block.get("session"))
    if not rows or not block.get("is_session") or session is None:
        return None
    names = [
        label_of(
            r.get("ticker") if isinstance(r.get("ticker"), str) else None, str(r.get("security_id"))
        )
        for r in rows[:_FILLED_SHOWN]
    ]
    more = f", +{len(rows) - _FILLED_SHOWN} more" if len(rows) > _FILLED_SHOWN else ""
    return (
        f"Closing prices from Massive.com · Yahoo had no close for {fmt_day(session)} for {len(rows)} of "
        f"{_count(block.get('judged'))} companies, so Massive.com's was stored: {', '.join(names)}{more}"
    )


def filled_night_line(mc: MissingCloses | Mapping) -> str | None:
    """The LOUD line of a night more than ``SHORT_NIGHT_SHARE`` of whose judged companies' closes came from
    Massive.com, else ``None``. The calls used that night's close, so it is never a cron verdict."""
    block = mc.payload()["missing_closes"] if isinstance(mc, MissingCloses) else mc
    judged, session, n = (
        _count(block.get("judged")),
        _day(block.get("session")),
        len(_filled_rows(block)),
    )
    if not block.get("is_session") or session is None or judged <= 0:
        return None
    if n / judged <= SHORT_NIGHT_SHARE:
        return None
    return (
        f"Yahoo had no close for {fmt_day(session)} for {n} of {judged} companies at the night's run; "
        "Massive.com's was stored, and that night's calls used it"
    )


def standing_filled_night(payloads: Sequence[Mapping]) -> str | None:
    """The newest judged session's ``filled_night_line`` (``payloads`` newest first); a later judged session
    clears it. A catch-up's block carries the earlier passes' count, so the newest block answers."""
    for block in evaluated_blocks(payloads):
        if block.get("is_session"):
            return filled_night_line(block)
    return None


def standing_short_night(payloads: Sequence[Mapping]) -> str | None:
    """The newest judged session's ``short_night_line`` (``payloads`` = the run artifacts, newest first).

    It stands until a pass judges a later session, or a full pass for the same session finds the closes. A
    catch-up cannot clear it: it leaves the calls already recorded on the prior close."""
    newest: date | None = None
    for doc in payloads:
        for block in evaluated_blocks([doc]):
            session = _day(block.get("session"))
            if not block.get("is_session") or session is None:
                continue  # quiet: a night not judged says nothing about the one before it
            if newest is not None and session != newest:
                return None
            newest = session
            line = short_night_line(block)
            if line is not None or not doc.get("catch_up"):
                return line
    return None


def loud_lines(mc: MissingCloses | Mapping) -> list[str]:
    """The LOUD lines — one per older session whose close is still missing after a later session's pass:
    "2 companies still have no close for Oct 21: X, Y". ``[]`` on the normal night."""
    block = mc.payload()["missing_closes"] if isinstance(mc, MissingCloses) else mc
    by_session: dict[date, list[str]] = {}
    for m in block.get("still_missing") or ():
        if not isinstance(m, Mapping) or not m.get("loud"):
            continue  # quiet: still carried; loud once a later session's pass re-checks it
        d = _day(m.get("session"))
        if d is None:
            continue  # quiet: Admin counts a row with no readable date
        by_session.setdefault(d, []).append(
            label_of(
                m.get("ticker") if isinstance(m.get("ticker"), str) else None, m.get("security_id")
            )
        )
    out = []
    for d in sorted(by_session):
        names = by_session[d]
        verb = "has" if len(names) == 1 else "have"
        out.append(
            f"{_companies(len(names))} still {verb} no close for {fmt_day(d)}: {', '.join(names)}"
        )
    return out


def report_lines(mc: MissingCloses) -> list[str]:
    """The cron's printed block (``pipeline.daily.main``): the loud lines UPPERCASE-headed, the nightly line and
    the arrivals lowercase (quiet), a failed check loud, nothing on a ``--no-live`` pass."""
    if mc.error:
        return [f"MISSING-CLOSE CHECK FAILED — {mc.error} (tonight's closes were not checked)"]
    if not mc.evaluated:
        return []
    short = short_night_line(mc)
    out = [f"MISSING CLOSES — {line}" for line in ([short] if short else []) + loud_lines(mc)]
    if loud_fill := filled_night_line(mc):
        out.append(f"CLOSES FROM MASSIVE.COM — {loud_fill}")
    q = quiet_line(mc)
    out.append(q[0].lower() + q[1:])
    if fills := filled_line(mc):
        out.append(fills[0].lower() + fills[1:])
    if mc.arrived:
        lags = [a.lag_h for a in mc.arrived]
        out.append(
            f"late closes arrived: {len(mc.arrived)} (median {statistics.median(lags):.1f} h after the "
            "pass that found them missing)"
        )
    return out
