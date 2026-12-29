"""Tape cross-check: what Yahoo answered for tonight's session against Massive.com's raw grouped day.

A monitor, never a writer. Where Massive.com traded, Yahoo's close, else its last price that day, agrees or
disagrees, or it has neither (one source). ``no_trade`` = only Yahoo has a close; ``vendor_gap``, beside the
class = no stored bar. No file: not checked.

A disagreement, vendor gap or stopped tape that traded is carried until the stored close, or Yahoo's
beside a protected bar, agrees.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from time import perf_counter
from typing import Any
from uuid import UUID

import psycopg

from domain.feed_kinds import PRICE, feed_kind
from domain.settings import get_settings
from domain.splits import (
    LIVE_STATUSES,
    STATUS_NEEDS_REVIEW,
    TAPE_TOLERANCE,
    ListedSplit,
    listed_from_row,
    scale_after,
    tape_can_tell,
)
from domain.trading_days import is_scheduled_day
from ingest import CacheMiss
from ingest.massive_bars import (
    GroupedDay,
    MassiveBarsError,
    NotServedYet,
    default_bar_source,
    massive_symbol,
)
from ingest.prices.gap_fill import SCOPE_OFF, massive_first, recent_sessions
from ingest.prices.session_pick import SOURCE_YAHOO, disagrees
from ingest.prices.source import VendorAnswer, last_price_on
from pipeline.missing_closes import RESOLVED_LEFT, candidates_of, card_members, fmt_day, is_otc

STATUS_ON = "on"
STATUS_OFF = "off"
STATUS_NOT_SERVED = "not_served"
STATUS_UNCACHED = "uncached"
STATUS_FAILED = "failed"
STATUS_NOT_RUN = "not_run"

KIND_DISAGREE = "disagree"
KIND_VENDOR_GAP = "vendor_gap"
KIND_STOPPED = "stopped_tape"
BESIDE_BLOCK = "price_session"  # the run record block ``BesideRead`` is kept in
_CARRIED_KINDS = (KIND_DISAGREE, KIND_VENDOR_GAP, KIND_STOPPED)


# The splits that can explain a step: the live list (a set-aside split is not a split).
_SHAPED_STATUSES = (*LIVE_STATUSES, STATUS_NEEDS_REVIEW)
_SHOWN = 8  # names on one line before "+N more"
_ERROR_CLIP = 200
_SWITCHED_OFF = "ALPHADECK_TAPE_CROSSCHECK=false"


# --- the inputs -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Name:
    """One company as this check sees it: the master ticker, the vendor price symbol (``None`` = the ticker),
    for a stale row its tape edge, and for a judged one what Yahoo answered this pass (``None`` = not pulled).
    ``factor`` = the listed split's factor Yahoo's answer lacks, as tonight's price leg found it.
    """

    security_id: UUID
    ticker: str | None
    symbol: str | None = None
    edge: date | None = None
    answer: VendorAnswer | None = None
    factor: Fraction = Fraction(1)

    @property
    def massive(self) -> str | None:
        """The symbol Massive.com lists it under (the vendor symbol, a class share's dash a dot)."""
        return massive_symbol(self.symbol or self.ticker)

    @property
    def label(self) -> str:
        return self.ticker or str(self.security_id)


@dataclass(frozen=True)
class GroupedFetch:
    """The pass's ONE grouped read (``fetch_grouped``): the day, or why there is none (``status`` / ``note``)."""

    session: date
    status: str
    note: str | None = None
    day: GroupedDay | None = None
    duration_s: float = 0.0


# --- the outcome ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CrossRow:
    """One judged company the check names: ``ours`` = Yahoo's close for the session, or its last price that day
    (``by_quote``), ``massive`` = Massive.com's raw close on the store's scale, ``ratio`` = ours / massive,
    ``volume`` = Massive.com's.
    """

    security_id: UUID
    ticker: str | None
    symbol: str | None
    ours: float | None = None
    massive: float | None = None
    volume: float | None = None
    ratio: float | None = None
    split_shaped: bool = False
    split: str | None = None
    otc: bool = False
    by_quote: bool = False

    @property
    def label(self) -> str:
        return self.ticker or str(self.security_id)

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "symbol": self.symbol,
            "ours": self.ours,
            "massive": self.massive,
            "volume": self.volume,
            "ratio": self.ratio,
            "split_shaped": self.split_shaped,
            "split": self.split,
            "otc": self.otc,
            "by_quote": self.by_quote,
        }


@dataclass(frozen=True, kw_only=True)
class OpenFinding(CrossRow):
    """A finding carried from an earlier pass. ``session`` = the night it was found; ``raw`` = Massive.com's
    as-traded close that night, or its re-read's when that differs (``first_raw`` then keeps the first).
    ``ours``, ``massive`` and ``ratio`` are as of the newest re-check.
    """

    kind: str
    session: date
    raw: float
    first_raw: float | None = None

    def to_json(self) -> dict:
        return {
            **super().to_json(),
            "kind": self.kind,
            "session": self.session.isoformat(),
            "raw": self.raw,
            "first_raw": self.first_raw,
        }


@dataclass(frozen=True)
class StaleTraded:
    """An open stale PRICE row whose symbol traded on Massive.com tonight: a vendor gap, not a rename. ``split``
    = the newest listed split after the tape's edge (``split_status`` its status), the usual reason.
    ``found`` = the earlier night an open finding first named it, or ``None``.
    """

    security_id: UUID
    ticker: str | None
    symbol: str | None
    edge: date | None
    session: date
    close: float
    volume: float
    split: str | None = None
    split_status: str | None = None
    found: date | None = None

    @property
    def line(self) -> str:
        return stale_line(self.to_json())

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "symbol": self.symbol,
            "edge": self.edge.isoformat() if self.edge else None,
            "session": self.session.isoformat(),
            "close": self.close,
            "volume": self.volume,
            "split": self.split,
            "split_status": self.split_status,
            "found": self.found.isoformat() if self.found else None,
        }


