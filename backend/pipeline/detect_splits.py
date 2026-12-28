"""Find new splits every night and write them to the split list.

Three sources: the company's SEC filings, Massive.com's split reference, and prices as a confirming
source only (the tape, and in the nightly the price leg's own reading, ``SplitDetector.settle``). A
split is confirmed only when independent sources agree, otherwise ``needs_review``. A split the operator decided is never touched; a filing the list cannot
place is listed on the run artifact, never dropped.

    python -m pipeline.detect_splits            # dry run over the basket union
    python -m pipeline.detect_splits --apply
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import UUID

import psycopg

from db import ops_issue
from domain.market_time import market_today, market_tz
from domain.settings import get_settings
from domain.split_calloffs import (
    CalloffRule,
    called_off,
    called_off_said,
    demote_rule,
    demoting,
    refuse_called_off,
    states_ratio,
)
from domain.splits import (
    AUTO_VIA_LABELS,
    LIVE_STATUSES,
    PAST_RATIO_ONLY,
    SESSION_TOLERANCE,
    SET_ASIDE,
    SOURCE_POLYGON,
    SOURCE_SEC,
    STATUS_ANNOUNCED,
    STATUS_NEEDS_REVIEW,
    STATUS_REJECTED,
    STEP_WINDOW_SESSIONS,
    VIA_YAHOO_PRICE,
    Bracket,
    PolygonEvidence,
    RebaseEvidence,
    SecEvidence,
    SplitDecision,
    TapeEvidence,
    bracket,
    cluster_sec,
    current,
    decide,
    decide_sec_only,
    ratio_label,
    related,
    restated,
    same_ratio,
    session_distance,
    superseded_said,
    supersedes,
    window_sessions,
    with_rebase,
    with_tape,
)
from ingest import CacheMiss
from ingest.edgar.client import EdgarClient
from ingest.polygon_splits import PolygonSplitsError, PolygonSplitSource, default_split_source
from pipeline.backfill_splits import (
    ConfirmedSplit,
    Member,
    SecReader,
    _conflicting,
    _group,
    _window,
    calloff_demote_forms,
    confirmed_of,
    confirmed_splits,
    decide_polygon_group,
    distribution_cap,
    distribution_label_overrides_abstain,
    match_polygon,
    match_stored,
    union_members,
)
from repositories import split_repo, split_vendor_pull_repo
from repositories.split_repo import (
    ACTION_DEMOTE,
    ACTION_DETECT,
    AUTHOR_BACKFILL,
    AUTHOR_DETECT,
    AUTHOR_OPERATOR,
    SplitVersion,
    content_of,
    decision_values,
)
from skips.tally import Skip

_log = logging.getLogger("alphadeck.detect_splits")

# The ONE Massive.com request a night: every split with an execution date on/after asof - this
# (Massive.com lists announced future splits too). Covers a split whose second source (a late 8-K,
# the tape on the next night) arrives after its first session.
POLYGON_LOOKBACK_DAYS = 30
# SEC-only candidates: split filings FILED in the last this many days are re-read every night, so a
# candidate keeps being re-decided until its second source (Massive.com, or the tape the night after
# its first session) arrives. Each filing is fetched once ever (immutable cache).
SEC_LOOKBACK_DAYS = 60
# a stored bar this many calendar days before a first session is the farthest "prior bar" the tape reads
TAPE_PRIOR_MAX_DAYS = 14

APPEND = "append"
UNCHANGED = "unchanged"
KEPT = "kept"
# why a live split the system listed gets a needs-review version (``plan_against``, the demote
# switch on)
CALLED_OFF = "called off"
# why one gets it when Massive.com stops listing it (``plan_against``'s ``withdrawn``)
VENDOR_WITHDRAWN = "withdrawn by Massive.com"
# only the note's wording differs (another path phrased the same evidence): not a version
SAME_EVIDENCE = "same evidence"
# a demoted split stands until the steward decides: no system run versions it again
DEMOTED_STANDS = "demoted: the steward's to decide"
# How many complete Massive.com pulls in a row must leave out a listed split's row before it counts
# as withdrawn (``split_vendor_pull_repo.withdrawn_on``). Three: one pull can drop a row for a night
# (a page boundary, a vendor re-index), and a failed or partial pull is never recorded at all, so
# three complete nights is a pattern, not a glitch; yet a split withdrawn before it trades leaves
# the list within three sessions, inside the pull.
VENDOR_WITHDRAWN_PULLS = 3
# why a later decision tonight about a split an earlier one claimed is KEPT: the same values (no news, never on the
# artifact's ``kept``), or other values (another filing's: on ``kept``, and on a new split's note)
ALREADY_PLANNED = "already planned tonight"
ANOTHER_FILING = "another filing tonight states other values"

EXIT_REFUSED = 2
# an unplaced filing's passage on the run artifact (and a check's record) is cut to this many characters
UNPLACED_PASSAGE_MAX = 600


# --- the tape ----------------------------------------------------------------------------------------------


# Yahoo's own prints: the stored versions Massive.com did not fill, and the answers kept beside a protected
# Massive.com bar (``ingest/prices/vendor_read.py``)
_FIRST_SERVED_SQL = (
    "SELECT DISTINCT ON (v.d) v.d, v.close, v.volume, v.recorded_at FROM ("
    "SELECT p.d, p.close, p.volume, p.recorded_at, p.id FROM fact_price_eod p "
    "WHERE p.tenant_id = %(t)s AND p.security_id = %(s)s AND p.d BETWEEN %(lo)s AND %(hi)s "
    "AND NOT EXISTS (SELECT 1 FROM price_bar_fill f WHERE f.tenant_id = p.tenant_id "
    "AND f.security_id = p.security_id AND f.d = p.d AND f.bar_recorded_at = p.recorded_at) "
    "UNION ALL SELECT r.d, r.close, r.volume, r.recorded_at, r.id FROM price_bar_vendor_read r "
    "WHERE r.tenant_id = %(t)s AND r.security_id = %(s)s AND r.d BETWEEN %(lo)s AND %(hi)s "
    "AND r.close IS NOT NULL) v ORDER BY v.d, v.recorded_at, v.id"
)


def _first_served(
    conn: psycopg.Connection, tenant_id: UUID, security_id: UUID, lo: date, hi: date
) -> dict[date, Any]:
    """Each stored date in ``[lo, hi]``: its FIRST-SERVED version, a Massive.com fill skipped (``tape_at``)."""
    with conn.cursor() as cur:
        cur.execute(_FIRST_SERVED_SQL, {"t": tenant_id, "s": security_id, "lo": lo, "hi": hi})
        return {r["d"]: r for r in cur.fetchall()}


def _tape_from(rows: Mapping[date, Any], session: date) -> TapeEvidence | None:
    """The step at ``session`` from first-served ``rows``: its bar and the stored bar before it within
    ``TAPE_PRIOR_MAX_DAYS``; ``None`` when either is missing or carries no positive close."""
    bar = rows.get(session)
    prior_days = [d for d in rows if session - timedelta(days=TAPE_PRIOR_MAX_DAYS) <= d < session]
    if bar is None or not prior_days:
        return None
    prior = rows[max(prior_days)]
    if not bar["close"] or not prior["close"] or bar["close"] <= 0 or prior["close"] <= 0:
        return None

    def _f(v: Any) -> float | None:
        return None if v is None else float(v)

    return TapeEvidence(
        session=session,
        prior=prior["d"],
        prior_close=float(prior["close"]),
        close=float(bar["close"]),
        prior_volume=_f(prior["volume"]),
        volume=_f(bar["volume"]),
        prior_served_before=prior["recorded_at"].astimezone(market_tz()).date() < session,
    )


def tape_at(
    conn: psycopg.Connection, *, tenant_id: UUID, security_id: UUID, session: date
) -> TapeEvidence | None:
    """The stored tape at ``session``: that bar and the bar before it (within ``TAPE_PRIOR_MAX_DAYS``), each
    Yahoo's FIRST print. A version Massive.com filled is never split evidence; a protected one is read from
    Yahoo's answer kept beside it (``price_bar_vendor_read``). ``None`` when either is missing or carries no
    positive close.
    """
    rows = _first_served(
        conn, tenant_id, security_id, session - timedelta(days=TAPE_PRIOR_MAX_DAYS), session
    )
    return _tape_from(rows, session)


def tapes_near(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    security_id: UUID,
    session: date,
    through: date,
    n: int = STEP_WINDOW_SESSIONS,
) -> dict[date, TapeEvidence | None]:
    """The first-served step (``tape_at``'s reading) at every session within ``n`` sessions of ``session``
    (``domain.splits.window_sessions``, none after ``through``), in ONE read: what ``domain.splits.step_near``
    judges. A session with no readable step maps to ``None``. A READ, never a write."""
    days = window_sessions(session, n, through=through)
    rows = _first_served(
        conn,
        tenant_id,
        security_id,
        min(days) - timedelta(days=TAPE_PRIOR_MAX_DAYS),
        max(days),
    )
    return {d: _tape_from(rows, d) for d in days}


def bracket_at(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    security_id: UUID,
    session: date,
    through: date,
    n: int = STEP_WINDOW_SESSIONS,
) -> Bracket:
    """``domain.splits.bracket`` over the stored bars around ``session``, each its FIRST-SERVED version (a
    Massive.com fill skipped) and the market day it was first served. A READ, never a write."""
    days = window_sessions(session, n, through=date.max)
    rows = _first_served(
        conn,
        tenant_id,
        security_id,
        min(days) - timedelta(days=TAPE_PRIOR_MAX_DAYS),
        max(days) + timedelta(days=TAPE_PRIOR_MAX_DAYS),
    )
    return bracket(
        {
            d: (float(r["close"]), r["recorded_at"].astimezone(market_tz()).date())
            for d, r in rows.items()
            if r["close"] is not None
        },
        session,
        through=through,
        n=n,
    )


@dataclass(frozen=True)
class TapeBar:
    """One stored session of a tape window: the bar as the vendor FIRST served it (``close`` / ``volume``: the
    version ``tape_at`` reads, the as-traded print) and its NEWEST stored close (the store's scale today).
    ``filled``: the vendor never served this session — the bar shown is Massive.com's fill
    (``price_bar_fill``), which ``tape_at`` never reads as evidence.
    """

    d: date
    close: float | None
    volume: float | None
    newest_close: float | None
    filled: bool = False
    newest_filled: bool = False  # the newest version is Massive.com's own bar, on any scale
    newest_rescaled: bool = False  # ... put on another scale for a split since it was stored

    @property
    def restated(self) -> bool:
        """The newest close differs from the first-served one (re-based later: by the vendor, or by the split
        list's own rescale of the stored tape). Massive.com's bar beside Yahoo's print is another source, not
        a re-base, until it is rescaled itself."""
        same_source = not self.newest_filled or self.newest_rescaled
        return same_source and self.newest_close != self.close


def tape_window(
    conn: psycopg.Connection, *, tenant_id: UUID, security_id: UUID, around: date, sessions: int
) -> list[TapeBar]:
    """The stored tape around ``around``: up to ``sessions`` stored dates before it and up to
    ``sessions`` from it on, oldest first. Each date's FIRST-SERVED version (a Massive.com fill
    skipped) beside its newest; a date only a fill holds shows the fill, marked ``filled``. A READ.
    """
    with conn.cursor() as cur:
        cur.execute(
            "WITH days AS ("
            "(SELECT DISTINCT d FROM fact_price_eod WHERE tenant_id = %(t)s AND security_id = %(s)s "
            "AND d < %(a)s ORDER BY d DESC LIMIT %(n)s) UNION ALL "
            "(SELECT DISTINCT d FROM fact_price_eod WHERE tenant_id = %(t)s AND security_id = %(s)s "
            "AND d >= %(a)s ORDER BY d LIMIT %(n)s)), "
            "stored AS (SELECT p.d, p.close, p.volume, (b.id IS NOT NULL) AS filled, p.recorded_at, p.id, "
            "coalesce(b.factor <> 1, false) AS rescaled "
            "FROM fact_price_eod p JOIN days ON days.d = p.d "
            "LEFT JOIN price_bar_fill b ON b.tenant_id = p.tenant_id AND b.security_id = p.security_id "
            "AND b.d = p.d AND b.bar_recorded_at = p.recorded_at "
            "WHERE p.tenant_id = %(t)s AND p.security_id = %(s)s), "
            "served AS (SELECT * FROM stored UNION ALL "
            "SELECT r.d, r.close, r.volume, false, r.recorded_at, r.id, false FROM price_bar_vendor_read r "
            "JOIN days ON days.d = r.d WHERE r.tenant_id = %(t)s AND r.security_id = %(s)s "
            "AND r.close IS NOT NULL), "
            "first AS (SELECT DISTINCT ON (d) * FROM served ORDER BY d, filled, recorded_at, id), "
            "newest AS (SELECT DISTINCT ON (d) * FROM stored ORDER BY d, recorded_at DESC, id DESC) "
            "SELECT f.d, f.close, f.volume, f.filled, n.close AS newest_close, n.filled AS newest_filled, "
            "n.rescaled AS newest_rescaled "
            "FROM first f JOIN newest n ON n.d = f.d ORDER BY f.d",
            {"t": tenant_id, "s": security_id, "a": around, "n": sessions},
        )
        rows = cur.fetchall()

    def _f(v: Any) -> float | None:
        return None if v is None else float(v)

    return [
        TapeBar(
            d=r["d"],
            close=_f(r["close"]),
            volume=_f(r["volume"]),
            newest_close=_f(r["newest_close"]),
            filled=bool(r["filled"]),
            newest_filled=bool(r["newest_filled"]),
            newest_rescaled=bool(r["newest_rescaled"]),
        )
        for r in rows
    ]


# --- one company -------------------------------------------------------------------------------------------


def _decimal_text(v: Decimal | None) -> str | None:
    return None if v is None else format(Decimal(v).normalize(), "f")


@dataclass(frozen=True)
class Unplaced:
    """An SEC filing that talks about a split the list could not place (no ratio, no date, an abstain), with
    what the extractor read from it (``SecEvidence``): the filing index link, the document and passage it
    located, the ratio when one is stated, and why it abstained or what the date said."""

    security_id: UUID
    ticker: str | None
    accession: str
    form: str
    filed: date
    reason: str
    url: str | None = None
    document: str | None = None
    passage: str | None = None
    ratio_from: Decimal | None = None
    ratio_to: Decimal | None = None
    abstain_reason: str | None = None
    date_note: str | None = None

    def to_json(self) -> dict:
        """The artifact row (a reader uses ``.get``: a row written before the evidence keys reads null)."""
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "accession": self.accession,
            "form": self.form,
            "filed": self.filed.isoformat(),
            "reason": self.reason,
            "url": self.url,
            "document": self.document,
            "passage": (self.passage or "")[:UNPLACED_PASSAGE_MAX] or None,
            "ratio_from": _decimal_text(self.ratio_from),
            "ratio_to": _decimal_text(self.ratio_to),
            "abstain_reason": self.abstain_reason,
            "date_note": self.date_note,
        }


@dataclass
class SecurityDetection:
    """What tonight's evidence says about ONE company: its decisions (Massive.com-keyed first, then SEC-only),
    the filings it could not place, and the reads."""

    member: Member
    decisions: list[SplitDecision] = field(default_factory=list)
    unplaced: list[Unplaced] = field(default_factory=list)
    filings_read: int = 0
    filings_unread: int = 0
    # every filing the check read, once each (``_read_once``): what the demote matches after the
    # late decide
    read: list[SecEvidence] = field(default_factory=list)
    # is the company's filing index readable (or has it no SEC side)?
    indexed: bool = True
    # the first sessions where one source contradicts itself: Massive.com rows of different ratios on one
    # date, or SEC filings restating their own date
    unsettled: set[date] = field(default_factory=set)


# an abstain that is no news: a filing restating a PAST split or with no ratio at all
_NOT_NEWS = (PAST_RATIO_ONLY,)


def sec_restate_days() -> int:
    """The days within which a later SEC filing restating a split's ratio joins its
    SEC-only candidate (``domain.splits.cluster_sec``; the setting ``split_sec_restate_days``, 0 = off). Read once a
    pass beside ``distribution_cap`` and passed down: the pure rule reads no settings."""
    return get_settings().split_sec_restate_days


def legal_date_next_session() -> bool:
    """Does an SEC-only candidate's LEGAL date that is no session give way to the next session
    (``domain.splits.decide_sec_only``; the setting ``split_legal_date_next_session``, False = off)? Read once a
    pass beside ``sec_restate_days`` and passed down: the pure rule reads no settings."""
    return get_settings().split_legal_date_next_session


def calloff_rule() -> CalloffRule:
    """THE one builder of the call-off rule (``domain.split_calloffs.CalloffRule``) from the
    settings ``split_calloff_forms``, ``split_calloff_after_days`` and ``split_calloff_ratio``. Each
    caller reads it once and passes it down: the matcher reads no settings."""
    s = get_settings()
    return CalloffRule(
        forms=tuple(s.split_calloff_forms.split(",")),
        after_days=s.split_calloff_after_days,
        ratio=s.split_calloff_ratio,
    )


def calloff_warn() -> bool:
    """Is the call-off warning on (the setting ``split_calloff_warn``)? Read beside
    ``calloff_rule``."""
    return get_settings().split_calloff_warn


def detect_security(
    conn: psycopg.Connection,
    reader: SecReader,
    m: Member,
    polygon_rows: Iterable[PolygonEvidence],
    *,
    asof: date,
    sec_since: date,
    distribution_max_factor: Decimal | None,
    label_overrides_abstain: bool,
    confirmed: tuple[ConfirmedSplit, ...] | None = None,
    restate_days: int = 0,
    next_session: bool = False,
    demote_forms: tuple[str, ...] | None = None,
) -> SecurityDetection:
    """Every split tonight's evidence states for ONE company. Reads only. ``confirmed``: the
    company's confirmed splits (read here when not given). ``restate_days`` (``sec_restate_days``),
    ``next_session`` (``legal_date_next_session``) and ``demote_forms``
    (``backfill_splits.calloff_demote_forms``) are the settings-driven rules, each off at its zero
    value; with ``demote_forms`` every decision last goes through
    ``domain.split_calloffs.refuse_called_off``.
    """
    out = SecurityDetection(member=m)
    if confirmed is None:
        confirmed = confirmed_splits(conn, m)
    absorbed: set[str] = set()
    for group in _group(list(polygon_rows)):
        g = decide_polygon_group(
            conn,
            reader,
            m,
            group,
            asof=asof,
            distribution_max_factor=distribution_max_factor,
            label_overrides_abstain=label_overrides_abstain,
            confirmed=confirmed,
            demote_forms=demote_forms,
        )
        d = g.decision
        absorbed.update(s.accession for s in g.read if related(s, group[0]))
        # the tape settles a Massive.com-only row only when nothing else could disagree: no
        # conflicting Massive.com rows, every SEC filing in its window read, and the company's index
        # readable (the targeted reader's wide forms are a confirmation search: one that agrees has
        # already settled the row, one unread is no disagreement) — and no filing in its window
        # calling off a split of its ratio (``states_ratio``)
        settled_alone = (
            not (len(group) > 1 and _conflicting(group))
            and g.unread == 0
            and (not m.cik or reader.submissions.get(m.cik) is not None)
            and not any(
                states_ratio(s.calloff, group[0].split_from, group[0].split_to) for s in g.read
            )
        )
        if len(group) > 1 and _conflicting(group):
            out.unsettled.add(d.effective_date)
        if d.status == STATUS_NEEDS_REVIEW and settled_alone:
            d = with_tape(
                d,
                tape_at(
                    conn, tenant_id=m.tenant_id, security_id=m.security_id, session=d.effective_date
                ),
            )
        if demote_forms is not None:
            d = refuse_called_off(d, [*g.read, *g.wide_read], demote_forms)
        out.decisions.append(d)
    # the SEC side on its own: the split filings filed in the lookback that no Massive.com row explains
    refs = reader.refs(conn, m, sec_since, asof)
    read, unread = reader.read(m, refs, confirmed=confirmed)
    # each filing counted once, whichever window read it
    seen = reader.read_here
    out.filings_read = sum(1 for a in seen if reader.evidence[a] is not None)
    out.filings_unread = sum(1 for a in seen if reader.evidence[a] is None)
    out.read = _read_once(reader)
    out.indexed = not m.cik or reader.submissions.get(m.cik) is not None
    # the newest filing wins (``domain.splits.current``): a filing a later one supersedes is no candidate, and the
    # candidate that superseded it names it on its note
    live = current(read)
    gone = [s for s in read if s not in live]
    fresh = [s for s in live if s.accession not in absorbed]
    for g in cluster_sec(fresh, restate_days=restate_days):
        d = decide_sec_only(g, asof=asof, restate_days=restate_days, next_session=next_session)
        said = superseded_said([*g, *(s for s in gone if any(supersedes(t, s) for t in g))])
        if said:
            d = replace(d, note=d.note + said)
        if restated(g, restate_days=restate_days):
            out.unsettled.add(d.effective_date)
        # the tape never picks between the company's own dates (``restated``: never true at 0)
        if d.effective_date <= asof and not restated(g, restate_days=restate_days):
            d = with_tape(
                d,
                tape_at(
                    conn, tenant_id=m.tenant_id, security_id=m.security_id, session=d.effective_date
                ),
            )
        if demote_forms is not None:
            d = refuse_called_off(d, read, demote_forms)
        out.decisions.append(d)
    for s in fresh:
        if s.has_ratio and s.effective_date is not None:
            continue  # quiet: it has a ratio and a date, so it was decided in the loop above
        if not s.about_a_split or (s.abstain_reason or "") in _NOT_NEWS:
            continue  # quiet: says nothing of a split of its own, or only restates a past one
        why = s.abstain_reason or s.date_note or "no first session stated"
        if s.has_ratio:
            why = f"{ratio_label(s.ratio_from, s.ratio_to)} stated, but {why}"  # type: ignore[arg-type]
        out.unplaced.append(
            Unplaced(
                m.security_id,
                m.ticker,
                s.accession,
                s.form,
                s.filed,
                why,
                url=s.url,
                document=s.document,
                passage=s.passage,
                ratio_from=s.ratio_from,
                ratio_to=s.ratio_to,
                abstain_reason=s.abstain_reason,
                date_note=s.date_note,
            )
        )
    return out


# --- the plan against the stored list ----------------------------------------------------------------------


@dataclass
class Planned:
    """One decision, the stored split it is about (``None`` = new), and what the plan does with it."""

    member: Member
    decision: SplitDecision
    stored: SplitVersion | None
    action: str
    reason: str = ""
    # a demote appends the stored split's own content at needs_review (``split_repo.demoted_values``), as ``demote``
    demoted: dict[str, Any] | None = None

    @property
    def values(self) -> dict[str, Any]:
        return self.demoted if self.demoted is not None else decision_values(self.decision)

    @property
    def version_action(self) -> str:
        return ACTION_DEMOTE if self.demoted is not None else ACTION_DETECT


def _sources(d: SplitDecision) -> str:
    """The evidence a decision rests on, in the operator's words ("8-K + Massive.com", "6-K + tape")."""
    via = d.confirmed_via or ""
    if via.endswith("+tape"):
        first = d.sec.form if via.startswith("auto:sec") and d.sec else "Massive.com"
        return f"{first} + tape"
    parts = []
    if d.sec is not None and d.sec.has_ratio:
        parts.append(d.sec.form)
    if d.polygon is not None:
        parts.append("Massive.com")
    if via == VIA_YAHOO_PRICE:
        parts.append("Yahoo + price")
    return " + ".join(parts) or "no source"


def _stored_polygon(v: SplitVersion) -> PolygonEvidence | None:
    """The Massive.com row a stored version carries, as evidence (``None`` when it carries none)."""
    if not (
        v.polygon_id
        and v.polygon_execution_date
        and v.polygon_split_from is not None
        and v.polygon_split_to is not None
    ):
        return None
    return PolygonEvidence(
        id=v.polygon_id,
        ticker=v.polygon_ticker or "",
        execution_date=v.polygon_execution_date,
        split_from=v.polygon_split_from,
        split_to=v.polygon_split_to,
        adjustment_type=v.polygon_adjustment_type,  # the label it was stored with (may be NULL)
    )


# What makes a new version of an open split worth appending: its status / values / pairing, or its
# EVIDENCE (which filing, which Massive.com row and what each states) — and a tape reading it did
# not carry before. A note phrased differently over the same evidence is not news (two paths can
# word the same evidence apart).
_MATERIAL = (
    "effective_date",
    "ratio_from",
    "ratio_to",
    "status",
    "confirmed_via",
    "value_source",
    "sec_accession",
    "sec_effective_date",
    "sec_date_kind",
    "sec_ratio_from",
    "sec_ratio_to",
    "polygon_id",
    "polygon_execution_date",
    "polygon_split_from",
    "polygon_split_to",
)
_TAPE_MARK = "Tape as first served"


def _material(d: SplitDecision, v: SplitVersion) -> bool:
    new = decision_values(d)
    if any(
        content_of({c: new.get(c)})[split_repo.CONTENT_COLUMNS.index(c)]
        != content_of({c: getattr(v, c)})[split_repo.CONTENT_COLUMNS.index(c)]
        for c in _MATERIAL
    ):
        return True
    return _TAPE_MARK in d.note and _TAPE_MARK not in (v.note or "")


def _same_values(d: SplitDecision, v: SplitVersion | SplitDecision) -> bool:
    """Does tonight's decision state what the stored split (or an earlier decision tonight) holds: the ratio
    exactly, the first session?"""
    return d.effective_date == v.effective_date and same_ratio(
        d.ratio_from, d.ratio_to, v.ratio_from, v.ratio_to
    )


def _demoted_live(
    d: SplitDecision, v: SplitVersion, read: Sequence[SecEvidence], forms: tuple[str, ...]
) -> bool:
    """THE ONE EXCEPTION to "a confirmed split is never touched": a live split the SYSTEM listed
    whose decision tonight a filing it read calls off by the demote's rule
    (``domain.split_calloffs.demoting``). PURE.
    """
    return (
        v.author in (AUTHOR_BACKFILL, AUTHOR_DETECT)
        and v.status in LIVE_STATUSES
        and d.status == STATUS_NEEDS_REVIEW
        and bool(demoting(d, read, forms))
    )


def plan_against(
    detection: SecurityDetection,
    stored: Iterable[SplitVersion],
    *,
    asof: date,
    distribution_max_factor: Decimal | None,
    label_overrides_abstain: bool,
    demote_forms: tuple[str, ...] | None = None,
    withdrawn: Mapping[date, date] | None = None,
) -> list[Planned]:
    """Each decision against the stored list. Pure. A new split is appended. A stored one gets a
    version only when the system wrote it, it is still open, no source it carries is missing
    tonight, and its content changed; otherwise it is kept. Last, ``_demote_the_rest`` demotes live
    system splits a filing calls off or Massive.com withdrew.
    """
    vs = list(stored)
    # each split a decision tonight claimed -> where that decision's plan is in ``out``
    claimed: dict[date, int] = {}
    out: list[Planned] = []
    for d in detection.decisions:
        v = match_stored(d, vs)
        if v is None:
            out.append(Planned(detection.member, d, None, APPEND, "new"))
            # a later decision about the same (new) split matches this one, never lists it twice
            vs.append(_as_version(detection.member, d))
            claimed[d.key_date] = len(out) - 1
            continue  # quiet: new to the list, and planned as an addition just above
        if d.polygon is None and d.sec is not None and d.sec.has_ratio:
            poly = _stored_polygon(v)
            if poly is not None:
                d = decide(
                    poly,
                    [d.sec],
                    asof=asof,
                    distribution_max_factor=distribution_max_factor,
                    label_overrides_abstain=label_overrides_abstain,
                )
        if demote_forms is not None:
            d = refuse_called_off(d, detection.read, demote_forms)
        d = replace(d, key_date=v.key_date)
        if v.key_date in claimed:
            # an earlier decision tonight claimed this split: the same values are no news; other values are
            # another filing's, never dropped silently. It decides nothing: the split keeps the first decision's
            # values, and a listed one is never re-versioned for it (a note alone is not ``_material``).
            i = claimed[v.key_date]
            first = out[i]
            if _same_values(d, first.decision):
                out.append(Planned(detection.member, d, v, KEPT, ALREADY_PLANNED))
                continue  # quiet: repeats a split already planned tonight, and kept in the plan as that
            if first.action == APPEND and first.stored is None:
                note = f"{first.decision.note} {_another_says(d, first.decision)}"
                out[i] = replace(first, decision=replace(first.decision, note=note))
            out.append(Planned(detection.member, d, v, KEPT, ANOTHER_FILING))
            continue  # quiet: kept in the plan as another filing's values
        claimed[v.key_date] = len(out)
        if content_of(decision_values(d)) == v.content():
            out.append(Planned(detection.member, d, v, UNCHANGED))
            continue  # quiet: the list already holds exactly this
        why = None
        # open: waiting for review or its first session — or set aside by the system, which a later
        # filing can still confirm or send back to review
        still_open = v.status in (
            STATUS_NEEDS_REVIEW,
            STATUS_ANNOUNCED,
        ) or split_repo.is_auto_set_aside(v)
        demoted = demote_forms is not None and _demoted_live(d, v, detection.read, demote_forms)
        if v.author == AUTHOR_OPERATOR:
            why = "the operator's decision stands"
        elif v.action == ACTION_DEMOTE:
            why = DEMOTED_STANDS
        elif demoted:
            # a demote lowers the status only: a source missing tonight cannot downgrade it wrongly
            hits = demoting(d, detection.read, demote_forms)  # type: ignore[arg-type]
            out.append(_demote(detection.member, v, called_off_said(hits[0])))
            continue  # quiet: planned as a demote just above
        elif not still_open:
            why = f"{v.status}: settled, the operator's to change"
        elif (v.polygon_id and d.polygon is None) or (v.sec_accession and d.sec is None):
            why = "a source the listed split carries is missing tonight"
        if why is None:
            if _material(d, v):
                out.append(Planned(detection.member, d, v, APPEND, "updated"))
            else:
                out.append(Planned(detection.member, d, v, UNCHANGED, SAME_EVIDENCE))
        elif _same_values(d, v):
            # tonight's (narrower) evidence states what the list already holds: nothing to tell
            out.append(Planned(detection.member, d, v, UNCHANGED, why))
        else:
            out.append(Planned(detection.member, d, v, KEPT, why))
    _demote_the_rest(out, detection, vs, demote_forms=demote_forms, withdrawn=withdrawn or {})
    return out


def _demotable(v: SplitVersion) -> bool:
    """A live split the system listed and never demoted: the only kind a demote touches."""
    return (
        v.author in (AUTHOR_BACKFILL, AUTHOR_DETECT)
        and v.status in LIVE_STATUSES
        and v.action != ACTION_DEMOTE
    )


def _calloff_why(
    v: SplitVersion, read: Sequence[SecEvidence], forms: tuple[str, ...] | None
) -> str | None:
    """The demote's note for listed split ``v`` when a filing in ``read`` calls it off by the demote's rule
    (``listed_calloffs`` under ``domain.split_calloffs.demote_rule``), else ``None``."""
    if forms is None:
        return None
    hits = listed_calloffs(v, read, rule=demote_rule(forms))
    return called_off_said(hits[0]) if hits else None


def withdrawn_said(v: SplitVersion, on: date) -> str:
    """A vendor withdrawal's note (``VENDOR_WITHDRAWN``)."""
    row = f" ({v.polygon_id})" if v.polygon_id else ""
    return (
        f"Withdrawn by Massive.com: its row{row} was left out of {VENDOR_WITHDRAWN_PULLS} complete pulls in a row "
        f"that covered {v.effective_date.isoformat()} (by {on.isoformat()}); back to review, not applied until the "
        "steward decides."
    )


def _demote(m: Member, v: SplitVersion, why: str | None, *, reason: str = CALLED_OFF) -> Planned:
    """The demote of stored split ``v``: its own content at ``needs_review``, the note ending with ``why``."""
    values = split_repo.demoted_values(v, why or reason)
    d = SplitDecision(
        key_date=v.key_date,
        effective_date=v.effective_date,
        ratio_from=v.ratio_from,
        ratio_to=v.ratio_to,
        status=STATUS_NEEDS_REVIEW,
        confirmed_via=None,
        value_source=v.value_source,
        valid_from=v.valid_from,
        polygon=_stored_polygon(v),
        sec=None,
        note=values["note"],
    )
    return Planned(m, d, v, APPEND, reason, demoted=values)


def _demote_the_rest(
    out: list[Planned],
    detection: SecurityDetection,
    stored: Sequence[SplitVersion],
    *,
    demote_forms: tuple[str, ...] | None,
    withdrawn: Mapping[date, date],
) -> None:
    """THE DEMOTE over the stored list, for each demotable split the loop did not already demote: a
    call-off read tonight (even when no decision tonight is about the split), else a vendor
    withdrawal. A plan already appending over the split tonight gives way (KEPT): one version a
    night, and the demote wins."""
    done = {p.stored.key_date for p in out if p.stored is not None and p.demoted is not None}
    for v in stored:
        if v.id == UUID(int=0) or v.key_date in done or not _demotable(v):
            continue  # quiet: already demoted, new tonight, or not a split the system may demote
        why = _calloff_why(v, detection.read, demote_forms)
        reason = CALLED_OFF
        if why is None and v.polygon_id and v.key_date in withdrawn:
            why, reason = withdrawn_said(v, withdrawn[v.key_date]), VENDOR_WITHDRAWN
        if why is None:
            continue  # quiet: nothing calls this split off and Massive.com still lists it
        for i, p in enumerate(out):
            if p.stored is not None and p.stored.key_date == v.key_date and p.action == APPEND:
                out[i] = replace(p, action=KEPT, reason=f"demoted tonight ({reason})")
        out.append(_demote(detection.member, v, why, reason=reason))
        done.add(v.key_date)


def _another_says(d: SplitDecision, planned: SplitDecision) -> str:
    """What a split new tonight gains on its note for another decision tonight stating other values: that filing
    (or Massive.com row) and what it states, in the notes' words. Evidence text: no call reads a split's note.
    """
    what = (
        ""
        if same_ratio(d.ratio_from, d.ratio_to, planned.ratio_from, planned.ratio_to)
        else f"a {ratio_label(d.ratio_from, d.ratio_to)}, "
    )
    s = d.sec
    if s is None or d.value_source == SOURCE_POLYGON:
        return f"Another Massive.com row states {what}first session {d.effective_date.isoformat()}."
    when = (
        "the effective date"
        if d.value_source == SOURCE_SEC and s.date_kind != "trading"
        else "first session"
    )
    return (
        f"Another SEC filing ({s.form} {s.accession}, filed {s.filed.isoformat()}) states {what}{when} "
        f"{d.effective_date.isoformat()}."
    )


def _as_version(m: Member, d: SplitDecision) -> SplitVersion:
    """A planned new split as a stored-version stand-in, so the rest of the plan matches against it."""
    vals = decision_values(d)
    return SplitVersion(
        id=UUID(int=0),
        tenant_id=m.tenant_id,
        security_id=m.security_id,
        key_date=d.key_date,
        price_factor=d.ratio_from / d.ratio_to,
        action=ACTION_DETECT,
        author=AUTHOR_DETECT,
        recorded_at=datetime.min,
        **vals,
    )


# --- the pass ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Detected:
    """One version the detector appended (the run artifact row and the report line)."""

    security_id: UUID
    ticker: str | None
    key_date: date
    effective_date: date
    label: str
    status: str
    confirmed_via: str | None
    sources: str
    verb: str  # "new" | "updated" | CALLED_OFF | VENDOR_WITHDRAWN
    note: str

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "key_date": self.key_date.isoformat(),
            "effective_date": self.effective_date.isoformat(),
            "label": self.label,
            "status": self.status,
            "confirmed_via": self.confirmed_via,
            "sources": self.sources,
            "verb": self.verb,
            "note": self.note,
        }

    @property
    def line(self) -> str:
        who = self.ticker or str(self.security_id)
        what = {
            STATUS_NEEDS_REVIEW: "needs review",
            STATUS_REJECTED: "set aside as a distribution",  # a system writes rejected only here
        }.get(self.status, self.status)
        again = f"; {self.verb}" if self.verb in ("updated", CALLED_OFF, VENDOR_WITHDRAWN) else ""
        return f"{who} {self.label} {what} ({self.sources}{again})"


def _detected(sec: Any, d: SplitDecision, verb: str) -> Detected:
    return Detected(
        security_id=sec.id,
        ticker=sec.ticker,
        key_date=d.key_date,
        effective_date=d.effective_date,
        label=ratio_label(d.ratio_from, d.ratio_to),
        status=d.status,
        confirmed_via=d.confirmed_via,
        sources=_sources(d),
        verb=verb,
        note=d.note[:600],
    )


@dataclass(frozen=True)
class CallOffFiling:
    """A filing read tonight whose text calls a split off (``SecEvidence.calloff``), placed or not:
    one row of the run artifact's ``calloffs``. Evidence only: the warning matches it against the
    list when the list is read. ``kind``, the ratio, ``document`` and ``passage`` are the call-off's
    own (``domain.splits.CallOff``), never the filing's reading."""

    security_id: UUID
    ticker: str | None
    accession: str
    form: str
    filed: date
    kind: str
    url: str | None = None
    ratio_from: Decimal | None = None
    ratio_to: Decimal | None = None
    document: str | None = None
    passage: str | None = None

    @classmethod
    def of(cls, m: Member, s: SecEvidence) -> CallOffFiling:
        """The row of filing ``s``, read for company ``m``; ``s`` carries a call-off."""
        c = s.calloff
        if c is None:
            raise ValueError(f"{s.accession} carries no call-off")
        return cls(
            security_id=m.security_id,
            ticker=m.ticker,
            accession=s.accession,
            form=s.form,
            filed=s.filed,
            kind=c.kind,
            url=s.url or None,
            ratio_from=c.ratio_from,
            ratio_to=c.ratio_to,
            document=c.document,
            passage=c.passage or None,
        )

    def to_json(self) -> dict:
        """The artifact row (``pipeline.split_unplaced.CALLOFF_KEYS``; the passage cut like an unplaced one's)."""
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "accession": self.accession,
            "form": self.form,
            "filed": self.filed.isoformat(),
            "url": self.url,
            "kind": self.kind,
            "ratio_from": _decimal_text(self.ratio_from),
            "ratio_to": _decimal_text(self.ratio_to),
            "document": self.document,
            "passage": (self.passage or "")[:UNPLACED_PASSAGE_MAX] or None,
        }


