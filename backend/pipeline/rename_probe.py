"""The rename recommender: a nightly splice probe of each symbol EDGAR lists for a renamed name.

Each candidate is fetched once into a throwaway cache and spliced against our stored tape: verified
when the median close ratio over ``VERIFY_MIN_OVERLAP`` shared dates is within
``VERIFY_MAX_DEVIATION`` of 1. Never-priced names are judged by vendor bars and listing class.
Results are pending recommendations (invariant 10) for Admin; only ``run_auto_adopt`` applies
anything, on a stricter rule.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING
from uuid import UUID

from domain.feed_kinds import PRICE, feed_kind
from ingest.edgar.submissions import FormerName, NameChangeFiling
from ingest.prices.source import DEFAULT_RANGE, PriceSource, YahooPriceSource
from pipeline.tape_health import is_tape_stale

if TYPE_CHECKING:  # the probe opens a connection; the pure core never needs psycopg
    import psycopg

# VERIFY_MIN_OVERLAP — the fewest shared dates a splice may be judged on: a week of sessions. Below it a
# couple of coincidental closes could "match"; a genuine successor carries our whole recent history, so it
# clears this by a wide margin.
VERIFY_MIN_OVERLAP = 5
# VERIFY_MAX_DEVIATION — how far the median close ratio may sit from 1.0: one percent. The same issuer's
# tape under its new symbol matches ours to float noise; another class or company misses by more.
VERIFY_MAX_DEVIATION = 0.01
# How much of an error message rides the artifact (the name-error convention)
_MAX_ERROR = 300

# THE AUTO-ADOPT RULE — stricter than "verified": a name the company-list refresh PINNED to its old
# ticker (``system:rename-pin``) is adopted onto SEC's new ticker WITHOUT the operator only when the
# splice shares at least AUTO_ADOPT_MIN_OVERLAP dates (a trading month, not a week) AND its median
# ratio reads exactly x1.000 at the three decimals the report prints. Anything less stays the
# operator's Adopt on Admin.
AUTO_ADOPT_MIN_OVERLAP = 20

# The LISTING-CLASS marks (``listing_class``). A naming convention, never proof: EDGAR appends
# "/ADR" to the entity name of an ADR filer ("<name> PLC/ADR"; the older "<name> /ADR/" spelling is
# read the same), and the OTC market's fifth letter marks a five-letter symbol's class (Y = an
# American depositary receipt, F = a foreign ordinary share).
CLASS_ADR = "adr"
CLASS_ORDINARY = "ordinary"
_ADR_NAME = re.compile(r"/\s*ADR\s*/?\s*$")
# The tape monitor's default freshness window (``Settings.tape_stale_days``); the nightly passes the live
# value, so a never-priced candidate is "fresh" by exactly the rule that would call its tape stale.
_DEFAULT_STALE_DAYS = 5


@dataclass(frozen=True)
class CandidateProbe:
    """One EDGAR-listed symbol, spliced against our stored tape: ``overlap`` shared dates, the MEDIAN
    ``ratio`` (candidate / ours; ``None`` with no overlap), ``verified`` per the module rule, ``bars`` the
    vendor served and the newest of them (``last_bar`` — whether adopting it would actually extend our
    tape), or the fetch ``error`` (then nothing else is known)."""

    symbol: str
    verified: bool = False
    overlap: int = 0
    ratio: float | None = None
    bars: int = 0
    last_bar: date | None = None
    error: str | None = None

    def to_json(self) -> dict:
        return {
            "symbol": self.symbol,
            "verified": self.verified,
            "overlap": self.overlap,
            "ratio": self.ratio,
            "bars": self.bars,
            "last_bar": self.last_bar.isoformat() if self.last_bar else None,
            "error": self.error,
        }


@dataclass(frozen=True)
class RenameRecommendation:
    """One renamed name's recommendation: who it is (``security_id`` — the key, never the ticker), where
    our tape stops (``edge``), what EDGAR lists now, each candidate's splice, and the EDGAR evidence that
    it is the same filer. ``recommended`` is the FIRST verified candidate in EDGAR's order (``None`` = none
    verified: the operator may still adopt one, on their own judgment)."""

    security_id: UUID
    ticker: str | None
    edge: date | None
    edgar_tickers: tuple[str, ...]
    candidates: tuple[CandidateProbe, ...]
    edgar_name: str | None = None
    former_names: tuple[FormerName, ...] = ()
    name_change_filings: tuple[NameChangeFiling, ...] = ()

    @property
    def recommended(self) -> str | None:
        return next((c.symbol for c in self.candidates if c.verified), None)

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "edge": self.edge.isoformat() if self.edge else None,
            "edgar_tickers": list(self.edgar_tickers),
            "recommended": self.recommended,
            "candidates": [c.to_json() for c in self.candidates],
            "edgar_name": self.edgar_name,
            "former_names": [
                {"name": f.name, "since": f.since, "until": f.until} for f in self.former_names
            ],
            "name_change_filings": [
                {"filed": f.filed.isoformat(), "accession": f.accession}
                for f in self.name_change_filings
            ],
        }


@dataclass(frozen=True)
class AutoAdoption:
    """One AUTOMATIC adoption (``run_auto_adopt``): the pinned name, the old symbol it was priced under, the
    new SEC ticker adopted, the splice that justified it, and the repair-log row (``change_id``) its Undo
    names — or the ``error`` that stopped the write (then nothing changed)."""

    security_id: UUID
    ticker: str | None
    from_symbol: str | None
    symbol: str
    overlap: int
    ratio: float | None
    change_id: UUID | None = None
    error: str | None = None

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "from_symbol": self.from_symbol,
            "symbol": self.symbol,
            "overlap": self.overlap,
            "ratio": self.ratio,
            "change_id": str(self.change_id) if self.change_id else None,
            "error": self.error,
        }

    def describe(self) -> str:
        if self.error:
            return f"{self.ticker or self.security_id}: auto-adopt of {self.symbol} FAILED — {self.error}"
        ratio = f"x{self.ratio:.3f}" if self.ratio is not None else "x?"
        return (
            f"{self.ticker or self.security_id}: adopted {self.symbol} automatically (was pinned to "
            f"{self.from_symbol}; {self.overlap} shared bars, {ratio}) — Undo on the Admin page"
        )


def listing_class(symbol: str | None, name: str | None = None) -> str | None:
    """The class mark of one listing: ``"adr"``, ``"ordinary"`` or ``None`` (unknown — never
    guessed). An EDGAR entity ``name`` ending "/ADR" (or "/ADR/") marks an ADR; otherwise a
    five-letter alphabetic OTC ``symbol`` ending Y reads ADR and one ending F a foreign ordinary. A
    convention, labeled as one wherever it is shown. Pure."""
    if name and _ADR_NAME.search(name.strip().upper()):
        return CLASS_ADR
    s = (symbol or "").strip().upper()
    if len(s) == 5 and s.isascii() and s.isalpha():
        if s.endswith("Y"):
            return CLASS_ADR
        if s.endswith("F"):
            return CLASS_ORDINARY
    return None


@dataclass(frozen=True)
class UnpricedCandidate:
    """One other symbol EDGAR lists for a never-priced name, as fetched: vendor ``bars``,
    ``last_bar`` or the fetch ``error``, and its ``listing_class``. ``to_json`` uses the
    probe-candidate shape with ``verified`` False and no overlap or ratio, so Admin renders both
    lists with one model.
    """

    symbol: str
    bars: int = 0
    last_bar: date | None = None
    error: str | None = None
    listing_class: str | None = None

    def to_json(self) -> dict:
        return {
            "symbol": self.symbol,
            "verified": False,
            "overlap": 0,
            "ratio": None,
            "bars": self.bars,
            "last_bar": self.last_bar.isoformat() if self.last_bar else None,
            "error": self.error,
            "listing_class": self.listing_class,
        }


@dataclass(frozen=True)
class UnpricedRecommendation:
    """One never-priced name's probe: EDGAR's symbols and name, the member's own class mark, each
    other symbol's fetch, and ``recommended`` (``recommend_unpriced``; ``None`` when none
    qualifies)."""

    security_id: UUID
    ticker: str | None
    edgar_tickers: tuple[str, ...]
    candidates: tuple[UnpricedCandidate, ...]
    member_class: str | None = None
    edgar_name: str | None = None
    recommended: str | None = None

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "edgar_tickers": list(self.edgar_tickers),
            "edgar_name": self.edgar_name,
            "member_class": self.member_class,
            "recommended": self.recommended,
            "candidates": [c.to_json() for c in self.candidates],
        }


@dataclass
class RenameProbe:
    """One pass's rename-probe outcome. ``evaluated``: the probe ran (including a night with nothing
    to probe); ``error``: why it did not; ``fetches``: vendor requests, one per distinct symbol
    across both lists. ``auto_adopted`` / ``auto_adopt_error``: what ``run_auto_adopt`` did.
    ``unpriced``: the never-priced names probed beside the renamed ``rows``."""

    evaluated: bool = False
    rows: tuple[RenameRecommendation, ...] = ()
    error: str | None = None
    fetches: int = 0
    duration_s: float = 0.0
    auto_adopted: tuple[AutoAdoption, ...] = ()
    auto_adopt_error: str | None = None
    unpriced: tuple[UnpricedRecommendation, ...] = ()

    def by_security(self) -> dict[UUID, RenameRecommendation]:
        return {r.security_id: r for r in self.rows}

    def unpriced_by_security(self) -> dict[UUID, UnpricedRecommendation]:
        return {r.security_id: r for r in self.unpriced}

    def payload(self) -> dict:
        """The run artifact's ``rename_probe`` key (one nested object). Readers use ``.get``: an
        artifact without it reads as "not probed", never an alarm.
        """
        return {
            "rename_probe": {
                "evaluated": self.evaluated,
                "error": self.error,
                "fetches": self.fetches,
                "duration_s": round(self.duration_s, 3),
                "rows": [r.to_json() for r in self.rows],
                "auto_adopted": [a.to_json() for a in self.auto_adopted],
                "auto_adopt_error": self.auto_adopt_error,
                "unpriced": [r.to_json() for r in self.unpriced],
            }
        }


def _clip(s: str) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= _MAX_ERROR else s[: _MAX_ERROR - 1] + "…"


def _positive(v: object) -> float | None:
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):  # quiet: no usable close; the overlap leaves it out
        return None
    return f if f > 0 else None


def splice(candidate: Iterable[Mapping], stored: Mapping[date, float]) -> tuple[int, float | None]:
    """``(overlap, median ratio)`` of a candidate's bars (``{d, close, ...}`` dicts, the ``PriceSource``
    shape) against our stored closes (``d -> close``). Only dates where BOTH closes are positive count.
    Pure."""
    ratios: list[float] = []
    for bar in candidate:
        d = bar.get("d")
        c = _positive(bar.get("close"))
        s = _positive(stored.get(d)) if d is not None else None
        if c is not None and s is not None:
            ratios.append(c / s)
    return len(ratios), (median(ratios) if ratios else None)


def judge(symbol: str, bars: Sequence[Mapping], stored: Mapping[date, float]) -> CandidateProbe:
    """One candidate's verdict from its fetched ``bars`` (pure — the rule in the module docstring)."""
    overlap, ratio = splice(bars, stored)
    verified = (
        overlap >= VERIFY_MIN_OVERLAP
        and ratio is not None
        and abs(ratio - 1.0) <= VERIFY_MAX_DEVIATION
    )
    days = [b.get("d") for b in bars if b.get("d") is not None]
    return CandidateProbe(
        symbol=symbol,
        verified=verified,
        overlap=overlap,
        ratio=round(ratio, 6) if ratio is not None else None,
        bars=len(bars),
        last_bar=max(days) if days else None,
    )