@dataclass
class TapeCrossCheck:
    """One pass's cross-check: the artifact's ``tape_crosscheck``.

    ``evaluated`` = the judge ran; ``status`` / ``note`` = the grouped read; ``error`` = the check's
    own fault. ``compared`` = both sources priced it: ``by_quote`` agree by Yahoo's last price,
    ``disagree`` do not, the rest agree by its close.
    ``carried`` = the earlier findings still open; ``carried_ok`` = the list is complete.
    """

    evaluated: bool = False
    status: str = STATUS_NOT_RUN
    note: str | None = None
    error: str | None = None
    session: date | None = None
    massive_status: str | None = None
    massive_rows: int = 0
    massive_skipped: int = 0
    live: bool = False
    tolerance: float | None = None
    judged: int = 0
    compared: int = 0
    by_quote: int = 0
    one_source: int = 0  # Massive.com traded, Yahoo priced nothing for that day
    no_close: int = 0  # no Massive.com trade and no Yahoo close
    massive_unreadable: int = 0  # judged companies whose row in the file could not be read
    quote_unreadable: int = 0  # judged companies whose last price from Yahoo could not be read
    excluded: dict[str, int] = field(default_factory=dict)
    disagree: tuple[CrossRow, ...] = ()
    vendor_gap: tuple[CrossRow, ...] = ()
    no_trade: tuple[CrossRow, ...] = ()
    unmapped: tuple[CrossRow, ...] = ()
    stale_traded: tuple[StaleTraded, ...] = ()
    carried: tuple[OpenFinding, ...] = ()
    carried_ok: bool = False
    carried_error: str | None = None
    # the earlier findings this pass could not read, so they are no longer carried
    carried_unreadable: int = 0
    # the earlier findings closed because their company is on no card any more
    left: tuple[OpenFinding, ...] = ()
    # the previous session's disagreements whose Massive.com close its re-read changed, and those that closed
    reread_changed: int = 0
    reread_closed: int = 0
    duration_s: float | None = None
    # this pass's completed read of the answers kept beside protected bars; in the record's own block
    # (``price_session``), not this one
    beside: BesideRead | None = None

    def payload(self) -> dict:
        """The artifact block (``cron_run_log.build_run_payload``). Readers use ``.get`` throughout: an artifact
        written before this key existed carries none and reads as "not checked"."""
        return {
            "tape_crosscheck": {
                "evaluated": self.evaluated,
                "status": self.status,
                "note": self.note,
                "error": self.error,
                "session": self.session.isoformat() if self.session else None,
                "massive_status": self.massive_status,
                "massive_rows": self.massive_rows,
                "massive_skipped": self.massive_skipped,
                "live": self.live,
                "tolerance": self.tolerance,
                "judged": self.judged,
                "compared": self.compared,
                "by_quote": self.by_quote,
                "one_source": self.one_source,
                "no_close": self.no_close,
                "massive_unreadable": self.massive_unreadable,
                "quote_unreadable": self.quote_unreadable,
                "excluded": dict(self.excluded),
                "disagree": [r.to_json() for r in self.disagree],
                "vendor_gap": [r.to_json() for r in self.vendor_gap],
                "no_trade": [r.to_json() for r in self.no_trade],
                "unmapped": [r.to_json() for r in self.unmapped],
                "stale_traded": [s.to_json() for s in self.stale_traded],
                "carried": [f.to_json() for f in self.carried],
                "carried_ok": self.carried_ok,
                "carried_error": self.carried_error,
                "carried_unreadable": self.carried_unreadable,
                "left": [
                    {
                        "security_id": str(f.security_id),
                        "ticker": f.ticker,
                        "session": f.session.isoformat(),
                        "kind": f.kind,
                        "why": RESOLVED_LEFT,
                    }
                    for f in self.left
                ],
                "reread_changed": self.reread_changed,
                "reread_closed": self.reread_closed,
                "duration_s": self.duration_s,
            }
        }


# --- the names off the pass's results (pure) ------------------------------------------------------------------


def names_of(results: Iterable[Any]) -> tuple[list[Name], list[Name], dict[str, int]]:
    """``(judged, stale, excluded)`` off the per-thesis results. ``judged`` = the missing-close
    check's companies (``candidates_of``); ``stale`` = each open stale PRICE row, once per company,
    with its edge. The vendor symbol is the ingested ``price_symbol`` (``None`` = the ticker)."""
    results = list(results)
    candidates, excluded, _ = candidates_of(results)
    symbols: dict[UUID, str | None] = {}
    answers: dict[UUID, VendorAnswer] = {}
    factors: dict[UUID, Fraction] = {}
    for r in results:
        for x in getattr(r, "ingested", ()) or ():
            sid = getattr(x, "security_id", None)
            if sid is not None and getattr(x, "price_symbol", None):
                symbols[sid] = x.price_symbol
            if sid is not None and getattr(x, "price_answer", None) is not None:
                answers[sid] = x.price_answer
            got = getattr(x, "price_session", None)
            if sid is not None and got is not None and got.first != SOURCE_YAHOO:
                factors[sid] = got.factor
    judged = [
        Name(
            sid,
            c.ticker,
            symbols.get(sid),
            answer=answers.get(sid),
            factor=factors.get(sid, Fraction(1)),
        )
        for sid, c in candidates.items()
    ]
    stale: list[Name] = []
    seen: set[UUID] = set()
    for r in results:
        for s in getattr(r, "tape_stale", ()) or ():
            if feed_kind(getattr(s, "kind", None)).key != PRICE.key or s.closed_at is not None:
                continue  # quiet: another feed, or a closed company with no tape to resume
            if s.security_id in seen:
                continue  # quiet: the same stopped tape under another thesis
            seen.add(s.security_id)
            stale.append(Name(s.security_id, s.ticker, symbols.get(s.security_id), edge=s.edge))
    return judged, stale, dict(excluded)


# --- the judgment (pure) --------------------------------------------------------------------------------------


def _scaled(close: Decimal, k: Fraction) -> Decimal:
    return close if k == 1 else close * Decimal(k.numerator) / Decimal(k.denominator)


def _split_words(s: ListedSplit) -> str:
    return f"{s.label} of {s.effective_date.isoformat()}"


def _shaped(ratio: float, splits: Sequence[ListedSplit]) -> ListedSplit | None:
    """The listed split whose factor (either way) the ratio sits within ``TAPE_TOLERANCE`` of, in log space —
    the nearest when several do; only splits of at least ``TAPE_K_MIN`` either way (a small distribution would
    make every ordinary disagreement look split-shaped)."""
    if ratio <= 0:
        return None
    best: tuple[float, ListedSplit] | None = None
    for s in splits:
        if s.status not in _SHAPED_STATUSES:
            continue  # quiet: this split's status is not one a ratio is matched to
        lk = math.log(float(s.factor))
        if not tape_can_tell(s.factor):
            continue  # quiet: too small a factor to tell from an ordinary gap
        dist = min(abs(math.log(ratio) - lk), abs(math.log(ratio) + lk))
        if dist <= TAPE_TOLERANCE and (best is None or dist < best[0]):
            best = (dist, s)
    return best[1] if best else None


def _gap_split(
    splits: Sequence[ListedSplit], *, edge: date | None, through: date
) -> ListedSplit | None:
    """The newest live listed split whose first session falls after the tape's edge (any, for a never-priced
    tape) and on or before ``through`` — the usual reason a vendor stopped serving closes."""
    hits = [
        s
        for s in splits
        if s.status in _SHAPED_STATUSES
        and (edge is None or s.effective_date > edge)
        and s.effective_date <= through
    ]
    return max(hits, key=lambda s: (s.effective_date, s.key_date)) if hits else None


def _order(r: CrossRow | StaleTraded) -> tuple[str, str]:
    return ((r.ticker or "").upper(), str(r.security_id))


def _yahoo_price(
    answer: VendorAnswer | None, session: date, own: float | None
) -> tuple[float | None, bool]:
    """``(Yahoo's price for the session, is it its last price)``: the close it served this pass, else the one
    stored from it (``own``), else its last price that day (``last_price_on``)."""
    close = answer.closes.get(session) if answer is not None else None
    if close is None:
        close = own
    if close is not None:
        return close, False
    last = last_price_on(answer, session)
    return last, last is not None