def calloffs_read(m: Member, reader: SecReader) -> list[CallOffFiling]:
    """The call-off rows of one company's check: each filing ``reader`` read for it (``read_here``: the Massive.com
    rows' windows, the wide forms and the SEC lookback alike) whose reading carries a call-off, placed, absorbed or
    unplaced; each accession once (a second reading, knowing a confirmed split, is the same filing), in accession
    order. A read, nothing else."""
    out: dict[str, CallOffFiling] = {}
    for key in sorted(reader.read_here):
        s = reader.evidence.get(key)
        if s is not None and s.calloff is not None and s.accession not in out:
            out[s.accession] = CallOffFiling.of(m, s)
    return list(out.values())


def _read_once(reader: SecReader) -> list[SecEvidence]:
    """Each filing ``reader`` read for one company, once (its first reading in key order: a second one, knowing a
    confirmed split, is the same filing), in accession order (``SecurityDetection.read``). A read, nothing else.
    """
    out: dict[str, SecEvidence] = {}
    for key in sorted(reader.read_here):
        s = reader.evidence.get(key)
        if s is not None:
            out.setdefault(s.accession, s)
    return [out[a] for a in sorted(out)]


@dataclass(frozen=True)
class CalledOffSplit:
    """A listed split (newest version, live or open) that a filing the nightly read calls off
    (``called_off_splits``): one row of ``split_detect.called_off``, one report line, and the page
    while it is new. ``ratio``, ``status`` and ``first_session`` are the LISTED split's;
    ``accession``, ``form`` and ``filed`` the filing's. Display only: nothing is decided on it."""

    security_id: UUID
    ticker: str | None
    key_date: date
    first_session: date
    ratio: str
    status: str
    accession: str
    form: str
    filed: date

    @property
    def key(self) -> str:
        """The page-once key (``cron_run_log.previous_called_off``): the listed split and the filing, never its
        status, so a later decision on the split (a revoke, a demote) is no new page."""
        return f"{self.security_id}:{self.key_date.isoformat()}:{self.accession}"

    @property
    def label(self) -> str:
        """THE words: the report line's, the page's and the Admin run row's (they cannot drift)."""
        who = self.ticker or str(self.security_id)
        return (
            f"{who} {self.ratio} ({self.status.replace('_', ' ')}, first session "
            f"{self.first_session.isoformat()}): called off by {self.form} {self.accession} "
            f"(filed {self.filed.isoformat()})"
        )

    def to_json(self) -> dict:
        """The artifact row (``called_off_keys_of`` / ``called_off_new_labels_of`` read it back)."""
        return {
            "key": self.key,
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "key_date": self.key_date.isoformat(),
            "first_session": self.first_session.isoformat(),
            "ratio": self.ratio,
            "status": self.status,
            "accession": self.accession,
            "form": self.form,
            "filed": self.filed.isoformat(),
            "label": self.label,
        }