def renamed_rows(results: Iterable) -> list[tuple]:
    """``[(StaleTape, NameResult | None)]``: every stopped price row marked ``renamed`` with EDGAR
    symbols, deduped by security (first seen wins), paired with that security's ingest result."""
    out: list[tuple] = []
    seen: set[UUID] = set()
    for r in results:
        names = {x.security_id: x for x in getattr(r, "ingested", ()) or ()}
        for s in getattr(r, "tape_stale", ()) or ():
            if feed_kind(s.kind).key != PRICE.key or not s.renamed or not s.edgar_tickers:
                continue  # quiet: not a renamed price row with symbols to probe
            if s.security_id in seen:
                continue  # quiet: already listed from another thesis
            seen.add(s.security_id)
            out.append((s, names.get(s.security_id)))
    return out


def _ours(s, name) -> set[str]:
    """Our own symbols for a stale row: the master ticker and the price symbol the ingest priced it under."""
    return {
        x.strip().upper()
        for x in (s.ticker, getattr(name, "price_symbol", None))
        if isinstance(x, str) and x.strip()
    }


def unpriced_candidates(s, name) -> tuple[str, ...]:
    """The symbols EDGAR lists for a never-priced row other than our own, in EDGAR's order, de-duplicated
    (case-insensitive) — what the probe fetches for it. Pure."""
    ours = _ours(s, name)
    out: dict[str, None] = {}
    for t in s.edgar_tickers or ():
        sym = str(t).strip().upper()
        if sym and sym not in ours:
            out.setdefault(sym)
    return tuple(out)