def judge(
    *,
    session: date,
    asof: date,
    judged: Sequence[Name],
    stale: Sequence[Name],
    stored: Mapping[UUID, Decimal | float],
    massive: GroupedDay,
    listed: Mapping[UUID, Sequence[ListedSplit]],
    tolerance: float,
    filled: Collection[UUID] = (),
) -> TapeCrossCheck:
    """The classes in the module docstring, pure over its inputs. ``stored`` = the session's newest
    stored close per judged company (absent = no bar); ``massive`` = the session's grouped day;
    ``listed`` = each company's split list; ``asof`` = the pass's as-of (the store's scale);
    ``filled`` = the companies whose stored close is Massive.com's own, so never Yahoo's word."""
    out = TapeCrossCheck(
        evaluated=True,
        status=STATUS_ON,
        session=session,
        massive_status=massive.status,
        massive_rows=len(massive.bars),
        massive_skipped=massive.skipped,
        live=massive.live,
        tolerance=tolerance,
    )
    if (
        not massive.bars
    ):  # a closure run by hand (a Saturday answered 200 with 0 rows): nothing to judge against
        return out
    disagree: list[CrossRow] = []
    gaps: list[CrossRow] = []
    no_trade: list[CrossRow] = []
    unmapped: list[CrossRow] = []
    for n in judged:
        if n.answer is not None and n.answer.last_price_unreadable:
            out.quote_unreadable += 1
        splits = list(listed.get(n.security_id, ()))
        sym = n.massive
        have = stored.get(n.security_id)
        own = float(have) if have is not None and n.security_id not in filled else None
        ours, by_quote = _yahoo_price(n.answer, session, own)
        close = None if by_quote else ours
        if sym is None:
            unmapped.append(CrossRow(n.security_id, n.ticker, None, ours=close))
            continue  # quiet: listed as unmapped
        bar = massive.get(sym)
        if bar is None and sym in massive.unread:
            out.massive_unreadable += 1
            continue
        traded = bar is not None and bar.volume > 0
        if not traded:
            if close is not None:
                no_trade.append(CrossRow(n.security_id, n.ticker, sym, ours=close))
                continue  # quiet: listed as no_trade
            out.no_close += 1
            continue
        assert bar is not None
        theirs = float(_scaled(bar.close, scale_after(splits, session, through=asof)))
        row = CrossRow(
            n.security_id, n.ticker, sym, massive=theirs, volume=float(bar.volume), otc=bar.otc
        )
        if have is None:
            gaps.append(row)
        if ours is None:
            out.one_source += 1
            continue
        out.compared += 1
        ours *= float(n.factor)
        off, ratio = disagrees(ours, theirs, tolerance)
        if by_quote and not off:
            out.by_quote += 1
        if off:
            hit = _shaped(ratio, splits) if ratio is not None else None
            disagree.append(
                replace(
                    row,
                    ours=ours,
                    ratio=ratio,
                    split_shaped=hit is not None,
                    split=_split_words(hit) if hit else None,
                    by_quote=by_quote,
                )
            )
    traded_stale: list[StaleTraded] = []
    for n in stale:
        bar = massive.get(n.massive)
        if bar is None or bar.volume <= 0:
            continue  # quiet: no trade seen tonight; the stale list still names the tape
        splits = list(listed.get(n.security_id, ()))
        why = _gap_split(splits, edge=n.edge, through=asof)
        traded_stale.append(
            StaleTraded(
                n.security_id,
                n.ticker,
                n.massive,
                n.edge,
                session,
                close=float(_scaled(bar.close, scale_after(splits, session, through=asof))),
                volume=float(bar.volume),
                split=_split_words(why) if why else None,
                split_status=why.status if why else None,
            )
        )
    out.judged = len(judged)
    out.disagree = tuple(sorted(disagree, key=_order))
    out.vendor_gap = tuple(sorted(gaps, key=_order))
    out.no_trade = tuple(sorted(no_trade, key=_order))
    out.unmapped = tuple(sorted(unmapped, key=_order))
    out.stale_traded = tuple(sorted(traded_stale, key=_order))
    return out


# --- the earlier findings (pure) ------------------------------------------------------------------------------


def _open_finding(r: Mapping, *, kind: str, session: object, raw: object) -> OpenFinding | None:
    """One artifact row as an open finding; ``None`` for a malformed one."""
    try:
        close = float(raw)  # type: ignore[arg-type]
        if kind not in _CARRIED_KINDS or not (close > 0 and math.isfinite(close)):
            return None
        return OpenFinding(
            security_id=UUID(str(r["security_id"])),
            ticker=r.get("ticker") if isinstance(r.get("ticker"), str) else None,
            symbol=r.get("symbol") if isinstance(r.get("symbol"), str) else None,
            ours=r.get("ours"),
            massive=r.get("massive", close),
            volume=r.get("volume"),
            ratio=r.get("ratio"),
            split_shaped=bool(r.get("split_shaped")),
            split=r.get("split"),
            otc=bool(r.get("otc")),
            by_quote=bool(r.get("by_quote")),
            kind=kind,
            session=date.fromisoformat(str(session)),
            raw=close,
            first_raw=r.get("first_raw"),
        )
    except (KeyError, TypeError, ValueError):  # quiet: ``open_findings`` records it as unreadable
        return None


def open_findings(
    payloads: Iterable[Mapping], unreadable: list[str] | None = None
) -> list[OpenFinding]:
    """The findings to re-check, from the run artifacts newest-first: each finished live pass's own, back to the
    newest whose ``carried`` list is complete. One per company and session; a stopped tape is one per
    company, under its first night. A row that cannot be read is appended to ``unreadable``, once.
    """
    from pipeline.cron_run_log import is_finished  # lazy: the artifact module imports this one

    found: dict[tuple[UUID, date], OpenFinding] = {}
    stopped: dict[UUID, OpenFinding] = {}

    def add(f: OpenFinding | None, r: object) -> None:
        if f is None:
            if unreadable is not None and repr(r) not in unreadable:
                unreadable.append(repr(r))
            return
        if f.kind != KIND_STOPPED:
            found.setdefault((f.security_id, f.session), f)
        elif f.security_id not in stopped or f.session < stopped[f.security_id].session:
            stopped[f.security_id] = f

    for doc in payloads:
        if not isinstance(doc, Mapping) or doc.get("mode") != "live" or not is_finished(doc):
            continue  # quiet: only a finished live pass records findings to carry
        block = doc.get("tape_crosscheck")
        if not isinstance(block, Mapping):
            break
        # a pass judges its own session as of that session, so its ``massive`` is the as-traded close
        for kind in (KIND_DISAGREE, KIND_VENDOR_GAP):
            for r in block.get(kind) or ():
                m = r if isinstance(r, Mapping) else {}
                add(
                    _open_finding(m, kind=kind, session=block.get("session"), raw=m.get("massive")),
                    r,
                )
        for r in block.get("stale_traded") or ():
            m = r if isinstance(r, Mapping) else {}
            add(
                _open_finding(m, kind=KIND_STOPPED, session=m.get("session"), raw=m.get("close")), r
            )
        if block.get("carried_ok"):
            for r in block.get("carried") or ():
                m = r if isinstance(r, Mapping) else {}
                add(
                    _open_finding(
                        m, kind=str(m.get("kind")), session=m.get("session"), raw=m.get("raw")
                    ),
                    r,
                )
            break
    return [*found.values(), *(f for k, f in stopped.items() if (k, f.session) not in found)]