def listed_calloffs(
    v: SplitVersion, filings: Sequence[SecEvidence], *, rule: CalloffRule
) -> list[SecEvidence]:
    """THE one matcher (``domain.split_calloffs.called_off``) against the listed split ``v`` (any status): its ratio
    and first session, announced on its SEC filing's date, else the day it was listed (a Massive.com-only split).
    The one mapping of a listed split onto the matcher: the nightly (``called_off_splits``) and ``GET
    /admin/splits`` (``app/routers/admin_splits.called_off_for``) both call it. PURE.
    """
    return called_off(
        filings,
        ratio_from=v.ratio_from,
        ratio_to=v.ratio_to,
        first_session=v.effective_date,
        announced_on=v.sec_filed or v.valid_from,
        rule=rule,
    )


def called_off_splits(
    calloffs: Iterable[CallOffFiling], versions: Iterable[SplitVersion], *, rule: CalloffRule
) -> list[CalledOffSplit]:
    """The listed splits among ``versions`` that the call-off rows ``calloffs`` call off under
    ``rule``; a split in ``domain.splits.SET_ASIDE`` is settled and skipped. One row per (split,
    filing), each split matched against its own company's rows, each row read back through the
    artifact row (``split_unplaced.calloff_evidence``) so the page and the panel agree. By ticker,
    then key date. PURE."""
    # lazy: split_unplaced reads the run artifacts
    from pipeline.split_unplaced import calloff_evidence

    by_security: dict[UUID, dict[str, CallOffFiling]] = defaultdict(dict)
    for c in calloffs:
        by_security[c.security_id].setdefault(c.accession, c)
    out: list[CalledOffSplit] = []
    for v in versions:
        own = by_security.get(v.security_id)
        if not own or v.status in SET_ASIDE:
            continue  # quiet: no filing calls off this company's split, or it is already set aside
        evidence = [calloff_evidence(c.to_json()) for c in own.values()]
        for s in listed_calloffs(v, evidence, rule=rule):
            c = own[s.accession]
            out.append(
                CalledOffSplit(
                    security_id=v.security_id,
                    ticker=v.ticker or c.ticker,
                    key_date=v.key_date,
                    first_session=v.effective_date,
                    ratio=ratio_label(v.ratio_from, v.ratio_to),
                    status=v.status,
                    accession=c.accession,
                    form=c.form,
                    filed=c.filed,
                )
            )
    # stable: a split's filings keep the matcher's order
    return sorted(out, key=lambda x: (x.ticker or "", str(x.security_id), x.key_date))