def unpriced_rows(results: Iterable) -> list[tuple]:
    """``[(StaleTape, NameResult | None)]``: every stopped price row that is unpriceable, not
    acknowledged, and has another EDGAR symbol to probe (``unpriced_candidates``), deduped by
    security as ``renamed_rows``. An acknowledged name is the operator's "keep it, unpriced" and is
    never probed.
    """
    out: list[tuple] = []
    seen: set[UUID] = set()
    for r in results:
        names = {x.security_id: x for x in getattr(r, "ingested", ()) or ()}
        for s in getattr(r, "tape_stale", ()) or ():
            if feed_kind(s.kind).key != PRICE.key or not s.unpriceable or s.acknowledged:
                continue  # quiet: not a never-priced row, or the steward chose to keep it unpriced
            if s.security_id in seen:
                continue  # quiet: already listed from another thesis
            name = names.get(s.security_id)
            if not unpriced_candidates(s, name):
                continue  # quiet: EDGAR lists no other symbol; the row stays on the stale list
            seen.add(s.security_id)
            out.append((s, name))
    return out


def recommend_unpriced(
    candidates: Iterable[UnpricedCandidate],
    *,
    member_class: str | None,
    asof: date,
    stale_days: int,
) -> str | None:
    """The first candidate a never-priced name may be pointed at on the probe's word: bars served,
    no fetch error, a last bar the tape monitor would NOT call stale on ``asof``, and the member's
    own class mark (both unknown counts as the same). A cross-class candidate is never recommended.
    Pure."""
    for c in candidates:
        if c.error or c.bars <= 0 or c.last_bar is None:
            continue  # quiet: not recommended; it is still listed with its error or bar count
        if is_tape_stale(c.last_bar, asof=asof, stale_days=stale_days):
            continue  # quiet: not recommended; it is still listed with its last bar
        if c.listing_class != member_class:
            continue  # quiet: not recommended; it is still listed with its class
        return c.symbol
    return None