def on_reread(
    findings: Sequence[OpenFinding],
    reread: GroupedDay | None,
    *,
    stored: Mapping[tuple[UUID, date], Decimal],
    filled: Collection[tuple[UUID, date]],
    yahoo: Mapping[tuple[UUID, date], tuple[Decimal, Decimal]],
    tolerance: float,
) -> tuple[list[OpenFinding], set[tuple[UUID, date]]]:
    """``(findings, changed)``: each finding of the re-read session put on that file's close, and the
    disagreements it changed. With Yahoo's own close stored or recorded, ``recheck`` judges that; only without
    one can Yahoo's last price close a finding here. One on a bar that is Massive.com's own never closes: it
    shows the updated bar's close."""
    out: list[OpenFinding] = []
    changed: set[tuple[UUID, date]] = set()
    for f in findings:
        bar = reread.get(f.symbol) if reread is not None and f.session == reread.session else None
        pair = (f.security_id, f.session)
        if bar is None or bar.volume <= 0 or float(bar.close) == f.raw:
            out.append(f)
            continue  # quiet: kept as it was
        new = float(bar.close)
        moved = replace(f, raw=new, first_raw=f.raw if f.first_raw is None else f.first_raw)
        if f.kind == KIND_DISAGREE and pair in filled and pair not in yahoo:
            if f.by_quote and f.ratio is not None and float(stored[pair]) == new:
                f = replace(
                    moved, ratio=f.raw * f.ratio / new
                )  # the same last price, beside the new close
            out.append(f)
            continue  # quiet: still open; Massive.com never settles its own finding
        if f.kind == KIND_DISAGREE:
            changed.add(pair)
            if f.by_quote and f.ratio is not None and pair not in stored:
                off, ratio = disagrees(f.raw * f.ratio, new, tolerance)
                if not off:
                    continue  # quiet: Yahoo's last price agrees now; counted as closed
                moved = replace(moved, ratio=ratio)
        out.append(moved)
    return out, changed


def recheck(
    findings: Sequence[OpenFinding],
    *,
    asof: date,
    stored: Mapping[tuple[UUID, date], Decimal],
    edges: Mapping[UUID, date],
    listed: Mapping[UUID, Sequence[ListedSplit]],
    tolerance: float,
    filled: Collection[tuple[UUID, date]] = (),
    yahoo: Mapping[tuple[UUID, date], tuple[Decimal, Decimal]] | None = None,
) -> tuple[OpenFinding, ...]:
    """Those still true: one leaves only when its session's close agrees with Massive.com's. ``stored`` = the
    newest close per (company, session); ``edges`` = each company's newest session; ``filled`` = the pairs
    Massive.com fills, which never settle a ``by_quote`` row; ``yahoo`` = the newest recorded (Yahoo,
    Massive.com) closes, on one scale, judged in a fill's place."""
    out: list[OpenFinding] = []
    for f in findings:
        splits = list(listed.get(f.security_id, ()))
        k = scale_after(splits, f.session, through=max(asof, f.session))
        theirs = float(_scaled(Decimal(repr(f.raw)), k))
        pair = (f.security_id, f.session)
        close = stored.get(pair)
        beside = (yahoo or {}).get(pair) if pair in filled else None
        if beside is not None:
            off, ratio = disagrees(float(beside[0]), float(beside[1]), tolerance)
            ours = theirs * ratio if ratio is not None else float(beside[0])
        elif f.by_quote and (close is None or pair in filled):
            # Yahoo has still sent no close of its own; its last price follows the scale by the ratio
            out.append(
                replace(f, massive=theirs, ours=theirs * f.ratio if f.ratio is not None else f.ours)
            )
            continue  # quiet: still open, and kept in the list above
        if beside is None and close is None:
            edge = edges.get(f.security_id)
            still = f.kind == KIND_STOPPED and (edge is None or edge <= f.session)
            out.append(
                replace(
                    f,
                    kind=KIND_STOPPED if still else KIND_VENDOR_GAP,
                    ours=None,
                    massive=theirs,
                    ratio=None,
                    split_shaped=False,
                    split=None,
                )
            )
            continue  # quiet: still open, and kept in the list above
        if beside is None:
            ours = float(close)
            off, ratio = disagrees(ours, theirs, tolerance)
        if not off:
            continue  # quiet: the close judged now agrees, which closes the finding
        hit = _shaped(ratio, splits) if ratio is not None else None
        out.append(
            replace(
                f,
                kind=KIND_DISAGREE,
                ours=ours,
                massive=theirs,
                ratio=ratio,
                split_shaped=hit is not None,
                split=_split_words(hit) if hit else None,
                by_quote=False,
            )
        )
    return tuple(sorted(out, key=lambda f: (f.session, *_order(f))))


# --- the fetch (once a pass, before the per-thesis loop) and the nightly unit ----------------------------------


def _fault(e: BaseException) -> str:
    msg = " ".join(str(e).split())[:_ERROR_CLIP]
    return f"{type(e).__name__}: {msg}" if msg else type(e).__name__


def fetch_grouped(
    *,
    asof: date,
    allow_live: bool,
    enabled: bool | None = None,
    source: Any = None,
    clock: Callable[[], float] = perf_counter,
) -> GroupedFetch:
    """The pass's ONE grouped read (a cache hit makes no request), made while the cross-check or the price fill is
    on (``enabled`` overrides). FAIL-OPEN: no file is a ``status`` with a ``note``, never an exception. A file with
    no bars is a failed read on a scheduled session, a closure on any other day."""
    try:
        if enabled is None:
            s = get_settings()
            enabled = s.tape_crosscheck or s.price_gap_fill != SCOPE_OFF or massive_first()
    except Exception as e:  # noqa: BLE001  # quiet: the status is failed, with this error
        return GroupedFetch(asof, STATUS_FAILED, _fault(e))
    if not enabled:
        return GroupedFetch(asof, STATUS_OFF, _SWITCHED_OFF)
    got = _fetch(asof, lambda src: src.day(asof, allow_live=allow_live), source=source, clock=clock)
    return _needs_bars(got) if is_scheduled_day(asof) else got


def previous_session(asof: date) -> date:
    """The last session before ``asof`` on the market calendar."""
    return recent_sessions(asof - timedelta(days=1), 1)[0]