@dataclass(frozen=True)
class Reviewable:
    """A listed split still in review after tonight's check, with what ``SplitDetector.settle`` weighs.
    ``filings`` = those filed in its window."""

    decision: SplitDecision
    filings: tuple[SecEvidence, ...]
    called_off: bool
    unread: bool


def reviewable(det: SecurityDetection, p: Planned, *, asof: date) -> Reviewable | None:
    """What the price leg may still confirm of plan ``p`` tonight; ``None`` = never: its first session is ahead, a
    person or a demote decided it, a source is missing tonight or contradicts itself."""
    d, v = p.decision, p.stored
    if (
        d.status != STATUS_NEEDS_REVIEW
        or p.demoted is not None
        or d.effective_date > asof
        or d.effective_date in det.unsettled
        or not (p.action == APPEND or (p.action == UNCHANGED and p.reason in ("", SAME_EVIDENCE)))
        or (
            v is not None
            and (v.author not in (AUTHOR_BACKFILL, AUTHOR_DETECT) or v.action == ACTION_DEMOTE)
        )
    ):
        return None
    lo, hi = _window(d.effective_date)
    filings = tuple(s for s in det.read if lo <= s.filed <= hi)
    return Reviewable(
        d,
        filings,
        # a call-off stating another ratio is another plan's
        called_off=any(
            s.calloff is not None
            and (not s.calloff.has_ratio or states_ratio(s.calloff, d.ratio_from, d.ratio_to))
            for s in filings
        ),
        unread=det.filings_unread > 0 or not det.indexed,
    )