# Our stored tape, latest version per date — the SAME pick the as-of read makes (recorded_at DESC, id DESC),
# tenant-joined through the master so a row can never be read under another tenant's security.
_STORED_SQL = """
    SELECT DISTINCT ON (p.d) p.d, p.close
      FROM fact_price_eod p
      JOIN security_master sm ON sm.id = p.security_id AND sm.tenant_id = p.tenant_id
     WHERE p.security_id = %(sid)s AND p.d <= %(asof)s
     ORDER BY p.d, p.recorded_at DESC, p.id DESC
"""


def read_stored_closes(
    conn: psycopg.Connection, security_id: UUID, *, asof: date
) -> dict[date, float]:
    """``d -> close`` for one security's stored tape up to ``asof`` (SELECT only)."""
    with conn.cursor() as cur:
        cur.execute(_STORED_SQL, {"sid": security_id, "asof": asof})
        return {r["d"]: float(r["close"]) for r in cur.fetchall() if r["close"] is not None}


def _default_source(cache_dir: Path) -> PriceSource:
    return YahooPriceSource(cache_dir=cache_dir, range_=DEFAULT_RANGE)


def run_rename_probe(
    *,
    results: Iterable,
    asof: date,
    allow_live: bool,
    connect: Callable[[], psycopg.Connection],
    clock: Callable[[], float],
    source_factory: Callable[[Path], PriceSource] | None = None,
    stale_days: int = _DEFAULT_STALE_DAYS,
) -> RenameProbe:
    """The nightly unit: probe the renamed and never-priced rows, fetching each distinct candidate
    once.

    Only renamed rows open a (read-only) connection, for their stored tapes. A fault reading the
    tapes is returned in ``RenameProbe.error``, never raised. ``source_factory`` builds the
    ``PriceSource`` over the throwaway dir (default Yahoo); ``stale_days`` is the tape monitor's
    freshness threshold."""
    if not allow_live:
        return RenameProbe()
    t0 = clock()
    rows = renamed_rows(results)
    unpriced = unpriced_rows(results)
    if not rows and not unpriced:
        return RenameProbe(evaluated=True, duration_s=clock() - t0)
    stored: dict[UUID, dict[date, float]] = {}
    if rows:
        try:
            conn = connect()
            try:
                conn.read_only = (
                    True  # the probe reads our tape; structurally it cannot write a row
                )
                stored = {
                    s.security_id: read_stored_closes(conn, s.security_id, asof=asof)
                    for s, _ in rows
                }
                conn.rollback()
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001  # quiet: the probe's error reports it
            return RenameProbe(
                error=f"{type(e).__name__}: {_clip(str(e))}", duration_s=clock() - t0
            )
    fetched: dict[str, list[dict] | str] = (
        {}
    )  # symbol -> bars, or the fetch error (one request each)
    out: list[RenameRecommendation] = []
    out_unpriced: list[UnpricedRecommendation] = []
    with tempfile.TemporaryDirectory(prefix="alphadeck-t2-probe-") as tmp:
        src = (source_factory or _default_source)(Path(tmp))

        def _fetch(sym: str) -> list[dict] | str:
            if sym not in fetched:
                try:
                    fetched[sym] = list(src.get_bars(sym, allow_live=True, force_refresh=True))
                except Exception as e:  # noqa: BLE001  # quiet: the candidate shows this error
                    fetched[sym] = f"{type(e).__name__}: {_clip(str(e))}"
            return fetched[sym]

        for s, name in rows:
            candidates: list[CandidateProbe] = []
            for sym in dict.fromkeys(s.edgar_tickers):  # EDGAR order, de-duplicated
                got = _fetch(sym)
                if isinstance(got, str):
                    candidates.append(CandidateProbe(symbol=sym, error=got))
                else:
                    candidates.append(judge(sym, got, stored[s.security_id]))
            out.append(
                RenameRecommendation(
                    security_id=s.security_id,
                    ticker=s.ticker,
                    edge=s.edge,
                    edgar_tickers=tuple(s.edgar_tickers),
                    candidates=tuple(candidates),
                    edgar_name=getattr(name, "edgar_name", None),
                    former_names=tuple(getattr(name, "former_names", ()) or ()),
                    name_change_filings=tuple(getattr(name, "name_change_filings", ()) or ()),
                )
            )
        for s, name in unpriced:
            edgar_name = getattr(name, "edgar_name", None)
            member = listing_class(s.ticker, edgar_name)
            found: list[UnpricedCandidate] = []
            for sym in unpriced_candidates(s, name):
                got = _fetch(sym)
                mark = listing_class(sym)
                if isinstance(got, str):
                    found.append(UnpricedCandidate(symbol=sym, error=got, listing_class=mark))
                    continue  # quiet: the candidate above carries its fetch error
                days = [b.get("d") for b in got if b.get("d") is not None]
                found.append(
                    UnpricedCandidate(
                        symbol=sym,
                        bars=len(got),
                        last_bar=max(days) if days else None,
                        listing_class=mark,
                    )
                )
            out_unpriced.append(
                UnpricedRecommendation(
                    security_id=s.security_id,
                    ticker=s.ticker,
                    edgar_tickers=tuple(s.edgar_tickers or ()),
                    candidates=tuple(found),
                    member_class=member,
                    edgar_name=edgar_name,
                    recommended=recommend_unpriced(
                        found, member_class=member, asof=asof, stale_days=stale_days
                    ),
                )
            )
    return RenameProbe(
        evaluated=True,
        rows=tuple(out),
        fetches=len(fetched),
        duration_s=clock() - t0,
        unpriced=tuple(out_unpriced),
    )