def fetch_reread(
    *,
    asof: date,
    allow_live: bool,
    source: Any = None,
    clock: Callable[[], float] = perf_counter,
) -> GroupedFetch:
    """The previous session's file read once more (one request; a cache hit makes none), made while the price
    gap fill is on or Massive.com is asked first. FAIL-OPEN as ``fetch_grouped``; a file with no bars is a failed read.
    """
    session = previous_session(asof)
    try:
        if get_settings().price_gap_fill == SCOPE_OFF and not massive_first():
            return GroupedFetch(session, STATUS_OFF, "the price gap fill is off")
    except Exception as e:  # noqa: BLE001  # quiet: the status is failed, with this error
        return GroupedFetch(session, STATUS_FAILED, _fault(e))
    got = _fetch(
        session, lambda src: src.reread(session, allow_live=allow_live), source=source, clock=clock
    )
    return _needs_bars(got)


def _needs_bars(got: GroupedFetch) -> GroupedFetch:
    """A session's read, failed when its file has no bars: the market traded, so the vendor's file is at fault."""
    if got.day is not None and not got.day.bars:
        return replace(got, status=STATUS_FAILED, note="the file has no bars", day=None)
    return got


def _fetch(
    session: date,
    read: Callable[[Any], GroupedDay],
    *,
    source: Any,
    clock: Callable[[], float],
) -> GroupedFetch:
    """One file read as a status, never an exception."""
    t0 = clock()
    try:
        src = source if source is not None else default_bar_source()
        if src is None:
            return GroupedFetch(session, STATUS_OFF, "no MASSIVE_API_KEY")
        day = read(src)
    except NotServedYet as e:  # quiet: the status says not served yet
        status, note, day = STATUS_NOT_SERVED, str(e)[:_ERROR_CLIP], None
    except CacheMiss:  # quiet: the status says uncached
        status, note, day = STATUS_UNCACHED, "not cached (a --no-live pass)", None
    except MassiveBarsError as e:  # quiet: the status says failed, with the reader's words
        status, note, day = STATUS_FAILED, str(e)[:_ERROR_CLIP], None
    except Exception as e:  # noqa: BLE001  # quiet: the status says failed, with the error
        status, note, day = STATUS_FAILED, _fault(e), None
    else:
        status, note = STATUS_ON, None
    return GroupedFetch(session, status, note, day, duration_s=round(clock() - t0, 3))


# the session's NEWEST stored version per company (the ``stored_bars`` pick: newest ``recorded_at`` wins), and
# whether the price fill wrote THAT version: a fill a later Yahoo close replaced is Yahoo's again
_STORED_SQL = """
    SELECT s.security_id, s.close,
           EXISTS (SELECT 1 FROM price_bar_fill f
                    WHERE f.tenant_id = %(tenant_id)s AND f.security_id = s.security_id
                      AND f.d = %(d)s AND f.bar_recorded_at = s.recorded_at) AS filled
      FROM (SELECT DISTINCT ON (security_id) security_id, close, recorded_at
              FROM fact_price_eod
             WHERE tenant_id = %(tenant_id)s AND security_id = ANY(%(ids)s) AND d = %(d)s
             ORDER BY security_id, recorded_at DESC) s
"""


def read_facts(
    conn: psycopg.Connection,
    *,
    session: date,
    tenant_id: UUID,
    judged: Sequence[UUID],
    listed_for: Sequence[UUID],
) -> tuple[dict[UUID, Decimal], set[UUID], dict[UUID, list[ListedSplit]]]:
    """``(stored, filled, listed)`` — SELECTs only (transaction control is the caller's): the session's newest
    stored close per judged company, the companies whose close the price fill wrote, and the split list (the
    newest version of each split) of every named company."""
    stored: dict[UUID, Decimal] = {}
    filled: set[UUID] = set()
    if judged:
        with conn.cursor() as cur:
            cur.execute(_STORED_SQL, {"tenant_id": tenant_id, "ids": list(judged), "d": session})
            for r in cur.fetchall():
                if r["close"] is not None:
                    stored[r["security_id"]] = Decimal(str(r["close"]))
                if r["filled"]:
                    filled.add(r["security_id"])
    return stored, filled, _read_splits(conn, tenant_id=tenant_id, ids=listed_for)


def _read_splits(
    conn: psycopg.Connection, *, tenant_id: UUID, ids: Sequence[UUID]
) -> dict[UUID, list[ListedSplit]]:
    from repositories import split_repo  # lazy: keep the monitor's import graph narrow

    listed: dict[UUID, list[ListedSplit]] = {}
    if ids:
        for v in split_repo.latest_versions(conn, tenant_id=tenant_id, security_ids=list(ids)):
            listed.setdefault(v.security_id, []).append(listed_from_row(v.model_dump()))
    return listed


# the exact (company, session) closes, newest version of each, and whether the price fill wrote that version
_CARRIED_SQL = """
    SELECT DISTINCT ON (p.security_id, p.d) p.security_id, p.d, p.close,
           EXISTS (SELECT 1 FROM price_bar_fill f
                    WHERE f.tenant_id = p.tenant_id AND f.security_id = p.security_id
                      AND f.d = p.d AND f.bar_recorded_at = p.recorded_at) AS filled
      FROM fact_price_eod p
      JOIN unnest(%(ids)s::uuid[], %(ds)s::date[]) AS q(sid, d)
        ON q.sid = p.security_id AND q.d = p.d
     WHERE p.tenant_id = %(tenant_id)s
     ORDER BY p.security_id, p.d, p.recorded_at DESC
"""

_EDGES_SQL = """
    SELECT security_id, max(d) AS d FROM fact_price_eod
     WHERE tenant_id = %(tenant_id)s AND security_id = ANY(%(ids)s)
     GROUP BY security_id
"""


def read_carried_facts(
    conn: psycopg.Connection, *, tenant_id: UUID, findings: Sequence[OpenFinding]
) -> tuple[
    dict[tuple[UUID, date], Decimal],
    set[tuple[UUID, date]],
    dict[UUID, date],
    dict[UUID, list[ListedSplit]],
]:
    """``(stored, filled, edges, listed)`` for ``recheck``: SELECTs only, transaction control the caller's."""
    ids = sorted({f.security_id for f in findings})
    with conn.cursor() as cur:
        cur.execute(
            _CARRIED_SQL,
            {
                "tenant_id": tenant_id,
                "ids": [f.security_id for f in findings],
                "ds": [f.session for f in findings],
            },
        )
        rows = [r for r in cur.fetchall() if r["close"] is not None]
        stored = {(r["security_id"], r["d"]): Decimal(str(r["close"])) for r in rows}
        filled = {(r["security_id"], r["d"]) for r in rows if r["filled"]}
        cur.execute(_EDGES_SQL, {"tenant_id": tenant_id, "ids": ids})
        edges = {r["security_id"]: r["d"] for r in cur.fetchall()}
    return stored, filled, edges, _read_splits(conn, tenant_id=tenant_id, ids=ids)