@dataclass
class SplitDetection:
    """One pass's detection outcome — what rides the run artifact (``payload``) and the report (one line)."""

    evaluated: bool = False
    polygon: str = "not run"
    polygon_rows: int = 0
    polygon_live_pages: int = 0
    # rows Massive.com served with no known label (kept, label NULL; 0 on the v3 fallback)
    polygon_unlabeled: int = 0
    checked: int = 0
    filings_read: int = 0
    filings_unread: int = 0
    appended: list[Detected] = field(default_factory=list)
    unplaced: list[Unplaced] = field(default_factory=list)
    # the filings read with call-off wording, placed or not (``calloffs_read``)
    calloffs: list[CallOffFiling] = field(default_factory=list)
    kept: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    duration_s: float = 0.0
    # the nightly's call-off check (``check_called_off``): did it run (a live pass, the warning on),
    # the listed splits tonight's rows call off, those absent from the last checked pass (what
    # pages, once), and why it failed
    called_off_evaluated: bool = False
    called_off: list[CalledOffSplit] = field(default_factory=list)
    called_off_new: list[CalledOffSplit] = field(default_factory=list)
    called_off_error: str | None = None

    def payload(self) -> dict:
        """The run artifact's ``split_detect`` block (readers use ``.get``: an older artifact lacks it)."""
        return {
            "split_detect": {
                "evaluated": self.evaluated,
                "polygon": self.polygon,
                "polygon_rows": self.polygon_rows,
                "polygon_live_pages": self.polygon_live_pages,
                "polygon_unlabeled": self.polygon_unlabeled,
                "checked": self.checked,
                "filings_read": self.filings_read,
                "filings_unread": self.filings_unread,
                "appended": [a.to_json() for a in self.appended],
                "unplaced": [u.to_json() for u in self.unplaced],
                **self.calloffs_payload(),
                **self.called_off_payload(),
                "kept": list(self.kept),
                "errors": list(self.errors),
                "duration_s": round(self.duration_s, 3),
            }
        }

    def calloffs_payload(self) -> dict:
        """``{"calloffs": [rows]}``, beside ``unplaced`` on the run artifact and on a check's
        record, or ``{}`` when no filing read carried a call-off (a reader uses ``.get``: absent
        reads as none)."""
        return {"calloffs": [c.to_json() for c in self.calloffs]} if self.calloffs else {}

    def called_off_payload(self) -> dict:
        """The call-off check's keys, beside ``calloffs``, or ``{}`` when it did not run (a
        ``--no-live`` pass, the warning off): the block is then what the detection wrote, and a
        reader (``.get``) reads it unchecked — never a baseline. A failed check writes its error
        with ``called_off_evaluated`` false."""
        if not self.called_off_evaluated and self.called_off_error is None:
            return {}
        return {
            "called_off_evaluated": self.called_off_evaluated,
            "called_off_error": self.called_off_error,
            "called_off": [c.to_json() for c in self.called_off],
            "called_off_new": [c.to_json() for c in self.called_off_new],
        }

    @property
    def called_off_new_labels(self) -> tuple[str, ...]:
        """What pages (``HealthEvent.split_called_off_new``): the new call-offs' labels."""
        return tuple(c.label for c in self.called_off_new)

    def called_off_lines(self) -> list[str]:
        """The call-off check's report lines: each NEW one LOUD (an uppercase header, one line
        each), the known ones ONE quiet line, a failed check LOUD; nothing when none is called off
        or it did not run.
        """
        if self.called_off_error:
            return [
                f"SPLIT CALL-OFF CHECK FAILED — {self.called_off_error} (tonight's call-off filings were not "
                "matched to the list)"
            ]
        if not self.called_off_evaluated or not self.called_off:
            return []
        lines: list[str] = []
        if self.called_off_new:
            lines.append(
                "SPLITS CALLED OFF — NEW: a filing read tonight calls off a listed split (nothing was decided "
                "on it; Admin Splits panel):"
            )
            lines.extend(f"  {c.label}" for c in self.called_off_new)
        fresh = {c.key for c in self.called_off_new}
        known = [c for c in self.called_off if c.key not in fresh]
        if known:
            lines.append(
                f"{len(known)} listed split(s) still called off by a filing, already told (Admin Splits "
                f"panel): {'; '.join(c.label for c in known)}"
            )
        return lines

    def report_lines(self) -> list[str]:
        """ONE quiet line on a normal night (nothing at all when nothing ran and nothing is off):
        the new list rows, the review count, the unplaced count; a separate line when Massive.com is
        off or failed, and one per fault (invariant #7: never a page). Then the call-off check's
        lines (``called_off_lines``).
        """
        if not self.evaluated:
            return []
        lines: list[str] = []
        if self.polygon != "on":
            lines.append(
                f"splits: Massive.com {self.polygon} — SEC + tape only, nothing confirms on Massive.com"
            )
        parts = []
        if self.appended:
            shown = "; ".join(a.line for a in self.appended[:8])
            more = f"; +{len(self.appended) - 8} more" if len(self.appended) > 8 else ""
            parts.append(f"{len(self.appended)} list row(s) — {shown}{more}")
        else:
            parts.append("no new list rows")
        if self.unplaced:
            parts.append(f"{len(self.unplaced)} split filing(s) not placed (run artifact)")
        if self.kept:
            parts.append(
                f"{len(self.kept)} listed split(s) left as decided though tonight's evidence differs"
            )
        lines.append(
            f"splits: {'; '.join(parts)} · {self.checked} companies, {self.filings_read} filing(s) read"
            + (f", {self.filings_unread} unread" if self.filings_unread else "")
        )
        lines.extend(f"  splits ERROR: {e}" for e in self.errors)
        lines.extend(self.called_off_lines())
        return lines


