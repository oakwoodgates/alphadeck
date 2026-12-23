"""Per-name feed recency: has a price tape or an ETF fund-shares feed silently ended?

A stopped vendor series returns no error and no bars. One rule (``is_tape_stale``, calendar days, a
``Settings`` threshold per feed) and one dedup (``_stale``) serve both feeds. A monitor, never a
signal: pure, nothing persisted, never on the CallCard. A stopped price tape is classified closed,
renamed or unpriceable (``classify_stop``, ``is_unpriceable``); the quiet reading must be earned,
and no row is ever dropped (invariant #9).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date
from functools import partial
from typing import TYPE_CHECKING
from uuid import UUID

from domain.feed_kinds import FUND_SHARES, PRICE, FeedKind, feed_kind
from domain.price_feed_basis import is_rename_pin

if TYPE_CHECKING:  # avoid importing the ingest module at import time (keeps the layering one-way)
    from ingest.edgar.submissions import DelistingFiling, Deregistration
    from ingest.massive_reference import MassiveRef
    from pipeline.ingest_thesis import NameResult

# The proximity window's defaults, in calendar days around the tape's last bar (``classify_stop``). The
# ``Settings`` fields ``tape_closed_before_days`` / ``tape_closed_after_days`` carry the live values and a
# test pins them equal to these. BEFORE = 30: a Form 25 is filed ahead of the removal (it takes effect ten
# days after filing, and an exchange can file well before the last session). AFTER = 45: the Form 15
# deregistration follows the delisting, and SEC processing can lag it by weeks.
DEFAULT_CLOSED_BEFORE_DAYS = 30
DEFAULT_CLOSED_AFTER_DAYS = 45

# The delisting forms whose DOCUMENT names the class removed (the removal-from-listing pair; the
# 15-12B / 15-12G deregistrations are not read). Kept equal to ``ingest.edgar.form25.FORM_25`` by a test —
# a local copy so this pure module imports nothing from ``ingest`` at run time.
FORM_25 = frozenset({"25", "25-NSE"})


def stale_label(ticker: str | None, security_id: object) -> str:
    """The one display rule for a stale tape: the ticker when there is one, else the security id.

    A ticker-less member renders by id rather than vanishing (invariant #9)."""
    return ticker or str(security_id)


@dataclass(frozen=True)
class StaleTape:
    """One name whose monitored feed has gone stale.

    ``edge`` = the latest stored date (``None`` = no data); ``kind`` = which feed. The diff key is
    ``(kind, security_id)``, never the ticker. ``closed_at``, ``renamed`` and ``edgar_tickers`` come
    from ``classify_stop`` (price rows only); ``acknowledged`` quiets an unpriceable row.
    ``deregistered`` and ``massive_ref`` are evidence fields, never a class.
    """

    ticker: str | None
    security_id: UUID
    edge: date | None
    kind: str = PRICE.key
    closed_at: date | None = None
    renamed: bool = False
    edgar_tickers: tuple[str, ...] | None = None
    acknowledged: bool = False
    deregistered: Deregistration | None = None
    massive_ref: MassiveRef | None = None

    @property
    def label(self) -> str:
        return stale_label(self.ticker, self.security_id)

    @property
    def feed(self) -> FeedKind:
        """The vocabulary entry for this row's kind (noun + repair advice), fail-soft to price."""
        return feed_kind(self.kind)

    @property
    def closed(self) -> bool:
        """Did the tape stop because the name closed (``closed_at`` set) rather than a feed gap?"""
        return self.closed_at is not None

    @property
    def unpriceable(self) -> bool:
        """A price row with no stored bar that is neither closed nor renamed
        (``is_unpriceable``)."""
        return is_unpriceable(
            kind=self.kind, edge=self.edge, closed_at=self.closed_at, renamed=self.renamed
        )

    @property
    def quiet(self) -> bool:
        """Does this row stay off the newly-stale page? True for a closed or an acknowledged row."""
        return self.closed or self.acknowledged


def is_unpriceable(
    *, kind: str | None, edge: date | None, closed_at: date | None, renamed: bool
) -> bool:
    """The one definition of unpriceable: a PRICE row with no stored bar (``edge is None``) that is
    neither closed nor renamed. ``kind=None`` reads as price."""
    return feed_kind(kind).key == PRICE.key and edge is None and closed_at is None and not renamed


@dataclass(frozen=True)
class StopClassification:
    """What ``classify_stop`` concluded about one stopped tape. The default is the loud plain
    stale-repair reading; the quiet one has to be earned."""

    closed_at: date | None = None
    renamed: bool = False
    edgar_tickers: tuple[str, ...] | None = None


UNCLASSIFIED = StopClassification()


def classify_stop(
    *,
    edge: date | None,
    filings: Iterable[DelistingFiling],
    edgar_tickers: tuple[str, ...] | None,
    ticker: str | None,
    price_symbol: str | None,
    asof: date,
    before_days: int = DEFAULT_CLOSED_BEFORE_DAYS,
    after_days: int = DEFAULT_CLOSED_AFTER_DAYS,
    removes_other_class: Callable[[DelistingFiling], bool] | None = None,
    sec_map_tickers: tuple[str, ...] | None = None,
    rename_pinned: bool = False,
) -> StopClassification:
    """Is this stopped price tape a close, a rename or a plain feed gap? Pure.

    1. Rename: EDGAR's list or SEC's ticker map holds symbols and none is ours (with
       ``rename_pinned`` only ``price_symbol`` counts).
    2. Proximity: the delisting filing nearest ``edge`` in the window, by ``asof``, closes it,
       skipping a Form 25 that ``removes_other_class``.
    3. Otherwise a plain repair row."""
    listed = edgar_tickers
    priced = (price_symbol,) if rename_pinned and price_symbol else (ticker, price_symbol)
    ours = {s.strip().upper() for s in priced if s and s.strip()}
    if listed and not ours.intersection(t.strip().upper() for t in listed):
        return StopClassification(renamed=True, edgar_tickers=listed)
    if sec_map_tickers and not ours.intersection(t.strip().upper() for t in sec_map_tickers):
        return StopClassification(renamed=True, edgar_tickers=tuple(sec_map_tickers))
    if edge is None:
        return StopClassification(edgar_tickers=listed)
    before, after = max(0, before_days), max(0, after_days)
    near = [f for f in filings if f.filed <= asof and -before <= (f.filed - edge).days <= after]
    for f in sorted(near, key=lambda f: (abs((f.filed - edge).days), -f.filed.toordinal())):
        if removes_other_class is not None and f.form in FORM_25 and removes_other_class(f):
            continue  # quiet: this Form 25 removed another class, not this security
        return StopClassification(closed_at=f.filed, edgar_tickers=listed)
    return StopClassification(edgar_tickers=listed)


def mark_deregistered(row: StaleTape, evidence: Deregistration | None) -> StaleTape:
    """``row`` carrying the Form 15 ``evidence`` when it is unpriceable and EDGAR's list was read
    and empty (``()``); else ``row`` unchanged. Pure; the class fields are untouched."""
    if evidence is None or not row.unpriceable or row.edgar_tickers != ():
        return row
    return replace(row, deregistered=evidence)


def mark_massive(row: StaleTape, evidence: MassiveRef | None) -> StaleTape:
    """``row`` carrying Massive.com's ``evidence`` when it is an open PRICE row; else ``row``
    unchanged. Pure; the class fields are untouched."""
    if evidence is None or feed_kind(row.kind).key != PRICE.key or row.closed:
        return row
    return replace(row, massive_ref=evidence)


def is_tape_stale(edge: date | None, *, asof: date, stale_days: int) -> bool:
    """Has this tape stopped? True when ``edge`` is None or is ``stale_days`` or more calendar days
    before ``asof`` (``>=``, so 5 tolerates a weekend plus a holiday). ``stale_days <= 0`` turns it
    off.
    """
    if stale_days <= 0:
        return False
    if edge is None:
        return True
    return (asof - edge).days >= stale_days


def _stale(
    rows: Iterable[tuple[UUID, str | None, date | None, Callable[[], StopClassification] | None]],
    *,
    kind: FeedKind,
    asof: date,
    stale_days: int,
) -> tuple[StaleTape, ...]:
    """The shared judgment and dedup over ``(security_id, ticker, edge, classify)`` tuples.

    ``classify`` runs only for a row judged stale (``None`` = unclassified). Dedup by
    ``security_id`` within a kind, because a name in N links yields N results. First-seen order is
    kept."""
    out: list[StaleTape] = []
    seen: set[UUID] = set()
    for security_id, ticker, edge, classify in rows:
        if security_id in seen:
            continue  # quiet: the same company under another link
        seen.add(security_id)
        if is_tape_stale(edge, asof=asof, stale_days=stale_days):
            c = classify() if classify is not None else UNCLASSIFIED
            out.append(
                StaleTape(
                    ticker=ticker,
                    security_id=security_id,
                    edge=edge,
                    kind=kind.key,
                    closed_at=c.closed_at,
                    renamed=c.renamed,
                    edgar_tickers=c.edgar_tickers,
                )
            )
    return tuple(out)


def stale_tapes(
    results: Iterable[NameResult],
    *,
    asof: date,
    stale_days: int,
    closed_before_days: int = DEFAULT_CLOSED_BEFORE_DAYS,
    closed_after_days: int = DEFAULT_CLOSED_AFTER_DAYS,
    removes_other_class: Callable[[str, DelistingFiling], bool] | None = None,
) -> tuple[StaleTape, ...]:
    """The stale PRICE tapes among one thesis's per-name results, each classified by
    ``classify_stop`` from the EDGAR facts on its result. A name whose price leg errored is still
    judged. ``removes_other_class`` is called as ``(label, filing)``; ``None`` counts every Form 25.
    Each row then goes through ``mark_deregistered`` with its first result's deregistration."""
    results = list(results)
    evidence: dict[UUID, Deregistration | None] = {}
    for r in results:
        evidence.setdefault(r.security_id, getattr(r, "deregistration", None))
    rows = _stale(
        (
            (
                r.security_id,
                r.ticker,
                r.tape_edge,
                partial(
                    classify_stop,
                    edge=r.tape_edge,
                    filings=r.delisting_filings,
                    edgar_tickers=r.edgar_tickers,
                    ticker=r.ticker,
                    price_symbol=r.price_symbol,
                    asof=asof,
                    before_days=closed_before_days,
                    after_days=closed_after_days,
                    removes_other_class=(
                        partial(removes_other_class, stale_label(r.ticker, r.security_id))
                        if removes_other_class is not None
                        else None
                    ),
                    sec_map_tickers=getattr(r, "sec_map_tickers", None),
                    rename_pinned=is_rename_pin(getattr(r, "price_symbol_basis", None)),
                ),
            )
            for r in results
        ),
        kind=PRICE,
        asof=asof,
        stale_days=stale_days,
    )
    return tuple(mark_deregistered(s, evidence.get(s.security_id)) for s in rows)


def stale_fund_shares(
    results: Iterable[NameResult], *, asof: date, stale_days: int
) -> tuple[StaleTape, ...]:
    """The stale FUND-SHARES tapes, only for members with ``fund_shares_tracked``.

    The gate matters: an equity has no samples, and a ``None`` edge reads stale. No classifier:
    closed and renamed are price-tape concepts."""
    return _stale(
        (
            (r.security_id, r.ticker, r.fund_shares_edge, None)
            for r in results
            if r.fund_shares_tracked
        ),
        kind=FUND_SHARES,
        asof=asof,
        stale_days=stale_days,
    )