def followed_companies(conn: psycopg.Connection, *, tenant_id: UUID) -> set[UUID]:
    """The companies whose earlier findings stay open: every one on a live card, and the benchmarks, which the
    pass prices on no card."""
    from securities.benchmarks import benchmark_ids  # lazy: keep the monitor's import graph narrow

    with conn.cursor() as cur:
        members = card_members(cur)
    return members | set(benchmark_ids(conn, tenant_id=tenant_id).values())


# Yahoo's newest priced answer per session kept beside a Massive.com bar, with the fill it was read against.
# ``since``: only the pairs with an answer recorded since then, and the ones asked for
_BESIDE_SQL = """
    WITH pairs AS (
        SELECT security_id, d FROM price_bar_vendor_read
         WHERE tenant_id = %(tenant_id)s
           AND recorded_at >= coalesce(%(since)s::timestamptz, '-infinity')
        UNION
        SELECT * FROM unnest(%(ids)s::uuid[], %(ds)s::date[]))
    SELECT r.security_id, r.d, r.close, r.massive_close, f.raw_close, f.raw_volume, f.vendor_symbol,
           s.ticker, s.exchange
      FROM pairs q
      JOIN LATERAL (SELECT security_id, d, close, massive_close FROM price_bar_vendor_read
                     WHERE tenant_id = %(tenant_id)s AND security_id = q.security_id AND d = q.d
                       AND close IS NOT NULL
                     ORDER BY recorded_at DESC LIMIT 1) r ON true
      JOIN security_master s ON s.id = r.security_id
      JOIN LATERAL (SELECT raw_close, raw_volume, vendor_symbol FROM price_bar_fill
                     WHERE tenant_id = %(tenant_id)s AND security_id = r.security_id AND d = r.d
                     ORDER BY bar_recorded_at DESC LIMIT 1) f ON true
"""


# how far before a pass's own read the next one starts: longer than any writer holds a transaction open
_BESIDE_OVERLAP = timedelta(hours=6)


@dataclass(frozen=True)
class BesideRead:
    """One completed read of the answers kept beside protected bars, for the run record: the next pass reads
    what was recorded since ``at``. ``rows`` = the pairs read; ``full`` = every pair on record was.
    """

    at: datetime
    tolerance: float
    rows: int
    full: bool

    def to_json(self) -> dict:
        return {
            "at": self.at.isoformat(),
            "tolerance": self.tolerance,
            "rows": self.rows,
            "full": self.full,
        }


def beside_since(doc: object, tolerance: float) -> datetime | None:
    """Where tonight's read of the kept answers may start: the newest finished pass's own read, less an
    overlap. ``None`` = read them all: that pass made no such read, could not re-check its findings, or judged
    by another tolerance."""
    if not isinstance(doc, Mapping):
        return None
    cross, block = doc.get("tape_crosscheck"), doc.get(BESIDE_BLOCK)
    read = block.get("beside") if isinstance(block, Mapping) else None
    if not isinstance(cross, Mapping) or not cross.get("carried_ok") or cross.get("carried_error"):
        return None
    if not isinstance(read, Mapping) or read.get("tolerance") != tolerance:
        return None
    try:
        at = datetime.fromisoformat(str(read.get("at")))
    except ValueError:  # quiet: every pair is read instead
        return None
    return at - _BESIDE_OVERLAP if at.tzinfo is not None else None


def read_beside(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    tolerance: float,
    since: datetime | None = None,
    pairs: Collection[tuple[UUID, date]] = (),
) -> tuple[dict[tuple[UUID, date], tuple[Decimal, Decimal]], list[OpenFinding]]:
    """``(yahoo, disagreeing)``: Yahoo's newest recorded close per protected (company, session) with the
    Massive.com close beside it, and a finding for each pair that disagrees. With ``since``, only the pairs
    with an answer recorded since then (a correction to an old session among them) and ``pairs``. One SELECT.
    """
    yahoo: dict[tuple[UUID, date], tuple[Decimal, Decimal]] = {}
    found: list[OpenFinding] = []
    asked = sorted(pairs) if since is not None else []
    with conn.cursor() as cur:
        cur.execute(
            _BESIDE_SQL,
            {
                "tenant_id": tenant_id,
                "since": since,
                "ids": [sid for sid, _ in asked],
                "ds": [d for _, d in asked],
            },
        )
        rows = cur.fetchall()
    for r in rows:
        ours, theirs = float(r["close"]), float(r["massive_close"])
        yahoo[(r["security_id"], r["d"])] = (r["close"], r["massive_close"])
        off, ratio = disagrees(ours, theirs, tolerance)
        if off:
            found.append(
                OpenFinding(
                    r["security_id"],
                    r["ticker"],
                    r["vendor_symbol"],
                    ours=ours,
                    massive=theirs,
                    volume=None if r["raw_volume"] is None else float(r["raw_volume"]),
                    ratio=ratio,
                    otc=is_otc(r["exchange"]),
                    kind=KIND_DISAGREE,
                    session=r["d"],
                    raw=theirs if r["raw_close"] is None else float(r["raw_close"]),
                )
            )
    return yahoo, found


def _noting_newest(docs: Iterable[Mapping], newest: list[Mapping]) -> Iterator[Mapping]:
    """``docs`` as they are read, the first finished live pass kept in ``newest``."""
    from pipeline.cron_run_log import is_finished  # lazy: the artifact module imports this one

    for doc in docs:
        if not newest and isinstance(doc, Mapping) and doc.get("mode") == "live":
            if is_finished(doc):
                newest.append(doc)
        yield doc