class SplitDetector:
    """The pass's detector: the Massive.com pull (made once, ``start``), the per-company check the ingest calls
    (``check``), and the outcome (``result``). One per pass; a company is checked once."""

    def __init__(
        self,
        *,
        asof: date,
        polygon_rows: list[PolygonEvidence] | None,
        polygon_status: str,
        sec_days: int = SEC_LOOKBACK_DAYS,
        apply: bool = True,
        pull_since: date | None = None,
        fetched_on: date | None = None,
    ) -> None:
        self.asof = asof
        # the first execution date tonight's Massive.com pull covered, kept only when the pull finished WHOLE (``start``:
        # on, no unreadable row skipped) AND was fetched on the pass's own as-of (``fetched_on``): a catch-up pass for
        # a past as-of reads today's vendor state, never that date's, so it counts toward no withdrawal. ``None`` =
        # no pull tonight counts
        self.fetched_on = fetched_on
        self.pull_since = pull_since if fetched_on is not None and fetched_on == asof else None
        self.sec_since = asof - timedelta(days=sec_days)
        self.polygon_rows = polygon_rows or []
        self.apply = apply
        self.result = SplitDetection(
            evaluated=True,
            polygon=polygon_status,
            polygon_rows=len(self.polygon_rows),
        )
        self._done: set[UUID] = set()
        self._evidence: dict[str, SecEvidence | None] = {}
        # every security's former tickers, read ONCE a pass on the first check (``former_tickers``)
        self._former: dict[UUID, tuple[str, ...]] | None = None
        # the distribution bound, read once a pass (``None`` = the auto set-aside is off)
        self.distribution_max_factor = distribution_cap()
        # the stock-dividend label rule, read beside it
        self.label_overrides_abstain = distribution_label_overrides_abstain()
        # the restate rule (days; 0 = off), read beside them
        self.sec_restate_days = sec_restate_days()
        # the next-session rule (False = off), read beside it
        self.legal_date_next_session = legal_date_next_session()
        # the demote: the forms whose call-off demotes a split (``None`` = off), beside it
        self.calloff_demote_forms = calloff_demote_forms()
        self.planned: list[Planned] = []
        self.detections: list[SecurityDetection] = []
        # per listed version still in review, what the price leg's evidence may settle (``settle``)
        self._reviewable: dict[UUID, Reviewable] = {}
        # confirmed by ``settle`` in a price leg not committed yet
        self._settled: dict[UUID, list[Detected]] = defaultdict(list)
        # the filings read without some of their parts
        self.left_out: list[Skip] = []

    @classmethod
    def start(
        cls,
        *,
        asof: date,
        allow_live: bool,
        polygon_days: int = POLYGON_LOOKBACK_DAYS,
        sec_days: int = SEC_LOOKBACK_DAYS,
        source: PolygonSplitSource | None = None,
        apply: bool = True,
        today: date | None = None,
    ) -> SplitDetector:
        """The ONE Massive.com request of the pass (fail-open: an off / failed / uncached source is a status on
        the outcome, and the SEC + tape sources still run). ``today`` (default: the market day now) is the day the
        vendor is fetched: only a pass whose as-of is that day records the pull toward a withdrawal.
        """
        t0 = perf_counter()
        fetched_on = today if today is not None else market_today()
        polygon = source if source is not None else default_split_source()
        rows: list[PolygonEvidence] | None = None
        live_pages = unlabeled = 0
        if polygon is None:
            status = "off (no MASSIVE_API_KEY)"
        else:
            try:
                pull = polygon.splits_since(
                    asof - timedelta(days=polygon_days), allow_live=allow_live
                )
                rows, live_pages, status = pull.rows, pull.live_pages, "on"
                unlabeled = pull.unlabeled
                if pull.skipped:
                    status = f"on ({pull.skipped} unreadable row(s) skipped)"
            except CacheMiss:  # quiet: a cache-only run, whose report says so
                status = "not cached for today (a --no-live pass)"
            except PolygonSplitsError as e:  # quiet: Nightly issues reads the status
                status = f"failed: {e}"[:200]
            except Exception as e:  # noqa: BLE001  # quiet: Nightly issues reads the status
                status = f"failed: {type(e).__name__}: {e}"[:200]
        whole = status == "on" and rows is not None
        det = cls(
            asof=asof,
            polygon_rows=rows,
            polygon_status=status,
            sec_days=sec_days,
            apply=apply,
            pull_since=asof - timedelta(days=polygon_days) if whole else None,
            fetched_on=fetched_on if whole else None,
        )
        det.result.polygon_live_pages = live_pages
        det.result.polygon_unlabeled = unlabeled
        det.result.duration_s += perf_counter() - t0
        return det

    def _rows_for(self, m: Member) -> list[PolygonEvidence]:
        return match_polygon(self.polygon_rows, [m]).get(m, [])

    def _withdrawn(
        self, conn: psycopg.Connection, m: Member, stored: Sequence[SplitVersion]
    ) -> dict[date, date]:
        """The company's listed splits Massive.com has withdrawn: key date -> the fetch day its row
        had been left out of ``VENDOR_WITHDRAWN_PULLS`` complete pulls in a row
        (``split_vendor_pull_repo.withdrawn_on``), counting tonight's whole pull. A split is present
        tonight when the whole pull holds its Massive.com id, or the company's rows hold its exact
        ratio within ``SESSION_TOLERANCE`` sessions of its date.
        """
        carried = [
            v
            for v in stored
            if v.polygon_id
            and v.polygon_execution_date is not None
            and v.status in (*LIVE_STATUSES, STATUS_NEEDS_REVIEW)
        ]
        if not carried:
            return {}
        tonight: list[split_vendor_pull_repo.PullMark] = []
        if self.pull_since is not None and self.fetched_on is not None:
            ids = {
                r.id for r in self.polygon_rows
            }  # the WHOLE pull: a row under another ticker still counts
            rows = self._rows_for(m)
            for v in carried:
                if v.polygon_execution_date < self.pull_since:  # type: ignore[operator]
                    continue  # quiet: older than tonight's pull covers, so its absence proves nothing
                # a re-issued id, or a date moved a session or two, is the same split still listed
                present = v.polygon_id in ids or any(
                    v.polygon_split_from is not None
                    and v.polygon_split_to is not None
                    and same_ratio(
                        r.split_from, r.split_to, v.polygon_split_from, v.polygon_split_to
                    )
                    and abs(session_distance(r.execution_date, v.polygon_execution_date))  # type: ignore[arg-type]
                    <= SESSION_TOLERANCE
                    for r in rows
                )
                tonight.append(
                    split_vendor_pull_repo.PullMark(
                        security_id=m.security_id,
                        key_date=v.key_date,
                        polygon_id=v.polygon_id,  # type: ignore[arg-type]
                        fetched_on=self.fetched_on,
                        pull_asof=self.asof,
                        pull_since=self.pull_since,
                        present=present,
                    )
                )
        marks = split_vendor_pull_repo.marks_for(
            conn, tenant_id=m.tenant_id, security_ids=[m.security_id]
        )
        out: dict[date, date] = {}
        for v in carried:
            seen = dict(marks.get((m.security_id, v.key_date), []))
            for t in tonight:
                if t.key_date == v.key_date:
                    seen.setdefault(t.fetched_on, t.present)
            on = split_vendor_pull_repo.withdrawn_on(
                sorted(seen.items(), reverse=True), VENDOR_WITHDRAWN_PULLS
            )
            if on is not None:
                out[v.key_date] = on
        if self.apply and tonight:
            split_vendor_pull_repo.record(conn, tenant_id=m.tenant_id, marks=tonight)
        return out

    def check(self, conn: psycopg.Connection, client: Any, sec: Any, *, tenant_id: UUID) -> int:
        """Detect + plan + (when ``apply``) append for ONE company (``sec`` = its master row). Returns the
        versions appended. The CALLER owns the transaction (the ingest commits it, or rolls back on a raise);
        a raise here is the caller's to record (``fault``)."""
        if sec.id in self._done:
            return 0
        self._done.add(sec.id)
        t0 = perf_counter()
        if self._former is None:
            self._former = former_tickers(conn)
        m = Member(
            tenant_id=tenant_id,
            security_id=sec.id,
            ticker=sec.ticker,
            price_symbol=getattr(sec, "price_symbol", None),
            cik=sec.cik,
            former_tickers=self._former.get(sec.id, ()),
        )
        reader = SecReader(client, memo_dir=_memo_dir(client))
        reader.evidence = self._evidence  # each filing read once a pass, whichever company reads it
        try:
            # the stored list first: its confirmed splits are the ones each filing is read knowing (a read only)
            stored = split_repo.latest_versions(conn, tenant_id=tenant_id, security_ids=[sec.id])
            det = detect_security(
                conn,
                reader,
                m,
                self._rows_for(m),
                asof=self.asof,
                sec_since=self.sec_since,
                distribution_max_factor=self.distribution_max_factor,
                label_overrides_abstain=self.label_overrides_abstain,
                confirmed=confirmed_of(stored),
                restate_days=self.sec_restate_days,
                next_session=self.legal_date_next_session,
                demote_forms=self.calloff_demote_forms,
            )
            self.detections.append(det)
            self.result.checked += 1
            self.result.filings_read += det.filings_read
            self.result.filings_unread += det.filings_unread
            self.result.unplaced.extend(det.unplaced)
            self.result.calloffs.extend(calloffs_read(m, reader))
            plan = plan_against(
                det,
                stored,
                asof=self.asof,
                distribution_max_factor=self.distribution_max_factor,
                label_overrides_abstain=self.label_overrides_abstain,
                demote_forms=self.calloff_demote_forms,
                withdrawn=self._withdrawn(conn, m, stored),
            )
            self.planned.extend(plan)
            for p in plan:
                if p.action == KEPT and p.reason != ALREADY_PLANNED:
                    self.result.kept.append(
                        {
                            "security_id": str(sec.id),
                            "ticker": sec.ticker,
                            "key_date": p.stored.key_date.isoformat() if p.stored else None,
                            "status": p.stored.status if p.stored else None,
                            "reason": p.reason,
                            "tonight": p.decision.note[:400],
                        }
                    )
            for p in plan:
                if p.action == UNCHANGED and p.stored is not None:
                    self._keep(det, p, p.stored.id)
            todo = [p for p in plan if p.action == APPEND]
            if not self.apply or not todo:
                return 0
            before = _count(conn, tenant_id, sec.id)
            for p in todo:
                v = split_repo.append_version(
                    conn,
                    tenant_id=tenant_id,
                    security_id=sec.id,
                    key_date=p.decision.key_date,
                    values=p.values,
                    action=p.version_action,
                    author=AUTHOR_DETECT,
                )
                self._keep(det, p, v.id)
            after = _count(conn, tenant_id, sec.id)
            if after - before != len(todo):
                raise RuntimeError(
                    f"the split list grew by {after - before} rows for {sec.ticker}, the plan was {len(todo)}"
                )
            for p in todo:
                self.result.appended.append(_detected(sec, p.decision, p.reason))
            return len(todo)
        finally:
            # also when the check raised: a filing's reading is kept on disk and reports nothing again
            self.left_out.extend(reader.skips)
            if self.apply:  # a dry run prints them
                ops_issue.report_filings(reader.skips)
            self.result.duration_s += perf_counter() - t0

    def _keep(self, det: SecurityDetection, p: Planned, version_id: UUID) -> None:
        r = reviewable(det, p, asof=self.asof)
        if r is not None:
            self._reviewable[version_id] = r

    def settle(
        self, conn: psycopg.Connection, sec: Any, version_id: UUID, seen: RebaseEvidence
    ) -> tuple[bool, str | None]:
        """The price leg's evidence on listed version ``version_id``: ``domain.splits.with_rebase``, and the one write
        when it confirms. ``(confirmed, the first condition that failed)``; ``(False, None)`` = not this rule's to
        decide. In the price leg's transaction: the caller then calls ``landed`` or rolls back.
        """
        r = self._reviewable.get(version_id)
        if not self.apply or r is None:
            return False, None
        d, why = with_rebase(r.decision, seen, r.filings, called_off=r.called_off, unread=r.unread)
        if why is not None:
            return False, why
        v = split_repo.locked_if_newest(conn, version_id, tenant_id=sec.tenant_id)
        if v is None:
            return False, None
        split_repo.append_version(
            conn,
            tenant_id=v.tenant_id,
            security_id=v.security_id,
            key_date=v.key_date,
            values=decision_values(d),
            action=ACTION_DETECT,
            author=AUTHOR_DETECT,
        )
        self._settled[sec.id].append(_detected(sec, d, "updated"))
        return True, None

    def landed(self, sec: Any, *, committed: bool = True) -> None:
        """The price leg ended: what ``settle`` confirmed in it is on the record, or was rolled back."""
        done = self._settled.pop(sec.id, [])
        if committed:
            self.result.appended.extend(done)

    def fault(self, sec: Any, exc: BaseException) -> None:
        """Record a check that raised (the caller rolled it back): on the artifact and the report, never a name
        error — a detection fault never makes the call's ingest stale."""
        msg = " ".join(str(exc).split())[:200]
        self.result.errors.append(
            f"{getattr(sec, 'ticker', None) or getattr(sec, 'id', '?')}: {type(exc).__name__}: {msg}"
        )
        _log.warning("split detection failed for %s: %s", getattr(sec, "ticker", None), msg)


