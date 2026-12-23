"""Insider Buying (``docs/dashboards/insider-tracker.md``): every open-market insider purchase (Form
4 code P) across the counted cards' names in a window, one row per Form 4, newest first: who bought,
how much, whether others bought too, whether it became a trigger, and what the tape did since. Rows
are read back from the shared filing reader's own words, never re-parsed, and dated by the filing
date. The only numbers across rows are counts. ``insider_tracker`` is pure. Display only.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal
from uuid import UUID

from dashboards.baskets import Membership, companies_in, display_ticker
from dashboards.filings import CLUSTER_MIN_BUYERS, FilingRow
from dashboards.market_cap import CapCell
from dashboards.nights import CardNights, Scope, copies
from dashboards.series import Series, SinceMove, since_move, week_start
from domain.enums import Kind
from domain.thesis import SILENT_LABELS

WINDOWS: tuple[int, ...] = (30, 90)  # the window choices, in days
DEFAULT_WINDOW = 30
CLUSTER_WINDOW_DAYS = 30  # two buyers within this many days of each other (inclusive) are a cluster

SinceStatus = Literal["priced", "unpriced", "flagged"]
RoleClass = Literal["officer", "director", "ten_percent_owner", "other"]
ROLE_CLASSES: tuple[RoleClass, ...] = ("officer", "director", "ten_percent_owner", "other")


# ---------------------------------------------------------------------------------------------------------
# reading the reader's words
# ---------------------------------------------------------------------------------------------------------

_P_MARK = (
    ": P purchase"  # the code-P summary opens the headline's summaries (``filings._CODE_ORDER``)
)
_AMENDMENT = re.compile(
    r"^4/A(?: by (?P<by>.+?))? amends (?:the Form 4 filed \S+|an earlier Form 4)$"
)
_MORE = re.compile(r" and (?P<more>\d+) more$")
_SHARES = re.compile(r"^(?P<sh>[\d,]+(?:\.\d+)?) sh(?: @ \$(?P<px>[\d,]+(?:\.\d+)?))?$")
_USD = re.compile(r"^(?P<neg>-)?\$(?P<v>[\d,]+(?:\.\d+)?)$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NO_OWNER = (
    "reporting owner not named"  # ``filings._form4_group``'s words for a row with no insider name
)


@dataclass(frozen=True)
class Purchase:
    """What the page reads back off a Form 4 row's words. ``filer``: the first reporting owner;
    ``role``: the filing's own role words; ``co_filers``: the "and N more" count; ``trade_date``:
    the earliest code-P trade date; ``shares`` / ``price`` / ``usd``: the code-P lines' total,
    shares-weighted price and dollars. ``None`` = not stated.
    """

    filer: str | None
    role: str | None
    co_filers: int
    trade_date: date | None
    shares: float | None
    price: float | None
    usd: float | None


def _num(text: str) -> float:
    return float(text.replace(",", ""))


def _p_line(line: str) -> tuple[date | None, float | None, float | None, float | None] | None:
    """``(trade date, shares, price, dollars)`` of one reader detail line that states a code-P
    transaction ("<date> · P · 12,000 sh @ $4.10 · $49,200 · direct · ..."), else ``None``.
    """
    parts = line.split(" · ")
    if len(parts) < 2 or parts[1] != "P" or not (_DAY.match(parts[0]) or parts[0] == "undated"):
        return None
    day = date.fromisoformat(parts[0]) if parts[0] != "undated" else None
    shares = price = usd = None
    for part in parts[2:]:
        if shares is None and (m := _SHARES.match(part)):
            shares = _num(m["sh"])
            price = _num(m["px"]) if m["px"] else None
        elif usd is None and (m := _USD.match(part)):
            usd = _num(m["v"]) * (-1 if m["neg"] else 1)
    return day, shares, price, usd


def _split_filer(text: str) -> tuple[str, str | None, int]:
    """``(name, role, co-filers)`` of the reader's "Name (Role) and N more". The role is the last
    balanced parenthetical; a filing with no role reads whole as the name, so a name ending in a
    parenthetical with no role cannot be told from a role.
    """
    text = text.strip()
    more = 0
    if (m := _MORE.search(text)) is not None:
        more, text = int(m["more"]), text[: m.start()].rstrip()
    if text.endswith(")"):
        depth = 0
        for i in range(len(text) - 1, -1, -1):
            if text[i] == ")":
                depth += 1
            elif text[i] == "(":
                depth -= 1
                if depth == 0:
                    if i > 0 and text[i - 1] == " ":
                        return text[: i - 1].strip(), text[i + 1 : -1].strip() or None, more
                    break
    return text, None, more


def _filer_of(row: FilingRow) -> tuple[str | None, str | None, int]:
    """``(filer, role, co-filers)`` from the headline. A 4/A record row names its owners ("4/A by X, Y amends ...")
    and states no role; every other row is "Name (Role) and N more: P purchase ...". An unparseable headline gives
    nothing (the row keeps its place, the filer blank)."""
    if (m := _AMENDMENT.match(row.headline)) is not None:
        by = m["by"]
        return (by.strip() if by else None), None, 0
    head, found, _ = row.headline.partition(_P_MARK)
    if not found:
        return None, None, 0
    name, role, more = _split_filer(head)
    if not name or name == NO_OWNER:
        return None, role, more
    return name, role, more


def purchase_of(row: FilingRow) -> Purchase | None:
    """The purchase a Form 4 / 4/A row holds, or ``None``. A Form 4 the reader did not fold as
    routine is a purchase; a 4/A is one only when a detail line states a code-P transaction. Fields
    that do not parse stay ``None``; the row is never dropped.
    """
    if row.kind not in ("form4", "form4a"):
        return None
    if row.kind == "form4" and row.routine:
        return None
    lines = [p for ln in row.detail if (p := _p_line(ln)) is not None]
    if row.kind == "form4a" and not lines:
        return None
    filer, role, co = _filer_of(row)
    days = [d for d, _, _, _ in lines if d is not None]
    shares = [s for _, s, _, _ in lines if s is not None]
    priced = [(s, p) for _, s, p, _ in lines if s is not None and p is not None]
    weight = sum(s for s, _ in priced if s > 0)
    stated = [u for _, _, _, u in lines if u is not None]
    # the reader's ``_code_summary`` rule: the stated dollars, else shares x price; a mean price needs a weight
    usd = sum(stated) if stated else (sum(s * p for s, p in priced) if priced else None)
    return Purchase(
        filer=filer,
        role=role,
        co_filers=co,
        trade_date=min(days) if days else None,
        shares=sum(shares) if shares else None,
        price=sum(s * p for s, p in priced if s > 0) / weight if weight > 0 else None,
        usd=usd,
    )


_TEN_PCT = re.compile(r"\b10\s*%|\bten percent\b|\b10 percent\b", re.I)
_DIRECTOR = re.compile(r"\bdirector\b|\bchair(?:man|woman|person)?\b", re.I)
_OFFICER = re.compile(
    r"\bofficer\b|\bchief\b|\b(?:ceo|cfo|coo|cto|cio|cmo|cro|clo|cao)\b|\bpresident\b|\bvp\b|\b[esv]vp\b"
    r"|\bgeneral counsel\b|\bsecretary\b|\btreasurer\b|\bcontroller\b|\bcomptroller\b",
    re.I,
)


def role_classes(role: str | None) -> tuple[RoleClass, ...]:
    """The classes of the filing's own role words, for the page's role filter: ``officer``,
    ``director``, ``ten_percent_owner`` (several may apply), else ``other``. Reads words only, so
    "Director of Sales" reads as a director.
    """
    if not role:
        return ("other",)
    out: list[RoleClass] = []
    if _OFFICER.search(role):
        out.append("officer")
    if _DIRECTOR.search(role):
        out.append("director")
    if _TEN_PCT.search(role):
        out.append("ten_percent_owner")
    return tuple(out) or ("other",)


def buyer_key(filer: str | None) -> str | None:
    """A buyer's identity: the filer's name casefolded, whitespace collapsed (``None`` = not named)."""
    if not filer:
        return None
    return " ".join(filer.split()).casefold() or None


def accession_key(accession: str | None) -> str | None:
    """An accession as compared across the record and the reader: dashes and whitespace removed (both carry
    EDGAR's dashed form; the key does not depend on it)."""
    if not accession:
        return None
    key = re.sub(r"[\s-]", "", str(accession))
    return key or None


# ---------------------------------------------------------------------------------------------------------
# the clusters
# ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OtherBuyer:
    """Another buyer in a row's cluster: the name and the filing date nearest this row's."""

    name: str
    filed: date


@dataclass(frozen=True)
class Cluster:
    """``buyers`` = distinct buyers on this name within ``CLUSTER_WINDOW_DAYS`` of the row's filing date, the row's
    own included; ``others`` = the other buyers, by name."""

    buyers: int
    others: tuple[OtherBuyer, ...]


def clusters(
    buys: Sequence[tuple[UUID, date, str | None, str | None]],
) -> list[Cluster | None]:
    """A cluster for each purchase, in order: ``buys`` = ``(security, filed, buyer key, buyer
    name)``. A row is in one when at least ``CLUSTER_MIN_BUYERS`` distinct buyers on its security
    filed within ``CLUSTER_WINDOW_DAYS`` days of it, inclusive; one person twice is one buyer. A row
    with no named buyer has none.
    """
    by_sid: dict[UUID, list[int]] = {}
    for i, (sid, _, key, _) in enumerate(buys):
        if key is not None:
            by_sid.setdefault(sid, []).append(i)
    out: list[Cluster | None] = [None] * len(buys)
    for idxs in by_sid.values():
        for i in idxs:
            _, filed, key, _ = buys[i]
            near: dict[str, tuple[int, str, date]] = {}  # buyer key -> (days apart, name, filed)
            for j in idxs:
                _, f2, k2, n2 = buys[j]
                gap = abs((f2 - filed).days)
                if gap <= CLUSTER_WINDOW_DAYS and k2 is not None and k2 != key:
                    if k2 not in near or gap < near[k2][0]:
                        near[k2] = (gap, n2 or k2, f2)
            if len(near) + 1 >= CLUSTER_MIN_BUYERS:
                others = sorted(near.values(), key=lambda t: (t[0], t[1].casefold()))
                out[i] = Cluster(len(near) + 1, tuple(OtherBuyer(n, f) for _, n, f in others))
    return out


# ---------------------------------------------------------------------------------------------------------
# the triggers
# ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TriggerHit:
    """A recorded insider trigger that carries a filing's accession, on one card: ``recorded_on`` = the first night
    in the window the record shows it; ``live`` = it is on the card in effect at the as-of (``None`` = that card
    could not be read)."""

    thesis_id: UUID
    thesis_name: str
    recorded_on: date
    live: bool | None


def _insider_keys(card: Any) -> set[tuple[UUID, str]]:
    """The ``(security, accession)`` pairs the card's insider ENTRY triggers carry in their sources."""
    out: set[tuple[UUID, str]] = set()
    for (role, sid, kind, _), refs in copies(card).items():
        if role != "entry_trigger" or kind != Kind.INSIDER:
            continue  # quiet: not an insider entry trigger
        for ref in refs:
            for p in ref.sources:
                if (key := accession_key(p.ref)) is not None:
                    out.add((sid, key))
    return out


def trigger_hits(cards: Sequence[CardNights]) -> dict[tuple[UUID, str], tuple[TriggerHit, ...]]:
    """``(security, accession key) -> its hits``, one per card whose recorded nights in the window
    show an insider entry trigger carrying it. The first night wins; ``live`` says whether the
    newest night in the window still carries it. A night with no card is skipped.
    """
    out: dict[tuple[UUID, str], list[TriggerHit]] = {}
    for cn in cards:
        newest = cn.nights[-1] if cn.nights else None
        standing = _insider_keys(newest.card) if newest is not None and newest.card else None
        first: dict[tuple[UUID, str], date] = {}
        for night in cn.nights:
            if night.card is None:
                continue  # quiet: the page counts the night in nights_unreadable
            for key in _insider_keys(night.card):
                first.setdefault(key, night.asof)
        for key, day in first.items():
            live = None if standing is None else key in standing
            out.setdefault(key, []).append(TriggerHit(cn.thesis_id, cn.thesis_name, day, live))
    return {
        k: tuple(sorted(v, key=lambda h: (h.thesis_name.casefold(), str(h.thesis_id))))
        for k, v in out.items()
    }


# ---------------------------------------------------------------------------------------------------------
# the inputs and the page
# ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TrackerInputs:
    """Everything the router read. ``filings``: each name's reader rows from ``window_start -
    CLUSTER_WINDOW_DAYS`` through the as-of; ``nights``: each counted card's recorded nights in the
    window; ``closes``: each unflagged purchased name's ``{day: close}``, ``bench`` the benchmark's;
    ``flagged``: ``security -> reason``; ``caps``: approximate caps at the as-of.
    """

    asof: date
    window_days: int
    include_silent: bool
    scope: Scope
    basket_rows: int
    silent_rows_left_out: int
    unresolved_rows: int
    memberships: Sequence[Membership]
    filings: Mapping[UUID, Sequence[FilingRow]]
    nights: Sequence[CardNights]
    closes: Mapping[UUID, Mapping[date, float]]
    bench: Mapping[date, float]
    flagged: Mapping[UUID, str]
    caps: Mapping[UUID, CapCell]


@dataclass(frozen=True)
class CardChip:
    """A card a name sits on: the card, the ticker the Cockpit's ``?name=`` key wants there, and ``silent`` = the
    label ("Context" / "Bench") when the name sits there only silently (it never counts toward the call).
    """

    thesis_id: UUID
    thesis_name: str
    ticker: str
    silent: str | None


@dataclass(frozen=True)
class Cap:
    """The approximate market cap at the as-of and its tier (the Peer Table's rule); ``gap`` is why it is blank."""

    value: float | None
    tier: str | None
    gap: str | None
    note: str | None


@dataclass(frozen=True)
class PurchaseRow:
    """One Form 4 holding a purchase, ready to show. ``filed``: the filing date (the public clock);
    ``week``: the Monday of its week; ``headline`` / ``detail`` / ``tags``: the reader's own,
    unchanged; ``triggers``: recorded insider triggers carrying this accession (empty = not a
    trigger); ``silent_only``: every card holds the name in Context or Bench.
    """

    key: str
    security_id: UUID
    ticker: str
    accession: str | None
    form: str
    url: str | None
    filed: date
    week: date
    trade_date: date | None
    filed_days_after: int | None
    cards: tuple[CardChip, ...]
    silent_only: bool
    filer: str | None
    role: str | None
    role_classes: tuple[RoleClass, ...]
    co_filers: int
    shares: float | None
    price: float | None
    usd: float | None
    tags: tuple[str, ...]
    headline: str
    detail: tuple[str, ...]
    cluster: Cluster | None
    triggers: tuple[TriggerHit, ...]
    since: SinceMove
    cap: Cap


@dataclass(frozen=True)
class NoteName:
    """A name set aside from the tape, listed on the quiet line: ``reason`` = the flags' labels."""

    security_id: UUID
    ticker: str
    reason: str | None


@dataclass(frozen=True)
class Counts:
    """The work the page shows on its quiet line. Counts of what was read and listed, never a statistic over the
    rows' returns (rule 6). ``filings_read`` = the Form 4s and 4/As filed in the window = ``purchases`` +
    ``routine_folded`` + ``amendments_no_purchase``."""

    cards_counted: int
    live_cards: int
    not_yet_created: int
    roster_fallback: int
    basket_rows: int
    silent_rows_left_out: int
    unresolved_rows: int
    names_read: int
    filings_read: int
    purchases: int
    routine_folded: int
    amendments_no_purchase: int
    names_with_purchases: int
    filer_unresolved: int
    cluster_rows: int
    cluster_names: int
    trigger_rows: int
    nights_read: int
    nights_unreadable: int
    names_unpriced: int
    names_flagged: int
    cap_blank: int


@dataclass(frozen=True)
class InsiderTracker:
    asof: date
    window_days: int
    window_start: date
    include_silent: bool
    rows: tuple[PurchaseRow, ...]
    counts: Counts
    flagged: tuple[NoteName, ...]


def window_start(asof: date, window_days: int) -> date:
    """The first filing date the window lists: ``window_days`` calendar days back from the as-of, inclusive."""
    return asof - timedelta(days=window_days)


def read_start(asof: date, window_days: int) -> date:
    """The first filing date the router reads: the window's start less the cluster window, so a row at the
    window's edge counts the buyers just before it."""
    return window_start(asof, window_days) - timedelta(days=CLUSTER_WINDOW_DAYS)


def purchases_in(
    filings: Mapping[UUID, Sequence[FilingRow]],
) -> list[tuple[UUID, FilingRow, Purchase]]:
    """Every purchase the reader's rows hold, as ``(security, row, purchase)``, in a stable order (security, then
    filing date, then accession)."""
    out = [
        (sid, row, p)
        for sid, rows in filings.items()
        for row in rows
        if (p := purchase_of(row)) is not None
    ]
    out.sort(key=lambda t: (str(t[0]), t[1].date, t[1].accession or ""))
    return out


def purchase_security_ids(
    filings: Mapping[UUID, Sequence[FilingRow]], asof: date, window_days: int
) -> list[UUID]:
    """The names with a purchase filed in the window (the ones the router prices), in a stable order."""
    start = window_start(asof, window_days)
    return sorted(
        {sid for sid, row, _ in purchases_in(filings) if start <= row.date <= asof}, key=str
    )


def row_key(sid: UUID, accession: str | None, filed: date) -> str:
    """A short stable id for one purchase row (unique within a response)."""
    return hashlib.sha1(f"{sid}|{accession or filed}".encode()).hexdigest()[:16]


def cap_of(c: CapCell) -> Cap:
    return Cap(c.value, c.tier.value if c.tier is not None else None, c.gap, c.note)


def _chips(rows: Sequence[Membership]) -> tuple[dict[UUID, tuple[CardChip, ...]], dict[UUID, str]]:
    """Each counted name's card chips and the ticker it shows under (``baskets.display_ticker``)."""
    chips: dict[UUID, tuple[CardChip, ...]] = {}
    tickers: dict[UUID, str] = {}
    for sid, cards in companies_in(rows):
        tickers[sid] = display_ticker(cards)
        chips[sid] = tuple(
            CardChip(
                c.thesis_id,
                c.thesis_name,
                c.ticker,
                c.links[0] if c.links and all(link in SILENT_LABELS for link in c.links) else None,
            )
            for c in cards
        )
    return chips, tickers


def _order(r: PurchaseRow) -> tuple:
    return (
        -r.filed.toordinal(),
        -(r.usd if r.usd is not None else float("-inf")),
        r.ticker.casefold(),
        r.accession or "",
    )


def insider_tracker(inp: TrackerInputs) -> InsiderTracker:
    """The page's payload: one row per Form 4 holding a purchase filed in the window, with its cluster, its
    recorded triggers, the tape since and the cap, and the counts of what was read."""
    start = window_start(inp.asof, inp.window_days)
    chips, tickers = _chips(inp.memberships)
    bench = Series.of(inp.bench)
    series = {sid: Series.of(c) for sid, c in inp.closes.items()}
    hits = trigger_hits(inp.nights)

    found = purchases_in(
        inp.filings
    )  # the lead-in included: the clusters see the buyers just before the window
    cl = clusters(
        [(sid, row.date, buyer_key(p.filer), p.filer) for sid, row, p in found],
    )

    rows: list[PurchaseRow] = []
    flagged_names: dict[UUID, NoteName] = {}
    unpriced: set[UUID] = set()
    for (sid, fr, p), cluster in zip(found, cl, strict=True):
        if not start <= fr.date <= inp.asof:
            continue  # quiet: filed outside the window; read only to find clusters
        ticker = tickers.get(sid) or fr.ticker
        if sid in inp.flagged:
            move = SinceMove("flagged", reason=inp.flagged[sid])
            flagged_names.setdefault(sid, NoteName(sid, ticker, inp.flagged[sid]))
        else:
            move = since_move(series.get(sid), bench, fr.date, inp.asof)
            if move.status == "unpriced":
                unpriced.add(sid)
        card_chips = chips.get(sid, ())
        rows.append(
            PurchaseRow(
                key=row_key(sid, fr.accession, fr.date),
                security_id=sid,
                ticker=ticker,
                accession=fr.accession,
                form=fr.form,
                url=fr.url,
                filed=fr.date,
                week=week_start(fr.date),
                trade_date=p.trade_date,
                filed_days_after=(
                    (fr.date - p.trade_date).days
                    if p.trade_date is not None and p.trade_date < fr.date
                    else None
                ),
                cards=card_chips,
                silent_only=bool(card_chips) and all(c.silent is not None for c in card_chips),
                filer=p.filer,
                role=p.role,
                role_classes=role_classes(p.role),
                co_filers=p.co_filers,
                shares=p.shares,
                price=p.price,
                usd=p.usd,
                tags=fr.tags,
                headline=fr.headline,
                detail=fr.detail,
                cluster=cluster,
                triggers=hits.get((sid, accession_key(fr.accession) or ""), ()),
                since=move,
                cap=cap_of(inp.caps[sid]) if sid in inp.caps else Cap(None, None, "no_price", None),
            )
        )
    rows.sort(key=_order)

    window_filings = [
        fr
        for rs in inp.filings.values()
        for fr in rs
        if fr.kind in ("form4", "form4a") and start <= fr.date <= inp.asof
    ]
    listed = {(r.security_id, r.accession) for r in rows}
    with_purchase = sum(1 for fr in window_filings if (fr.security_id, fr.accession) in listed)
    routine = sum(1 for fr in window_filings if fr.kind == "form4" and fr.routine)
    names = {r.security_id for r in rows}
    cluster_rows = [r for r in rows if r.cluster is not None]
    window_nights = [n for cn in inp.nights for n in cn.nights]

    def by_ticker(n: NoteName) -> tuple[str, str]:
        return (n.ticker.casefold(), str(n.security_id))

    return InsiderTracker(
        asof=inp.asof,
        window_days=inp.window_days,
        window_start=start,
        include_silent=inp.include_silent,
        rows=tuple(rows),
        counts=Counts(
            cards_counted=len(inp.nights),
            live_cards=inp.scope.live_cards,
            not_yet_created=inp.scope.not_yet_created,
            roster_fallback=inp.scope.roster_fallback,
            basket_rows=inp.basket_rows,
            silent_rows_left_out=inp.silent_rows_left_out,
            unresolved_rows=inp.unresolved_rows,
            names_read=len(inp.filings),
            filings_read=len(window_filings),
            purchases=len(rows),
            routine_folded=routine,
            amendments_no_purchase=len(window_filings) - with_purchase - routine,
            names_with_purchases=len(names),
            filer_unresolved=sum(1 for r in rows if r.filer is None),
            cluster_rows=len(cluster_rows),
            cluster_names=len({r.security_id for r in cluster_rows}),
            trigger_rows=sum(1 for r in rows if r.triggers),
            nights_read=len(window_nights),
            nights_unreadable=sum(1 for n in window_nights if n.card is None),
            names_unpriced=len(unpriced),
            names_flagged=len(flagged_names),
            cap_blank=sum(1 for r in rows if r.cap.value is None),
        ),
        flagged=tuple(sorted(flagged_names.values(), key=by_ticker)),
    )