def _carry(
    out: TapeCrossCheck,
    *,
    asof: date,
    tenant_id: UUID,
    connect: Callable[[], psycopg.Connection],
    payloads: Callable[[], Iterable[Mapping]],
    tolerance: float,
    protecting: bool,
    reread: GroupedDay | None = None,
) -> None:
    """Set ``out``'s carried fields: the earlier findings, re-checked, less any this pass made again for the same
    session and any whose company left every card (``left``), plus (``protecting``) each recorded Yahoo close that
    disagrees. A failed re-check keeps every finding as it was; nothing raises."""
    unreadable: list[str] = []
    newest: list[Mapping] = []
    try:
        findings = open_findings(_noting_newest(payloads(), newest), unreadable)
    except Exception as e:  # noqa: BLE001  # quiet: ``carried_error`` prints in the nightly report
        out.carried_error = _fault(e)
        return
    tonight = {r.security_id for r in (*out.disagree, *out.vendor_gap, *out.stale_traded)}
    findings = [f for f in findings if not (f.session == out.session and f.security_id in tonight)]
    out.carried, out.carried_ok = tuple(findings), True
    out.carried_unreadable = len(unreadable)
    if findings or protecting:
        try:
            conn = connect()
            try:
                conn.read_only = True
                yahoo: dict[tuple[UUID, date], tuple[Decimal, Decimal]] = {}
                beside: list[OpenFinding] = []
                known = {(f.security_id, f.session) for f in findings}
                read: BesideRead | None = None
                if protecting:
                    since = (
                        beside_since(newest[0], tolerance) if newest and not unreadable else None
                    )
                    yahoo, beside = read_beside(
                        conn, tenant_id=tenant_id, tolerance=tolerance, since=since, pairs=known
                    )
                    at = conn.execute("SELECT now() AS at").fetchone()["at"]
                    read = BesideRead(at, tolerance, len(yahoo), full=since is None)
                followed = followed_companies(conn, tenant_id=tenant_id)
                left = tuple(f for f in findings if f.security_id not in followed)
                findings = [f for f in findings if f.security_id in followed]
                beside = [f for f in beside if f.security_id in followed]
                new = {
                    (f.security_id, f.session)
                    for f in beside
                    if (f.security_id, f.session) not in known
                    and not (f.session == out.session and f.security_id in tonight)
                }
                findings += [f for f in beside if (f.security_id, f.session) in new]
                stored, filled, edges, listed = read_carried_facts(
                    conn, tenant_id=tenant_id, findings=findings
                )
                conn.rollback()
            finally:
                conn.close()
            # a new one stands only while Massive.com's bar is still the stored one
            findings = [
                f for f in findings if (p := (f.security_id, f.session)) not in new or p in filled
            ]
            findings, changed = on_reread(
                findings,
                reread,
                stored=stored,
                filled=filled,
                yahoo=yahoo,
                tolerance=tolerance,
            )
            out.carried = recheck(
                findings,
                asof=asof,
                stored=stored,
                edges=edges,
                listed=listed,
                tolerance=tolerance,
                filled=filled,
                yahoo=yahoo,
            )
            out.left = left
            out.beside = read
            out.reread_changed = len(changed)
            out.reread_closed = len(changed - {(f.security_id, f.session) for f in out.carried})
        except Exception as e:  # noqa: BLE001  # quiet: in ``carried_error``; all findings stay
            out.carried_error = _fault(e)
    first = {f.security_id: f.session for f in out.carried if f.kind == KIND_STOPPED}
    out.stale_traded = tuple(replace(s, found=first.get(s.security_id)) for s in out.stale_traded)


def _switched_off(grouped: GroupedFetch) -> GroupedFetch:
    """The read as a switched-off monitor sees it: no day to judge, and a read the price fill needed that
    brought none still named."""
    note = _SWITCHED_OFF
    if grouped.day is None and grouped.status != STATUS_OFF:
        note += f"; the price fill's file: {grouped.status}, {grouped.note}"
    return GroupedFetch(grouped.session, STATUS_OFF, note, duration_s=grouped.duration_s)


def run_tape_crosscheck(
    *,
    results: Sequence[Any],
    asof: date,
    allow_live: bool,
    grouped: GroupedFetch,
    tenant_id: UUID,
    connect: Callable[[], psycopg.Connection],
    payloads: Callable[[], Iterable[Mapping]],
    clock: Callable[[], float],
    tolerance: float,
    enabled: bool = True,
    protecting: bool = False,
    reread: GroupedDay | None = None,
) -> TapeCrossCheck:
    """The nightly unit: judge tonight's session, then re-check the earlier findings in ``payloads`` (the run
    artifacts, newest-first), even with no grouped day. ``enabled`` False (the switch) judges nothing tonight.
    ``protecting`` = Massive.com's bars are protected, so Yahoo's recorded answers are judged too.
    ``reread`` = the previous session's file read again (``on_reread``). A ``--no-live`` pass does neither.
    """
    if not enabled:
        grouped = _switched_off(grouped)
    out = _judge_tonight(
        results=results,
        asof=asof,
        allow_live=allow_live,
        grouped=grouped,
        tenant_id=tenant_id,
        connect=connect,
        clock=clock,
        tolerance=tolerance,
    )
    if allow_live:
        _carry(
            out,
            asof=asof,
            tenant_id=tenant_id,
            connect=connect,
            payloads=payloads,
            tolerance=tolerance,
            protecting=protecting,
            reread=reread,
        )
    return out


def _judge_tonight(
    *,
    results: Sequence[Any],
    asof: date,
    allow_live: bool,
    grouped: GroupedFetch,
    tenant_id: UUID,
    connect: Callable[[], psycopg.Connection],
    clock: Callable[[], float],
    tolerance: float,
) -> TapeCrossCheck:
    """Tonight's session judged from ``grouped`` over one ``read_only`` connection.
    A ``--no-live`` pass does not evaluate; no grouped day returns the fetch's status; any fault
    returns ``evaluated=False`` with the ``error``, never an exception. Nothing to judge opens no
    connection."""
    if not allow_live:
        return TapeCrossCheck(status=STATUS_NOT_RUN, note="a --no-live pass")
    base = TapeCrossCheck(
        session=asof, status=grouped.status, note=grouped.note, tolerance=tolerance
    )
    if grouped.day is None:
        base.duration_s = grouped.duration_s
        return base
    t0 = clock()
    try:
        judged, stale, excluded = names_of(results)
        ids = [n.security_id for n in judged]
        named = sorted({*ids, *(n.security_id for n in stale)})
        stored: dict[UUID, Decimal] = {}
        filled: set[UUID] = set()
        listed: dict[UUID, list[ListedSplit]] = {}
        if named:
            conn = connect()
            try:
                conn.read_only = True  # the monitor reads; structurally it cannot write a row
                stored, filled, listed = read_facts(
                    conn, session=asof, tenant_id=tenant_id, judged=ids, listed_for=named
                )
                conn.rollback()  # end the read-only transaction; nothing to keep
            finally:
                conn.close()
        out = judge(
            session=asof,
            asof=asof,
            judged=judged,
            stale=stale,
            stored=stored,
            massive=grouped.day,
            listed=listed,
            tolerance=tolerance,
            filled=filled,
        )
        out.excluded = excluded
    except Exception as e:  # noqa: BLE001  # quiet: the check's ``error`` prints as FAILED
        base.error = _fault(e)
        base.duration_s = round(grouped.duration_s + clock() - t0, 3)
        return base
    out.duration_s = round(grouped.duration_s + clock() - t0, 3)
    return out


# --- the words (the cron log + the Admin line): ONE builder each, over the outcome or its artifact block ------


def _block(cc: TapeCrossCheck | Mapping) -> Mapping:
    return cc.payload()["tape_crosscheck"] if isinstance(cc, TapeCrossCheck) else cc


def _day(v: object) -> date | None:
    try:
        return date.fromisoformat(str(v))
    except (TypeError, ValueError):  # quiet: the line then says "the session"
        return None


def fmt_price(v: object) -> str:
    """A close as its plain decimal digits (73.61, 1.5542, 0.000001) — never rounded away, never ``1e-06``."""
    try:
        d = Decimal(repr(float(v)))  # type: ignore[arg-type]
    except (TypeError, ValueError):  # quiet: the line shows "?" for the price
        return "?"
    return format(d.normalize(), "f")


def _rows(block: Mapping, key: str) -> list[Mapping]:
    return [r for r in (block.get(key) or ()) if isinstance(r, Mapping)]


def _label(r: Mapping) -> str:
    t = r.get("ticker")
    return t if isinstance(t, str) and t else str(r.get("security_id"))