# --- the nightly's call-off check, after the per-company checks -----------------------------------


def check_called_off(
    result: SplitDetection,
    *,
    allow_live: bool,
    tenant_id: UUID,
    connect: Callable[[], psycopg.Connection],
    previous: Callable[[], set[str] | None],
) -> SplitDetection:
    """Tonight's call-off rows against the list's newest versions of their companies
    (``called_off_splits``), and the matches absent from the last checked pass (``previous``;
    ``None`` = every match is new). Sets the ``called_off*`` fields on ``result``. Skipped on a
    ``--no-live`` pass, a detection that did not run, or with the warning off. Fail-open: any fault
    becomes ``called_off_error``, never an exception.
    """
    if not allow_live or not result.evaluated:
        return result
    try:
        if not calloff_warn():
            return result
        rule = calloff_rule()
        found: list[CalledOffSplit] = []
        if result.calloffs:
            conn = connect()
            try:
                conn.read_only = True  # the check reads; structurally it cannot write a row
                versions = split_repo.latest_versions(
                    conn,
                    tenant_id=tenant_id,
                    security_ids=sorted({c.security_id for c in result.calloffs}),
                )
                conn.rollback()  # end the read-only transaction; nothing to keep
            finally:
                conn.close()
            found = called_off_splits(result.calloffs, versions, rule=rule)
        prior = previous() if found else set()
    except Exception as e:  # noqa: BLE001 — a check fault is reported, never a failed pass
        msg = " ".join(str(e).split())[:200]
        result.called_off_error = f"{type(e).__name__}: {msg}" if msg else type(e).__name__
        return result  # quiet: the error is on the run record; Nightly issues reads it
    result.called_off_evaluated = True
    result.called_off = found
    result.called_off_new = [c for c in found if prior is None or c.key not in prior]
    return result