def auto_adoptable(c: CandidateProbe) -> bool:
    """The STRICT auto-adopt rule (see ``AUTO_ADOPT_MIN_OVERLAP``): no fetch error, at least 20 shared dates,
    and a median ratio that reads exactly x1.000 at three decimals. Pure."""
    return (
        c.error is None
        and c.ratio is not None
        and c.overlap >= AUTO_ADOPT_MIN_OVERLAP
        and round(c.ratio, 3) == 1.0
    )


_PINNED_SQL = """
    SELECT sm.id, sm.ticker, sm.price_symbol, sm.price_symbol_basis,
           EXISTS (SELECT 1 FROM price_symbol_change c
                    WHERE c.security_id = sm.id AND c.basis = %(auto)s) AS auto_before
      FROM security_master sm
     WHERE sm.id = ANY(%(ids)s)
"""


def pinned_ids(results: Iterable) -> set[UUID]:
    """The securities tonight's ingest saw priced under the company-list refresh's PIN (``NameResult
    .price_symbol_basis == system:rename-pin``) — the only names ``run_auto_adopt`` ever looks at. Pure.
    """
    from domain.price_feed_basis import is_rename_pin

    out: set[UUID] = set()
    for r in results:
        for x in getattr(r, "ingested", ()) or ():
            if is_rename_pin(getattr(x, "price_symbol_basis", None)) and x.security_id:
                out.add(x.security_id)
    return out