def _names(rows: list[Mapping], value: Callable[[Mapping], str]) -> str:
    shown = ", ".join(f"{_label(r)} {value(r)}" for r in rows[:_SHOWN])
    more = f", +{len(rows) - _SHOWN} more" if len(rows) > _SHOWN else ""
    return shown + more


def _n(b: Mapping, key: str) -> int:
    return int(b.get(key) or 0)


def agree_count(cc: TapeCrossCheck | Mapping) -> int:
    """The companies whose Yahoo close agrees: the compared, less the other two answers."""
    b = _block(cc)
    return max(0, _n(b, "compared") - _n(b, "by_quote") - len(_rows(b, "disagree")))


def quiet_line(cc: TapeCrossCheck | Mapping) -> str:
    """The one nightly line, from the outcome or its artifact block: how many companies fell in each class, a
    class with none left out (but for agree and disagree)."""
    b = _block(cc)
    session = _day(b.get("session"))
    day = fmt_day(session) if session else "the session"
    head = "Massive.com cross-check ·"
    if b.get("error"):
        return f"{head} not checked — {b['error']}"
    status = b.get("status")
    if not b.get("evaluated"):
        if status == STATUS_OFF:
            return f"{head} off ({b.get('note') or 'no MASSIVE_API_KEY'})"
        if status == STATUS_NOT_SERVED:
            return (
                f"{head} {day} not checked — Massive.com had not served it yet (it answers after the "
                "session's end of day)"
            )
        if status == STATUS_FAILED:
            return f"{head} {day} not checked — the Massive.com read failed: {b.get('note') or 'unknown'}"
        return f"{head} {day} not checked — {b.get('note') or status or 'not run'}"
    if not _n(b, "massive_rows"):
        return f"{head} {day} not checked — Massive.com lists no bars for it"
    disagree = _rows(b, "disagree")
    shaped = sum(1 for r in disagree if r.get("split_shaped"))
    by_quote = _n(b, "by_quote")
    parts = [
        f"{day}: {agree_count(b):,} agree with Yahoo's close, "
        + (f"{by_quote:,} with its last price that day (it sent no close), " if by_quote else "")
        + f"{len(disagree):,} disagree"
        + (f" ({shaped} split-shaped)" if shaped else "")
    ]
    if alone := _n(b, "one_source"):
        parts.append(f"{alone:,} from Massive.com alone (no Yahoo price for that day)")
    gaps = _rows(b, "vendor_gap")
    if gaps:
        parts.append(
            f"Massive.com traded {len(gaps)} we have no close for: "
            + _names(gaps, lambda r: fmt_price(r.get("massive")))
        )
    if no_trade := _rows(b, "no_trade"):
        parts.append(f"{len(no_trade)} with no Massive.com trade")
    if unmapped := _rows(b, "unmapped"):
        parts.append(f"{len(unmapped)} with no Massive.com symbol")
    if neither := _n(b, "no_close"):
        parts.append(f"{neither} with no close from either")
    if garbled := _n(b, "massive_unreadable"):
        parts.append(f"{garbled} whose Massive.com row could not be read")
    if garbled := _n(b, "quote_unreadable"):
        parts.append(f"{garbled} whose last price from Yahoo could not be read")
    return f"{head} " + "; ".join(parts)


def disagree_line(cc: TapeCrossCheck | Mapping) -> str | None:
    """The disagreements named, each with both prices and the ratio, or ``None``."""
    rows = _rows(_block(cc), "disagree")
    if not rows:
        return None

    def what(r: Mapping) -> str:
        ratio = r.get("ratio")
        x = f"x{float(ratio):.4g}" if isinstance(ratio, (int, float)) else "x?"
        shaped = f", split-shaped: {r.get('split')}" if r.get("split_shaped") else ""
        yahoo = "Yahoo's last price" if r.get("by_quote") else "Yahoo"
        return (
            f"{yahoo} {fmt_price(r.get('ours'))} vs Massive.com {fmt_price(r.get('massive'))} "
            f"({x}{shaped})"
        )

    return "Massive.com cross-check · disagrees: " + _names(rows, what)


def stale_line(row: Mapping) -> str:
    """One open stale row that traded tonight, naming the listed split after its edge when there is
    one."""
    edge = row.get("edge")
    since = f"no close stored since {edge}" if edge else "no close ever stored"
    line = (
        f"{_label(row)}: {since}, but Massive.com shows it traded tonight ({fmt_price(row.get('close'))}) "
        "— a vendor gap, not a rename"
    )
    if row.get("split"):
        review = " (needs review)" if row.get("split_status") == STATUS_NEEDS_REVIEW else ""
        line += f"; the {row['split']} is on the list{review}"
    if row.get("found"):
        line += f"; first found {row['found']}"
    return line


def stale_lines(cc: TapeCrossCheck | Mapping) -> list[str]:
    return [stale_line(r) for r in _rows(_block(cc), "stale_traded")]


def earlier_rows(cc: TapeCrossCheck | Mapping) -> list[Mapping]:
    """The carried findings to show: all of them, less a stopped tape tonight's own line already names."""
    b = _block(cc)
    named = {str(r.get("security_id")) for r in _rows(b, "stale_traded")}
    return [
        r
        for r in _rows(b, "carried")
        if not (r.get("kind") == KIND_STOPPED and str(r.get("security_id")) in named)
    ]


def earlier_line(cc: TapeCrossCheck | Mapping) -> str | None:
    """The earlier findings still open, each with the night it was found, or ``None``."""
    rows = earlier_rows(cc)
    if not rows:
        return None
    names = _names(rows, lambda r: f"({r.get('session')})")
    return f"Massive.com cross-check · {len(rows)} still open from earlier nights: {names}"


def carried_unreadable_line(n: int) -> str | None:
    """The earlier findings a pass could not read, or ``None``."""
    if not n:
        return None
    what = "1 earlier finding" if n == 1 else f"{n} earlier findings"
    return f"Massive.com cross-check · {what} could not be read and {'is' if n == 1 else 'are'} no longer followed"


def report_lines(cc: TapeCrossCheck) -> list[str]:
    """The cron's printed block (``pipeline.daily.main``): the quiet line, the disagreements named, one line per
    stale row that traded tonight, the earlier findings still open; a failed check or re-check loud; nothing
    on a ``--no-live`` pass. Never a page."""
    earlier = [line] if (line := earlier_line(cc)) else []
    if cc.carried_error:
        earlier.append(
            f"TAPE CROSS-CHECK: earlier findings were not re-checked — {cc.carried_error}"
        )
    if line := carried_unreadable_line(cc.carried_unreadable):
        earlier.append(line)
    if cc.error:
        return [
            f"TAPE CROSS-CHECK FAILED — {cc.error} (tonight's tape was not cross-checked)",
            *earlier,
        ]
    if cc.status == STATUS_NOT_RUN and not cc.evaluated:
        return []
    out = [quiet_line(cc)]
    if line := disagree_line(cc):
        out.append(line)
    out.extend(stale_lines(cc))
    return out + earlier