def called_off_keys_of(doc: Mapping) -> set[str]:
    """The keys of every listed split one artifact's check found called off (``split_detect.called_off``): what the
    next pass diffs against. WHICH artifact is the baseline is ``cron_run_log.previous_called_off``'s rule.
    Fail-open: a malformed row is skipped."""
    block = doc.get("split_detect")
    if not isinstance(block, Mapping):
        return set()
    return {
        str(r["key"])
        for r in block.get("called_off") or []
        if isinstance(r, Mapping) and r.get("key")
    }


def called_off_new_labels_of(doc: Mapping) -> tuple[str, ...]:
    """The labels one artifact's check paged (``split_detect.called_off_new``): the Admin history re-derives the
    run's page from these. ``()`` for an artifact without them; a malformed row is skipped."""
    block = doc.get("split_detect")
    if not isinstance(block, Mapping):
        return ()
    return tuple(
        str(r["label"])
        for r in block.get("called_off_new") or []
        if isinstance(r, Mapping) and r.get("label")
    )


def former_tickers(conn: psycopg.Connection) -> dict[UUID, tuple[str, ...]]:
    """Every security's FORMER tickers (``security_ticker_history``, 0066) — ONE read a pass, so a split Massive.com
    lists under the ticker a company traded as then still meets it (``Member.symbols``). Read-only.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT security_id, array_agg(DISTINCT old_ticker ORDER BY old_ticker) AS former "
            "FROM security_ticker_history GROUP BY security_id"
        )
        return {r["security_id"]: tuple(r["former"]) for r in cur.fetchall()}


def _memo_dir(client: Any) -> Path | None:
    """The extraction memo (``backfill_splits.read_filing``) sits beside the EDGAR cache, in the same volume."""
    cache = getattr(client, "cache_dir", None)
    return Path(cache).parent / "split_extract" if cache is not None else None


def _count(conn: psycopg.Connection, tenant_id: UUID, security_id: UUID) -> int:
    """``count(*)`` of the TABLE for one company (every version) — the append is verified against it."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM security_split WHERE tenant_id = %s AND security_id = %s",
            (tenant_id, security_id),
        )
        return int(cur.fetchone()["n"])


# --- the CLI: the same check over the basket union, outside the nightly ----------------------------------


def run_over_union(
    conn: psycopg.Connection,
    detector: SplitDetector,
    edgar: EdgarClient,
    *,
    tickers: Iterable[str] | None = None,
) -> list[Member]:
    """Run ``detector.check`` over every member of the active basket union (``tickers`` narrows it), each
    company in its own transaction (committed only when the detector applies)."""
    members = union_members(conn, tickers=tickers)
    for m in members:
        sec = _MasterRow(id=m.security_id, ticker=m.ticker, price_symbol=m.price_symbol, cik=m.cik)
        try:
            detector.check(conn, edgar, sec, tenant_id=m.tenant_id)
            if detector.apply:
                conn.commit()
            else:
                conn.rollback()
        except Exception as e:  # noqa: BLE001 — one company's fault never stops the run
            conn.rollback()
            detector.fault(sec, e)
    return members


@dataclass(frozen=True)
class _MasterRow:
    id: UUID
    ticker: str | None
    price_symbol: str | None
    cik: str | None


def print_plan(detector: SplitDetector, *, out: Any = None) -> None:
    w = (out or sys.stdout).write
    by: dict[str, int] = defaultdict(int)
    for p in detector.planned:
        by[p.action] += 1
        if p.action == UNCHANGED:
            continue  # quiet: counted in the action totals; nothing changes for this split
        d = p.decision
        confirmation = AUTO_VIA_LABELS.get(d.confirmed_via or "", d.confirmed_via)
        via = f" via {confirmation}" if confirmation else ""
        w(
            f"  {p.member.ticker or p.member.security_id}  {ratio_label(d.ratio_from, d.ratio_to)}  first session "
            f"{d.effective_date.isoformat()}  {d.status.upper()}{via}  -> {p.action.upper()}"
            + (f" ({p.reason})" if p.reason else "")
            + "\n"
        )
        if d.sec is not None:
            w(f"      SEC {d.sec.form} {d.sec.accession} filed {d.sec.filed.isoformat()}\n")
        if d.polygon is not None:
            label = f" ({d.polygon.adjustment_type})" if d.polygon.adjustment_type else ""
            w(
                f"      Massive.com {d.polygon.ticker} {d.polygon.split_from} -> {d.polygon.split_to} on "
                f"{d.polygon.execution_date.isoformat()}{label}\n"
            )
        w(f"      note: {' '.join(d.note.split())[:500]}\n")
    for u in detector.result.unplaced:
        w(f"  UNPLACED {u.ticker} {u.form} {u.accession} filed {u.filed.isoformat()}: {u.reason}\n")
    w(
        "PLAN: "
        + " · ".join(f"{k} {v}" for k, v in sorted(by.items()))
        + f" · unplaced {len(detector.result.unplaced)}\n"
    )
    for skip in detector.left_out:
        w(skip.line() + "\n")
    for line in detector.result.report_lines():
        w(line + "\n")


def main(argv: list[str] | None = None) -> None:
    from db.session import connect
    from pipeline.run_lock import EXIT_ALREADY_RUNNING, PassAlreadyRunning, acquire_pass_lock

    p = argparse.ArgumentParser(
        description="Split plan S4: the nightly split detection, run over the basket union by hand. "
        "Dry-run (read-only) by default."
    )
    p.add_argument(
        "--asof", type=date.fromisoformat, default=None, help="default: today (market time)"
    )
    p.add_argument("--sec-days", type=int, default=SEC_LOOKBACK_DAYS)
    p.add_argument("--polygon-days", type=int, default=POLYGON_LOOKBACK_DAYS)
    p.add_argument("--ticker", action="append", default=None, help="only this member (repeatable)")
    p.add_argument("--apply", action="store_true", help="append (default: dry run, read-only)")
    p.add_argument(
        "--no-live", action="store_true", help="caches only (no SEC / Massive.com request)"
    )
    p.add_argument(
        "--record",
        action="store_true",
        help="keep this run's unplaced filings in data/split_unplaced, read beside the nightly's (the whole "
        "basket union only, so not with --ticker)",
    )
    args = p.parse_args(argv)
    if args.record and args.ticker:
        print(
            "REFUSED: --record keeps the whole basket's unplaced list; a --ticker run would replace it with "
            "part of one (nothing was written)"
        )
        raise SystemExit(EXIT_REFUSED)
    asof = args.asof or market_today()
    if asof > market_today():
        print(f"REFUSED: --asof {asof.isoformat()} is in the future (nothing was written)")
        raise SystemExit(EXIT_REFUSED)
    mode = "APPLY" if args.apply else "DRY-RUN (read-only connection; nothing written)"
    if args.record:
        mode = mode.replace("nothing written", "no database write")
        mode += " · RECORD (its unplaced filings go to data/split_unplaced)"
    print(
        f"detect_splits · {mode} · asof {asof.isoformat()} · SEC {args.sec_days}d · Massive.com {args.polygon_days}d"
    )
    try:
        lock = acquire_pass_lock(holder="detect_splits") if args.apply else None
    except PassAlreadyRunning as exc:
        print(
            f"detect_splits: ALREADY RUNNING — {exc}. Nothing was written (exit {EXIT_ALREADY_RUNNING})"
        )
        raise SystemExit(EXIT_ALREADY_RUNNING) from None
    started_at = datetime.now(timezone.utc)
    try:
        detector = SplitDetector.start(
            asof=asof,
            allow_live=not args.no_live,
            polygon_days=args.polygon_days,
            sec_days=args.sec_days,
            apply=args.apply,
        )
        conn = connect()
        try:
            conn.read_only = not args.apply  # a dry run PHYSICALLY cannot write
            edgar = EdgarClient(allow_live=not args.no_live, max_per_sec=4.0)
            run_over_union(conn, detector, edgar, tickers=args.ticker)
        finally:
            conn.close()
    finally:
        if lock is not None:
            lock.release()
    finished_at = datetime.now(timezone.utc)
    print_plan(detector)
    if args.record:
        from pipeline.split_unplaced import record_check

        path = record_check(
            detector.result,
            started_at=started_at,
            finished_at=finished_at,
            asof=asof,
            sec_days=args.sec_days,
            polygon_days=args.polygon_days,
        )
        print(f"recorded {len(detector.result.unplaced)} unplaced filing(s): {path}")


if __name__ == "__main__":
    main()