def run_auto_adopt(
    probe: RenameProbe,
    *,
    results: Iterable,
    allow_live: bool,
    connect: Callable[[], psycopg.Connection],
) -> RenameProbe:
    """Adopt SEC's new ticker for tonight's pinned renamed names (basis ``system:auto-adopt``).

    A row qualifies only when, re-read from the master, the rename pin is still the standing repair,
    the current ticker passes ``auto_adoptable``, and the name was never auto-adopted (an Undo
    sticks). Faults ride ``error`` or ``auto_adopt_error``, never an exception.
    """
    if not allow_live or not probe.evaluated or not probe.rows:
        return probe
    wanted = pinned_ids(results)
    rows = [r for r in probe.rows if r.security_id in wanted]
    if not rows:
        return probe  # the common night: nothing pinned among tonight's renamed rows
    from dataclasses import replace

    from domain.price_feed_basis import BASIS_AUTO_ADOPT, BASIS_RENAME_PIN, is_rename_pin
    from repositories import price_feed_repo

    out: list[AutoAdoption] = []
    try:
        conn = connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    _PINNED_SQL,
                    {"auto": BASIS_AUTO_ADOPT, "ids": [r.security_id for r in rows]},
                )
                pinned = {r["id"]: r for r in cur.fetchall()}
            conn.rollback()
            for rec in rows:
                m = pinned.get(rec.security_id)
                if (
                    m is None
                    or not m["price_symbol"]
                    or not is_rename_pin(m["price_symbol_basis"])
                    or m["auto_before"]
                    or not m["ticker"]
                ):
                    continue  # quiet: not a rename pin, or adopted once before; the recommendation stays for a person
                new = str(m["ticker"]).upper()
                cand = next((c for c in rec.candidates if c.symbol.upper() == new), None)
                if cand is None or not auto_adoptable(cand):
                    continue  # quiet: the match is short of the automatic rule; the recommendation stays for a person
                standing = price_feed_repo.standing_change_for(conn, rec.security_id)
                conn.rollback()
                if (
                    standing is None
                    or standing.basis != BASIS_RENAME_PIN
                    or (standing.new_symbol, standing.new_basis)
                    != (m["price_symbol"], m["price_symbol_basis"])
                ):
                    continue  # quiet: a later repair replaced the pin; the recommendation stays for a person
                row = AutoAdoption(
                    security_id=rec.security_id,
                    ticker=m["ticker"],
                    from_symbol=m["price_symbol"],
                    symbol=new,
                    overlap=cand.overlap,
                    ratio=cand.ratio,
                )
                try:
                    change = price_feed_repo.apply_change(
                        conn,
                        rec.security_id,
                        action="adopt",
                        symbol=new,
                        basis=BASIS_AUTO_ADOPT,
                        detail={"probe": rec.to_json(), "rule": "auto-adopt: >=20 shared, x1.000"},
                    )
                    conn.commit()
                    out.append(replace(row, change_id=change.id))
                except Exception as e:  # noqa: BLE001  # quiet: the adoption shows its error
                    conn.rollback()
                    out.append(replace(row, error=f"{type(e).__name__}: {_clip(str(e))}"))
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001  # quiet: auto_adopt_error reports it
        return replace(
            probe,
            auto_adopted=tuple(out),
            auto_adopt_error=f"{type(e).__name__}: {_clip(str(e))}",
        )
    return replace(probe, auto_adopted=tuple(out))


def describe(rec: RenameRecommendation) -> str:
    """The one-line splice summary the cron report and a page share: the verified successor, or why
    no candidate verified."""
    best = next((c for c in rec.candidates if c.verified), None)
    if best is not None:
        to = f", bars to {best.last_bar.isoformat()}" if best.last_bar else ""
        return (
            f"splice-verified {best.symbol} ({best.overlap} shared bars, x{best.ratio:.3f}{to}) — "
            "Adopt on the Admin page"
        )
    bits = []
    for c in rec.candidates:
        if c.error:
            bits.append(f"{c.symbol}: fetch failed")
        elif c.ratio is None:
            bits.append(f"{c.symbol}: no shared bars")
        else:
            bits.append(f"{c.symbol}: x{c.ratio:.3f} over {c.overlap}")
    return "no candidate splice-verified (" + "; ".join(bits) + ")" if bits else "nothing to probe"


_CLASS_WORDS = {CLASS_ADR: "ADR", CLASS_ORDINARY: "foreign ordinary"}
_MEMBER_WORDS = {CLASS_ADR: "an ADR", CLASS_ORDINARY: "a foreign ordinary"}


def describe_unpriced(rec: UnpricedRecommendation) -> str:
    """The one-line summary of a never-priced name's probe that the cron report prints beside its
    unpriceable row: the recommended symbol, or each candidate's bars and class, flagging
    cross-class ones.
    """
    head = "EDGAR also lists " + ", ".join(c.symbol for c in rec.candidates)
    best = next((c for c in rec.candidates if c.symbol == rec.recommended), None)
    if best is not None:
        to = f" to {best.last_bar.isoformat()}" if best.last_bar else ""
        return f"{head} — Adopt {best.symbol} on the Admin page ({best.bars} bars{to})"
    member = _MEMBER_WORDS.get(rec.member_class or "", "of unknown class")
    bits = []
    for c in rec.candidates:
        if c.error:
            bits.append(f"{c.symbol}: fetch failed")
            continue  # quiet: the line above says its fetch failed
        if not c.bars:
            bits.append(f"{c.symbol}: no bars")
            continue  # quiet: the line above says it has no bars
        to = f" to {c.last_bar.isoformat()}" if c.last_bar else ""
        bit = f"{c.symbol}: {c.bars} bars{to}"
        if rec.member_class and c.listing_class and c.listing_class != rec.member_class:
            bit += (
                f", {_CLASS_WORDS[c.listing_class]} (OTC naming convention) while the member is "
                f"{member}: cross-class, Adopt only with the class confirm (Admin page)"
            )
        else:
            bit += f", class {_CLASS_WORDS.get(c.listing_class or '', 'unknown')}"
        bits.append(bit)
    return f"{head} — no candidate recommended ({'; '.join(bits)})"
