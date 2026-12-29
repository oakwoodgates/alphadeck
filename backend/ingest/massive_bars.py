"""Massive.com raw (as-traded) daily bars: the grouped day behind the tape cross-check, and the
per-ticker range the price leg uses to fill sessions Yahoo left empty.

No ``MASSIVE_API_KEY``, no source. Live reads share the Massive.com limiter; the key never
reaches a cached or raised URL. A session not served yet raises ``NotServedYet``; neither it nor an
empty day is cached. Values are exact decimals; an unreadable row is reported. A re-read has its
own file. Files are pruned after ``CACHE_KEEP_DAYS``.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

from domain.market_time import market_today, market_tz
from domain.settings import get_settings
from ingest import CacheMiss
from ingest.funds import polygon as _funds_polygon
from ingest.http import polite_get

_DEFAULT_CACHE = Path(__file__).resolve().parents[2] / "data" / "polygon_cache" / "grouped"
_DEFAULT_RANGE_CACHE = _DEFAULT_CACHE.parent / "range"
GROUPED_PATH = "/v2/aggs/grouped/locale/us/market/stocks"
RANGE_PATH = "/v2/aggs/ticker"
RANGE_LIMIT = 5000  # one request covers ~20 years of sessions
CACHE_KEEP_DAYS = 30

# The ONE Massive.com request budget (``ingest/funds/polygon.py``): the split reference and the fund shares pace
# on this same limiter, so the grouped read never spends the free tier a second time.
LIMITER = _funds_polygon.LIMITER
RETRY_WAIT_S = _funds_polygon.RETRY_WAIT_S
_SLEEP = time.sleep  # the 429-wait sleeper (``polite_get``'s ``sleep=`` seam)

# the words of the 403 Massive.com answers for a session it has not served yet
_NOT_SERVED = "before end of day"
_STATUS_HINTS = {
    401: " — bad MASSIVE_API_KEY",
    403: " — the key's plan does not cover this endpoint",
}
_CACHE_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:\.reread)?\.json$")
# a range's cache file: ``<market day>__<symbol>__<start>__<end>.json`` (the day it was read names it first)
_RANGE_NAME = re.compile(
    r"^(\d{4}-\d{2}-\d{2})__[A-Za-z0-9.]+__\d{4}-\d{2}-\d{2}__\d{4}-\d{2}-\d{2}\.json$"
)
_SYMBOL = re.compile(r"^[A-Za-z0-9.]+$")


class MassiveBarsError(Exception):
    """A grouped-bars read failed for real (auth / plan / server / network / an unreadable body) — message
    key-scrubbed."""


class NotServedYet(Exception):
    """Massive.com has not served the session yet (HTTP 403 "before end of day"): a STATUS, never an error."""


@dataclass(frozen=True)
class MassiveBar:
    """One raw (as-traded) daily bar. ``otc`` is Massive.com's own venue flag."""

    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal
    volume: Decimal
    otc: bool = False


@dataclass
class GroupedDay:
    """One session's grouped bars by Massive.com symbol. ``status`` is the body's (``OK`` / ``DELAYED``);
    ``skipped`` the unreadable rows, ``unread`` the symbols among them that could be read; ``live`` = read
    from Massive.com on this call (else the cache). ``first_read``: a re-read of a session with no earlier
    copy on disk.
    """

    session: date
    status: str | None
    bars: dict[str, MassiveBar] = field(default_factory=dict)
    skipped: int = 0
    live: bool = False
    unread: set[str] = field(default_factory=set)
    first_read: bool = False

    def get(self, symbol: str | None) -> MassiveBar | None:
        return self.bars.get(symbol) if symbol else None


class RangeBars(dict[date, MassiveBar]):
    """One symbol's bars by session. ``unread_days``: sessions whose row was there but could not be read;
    ``unread_undated``: rows that named no readable session."""

    def __init__(self) -> None:
        super().__init__()
        self.unread_days: set[date] = set()
        self.unread_undated = 0

    def put(self, d: date | None, bar: MassiveBar | None) -> None:
        """Keep one row, or note that it could not be read."""
        if d is None:
            self.unread_undated += 1
        elif bar is None:
            self.unread_days.add(d)
        else:
            self[d] = bar


def grouped_url(session: date) -> str:
    """The session's URL WITHOUT the apiKey (every message and the request log use this form)."""
    return (
        f"{get_settings().polygon_base}{GROUPED_PATH}/{session.isoformat()}"
        "?adjusted=false&include_otc=true"
    )


def range_url(symbol: str, start: date, end: date) -> str:
    """One symbol's raw daily bars ``start..end`` (inclusive), WITHOUT the apiKey."""
    return (
        f"{get_settings().polygon_base}{RANGE_PATH}/{symbol}/range/1/day/{start.isoformat()}/"
        f"{end.isoformat()}?adjusted=false&sort=asc&limit={RANGE_LIMIT}"
    )


def massive_symbol(symbol: str | None) -> str | None:
    """The vendor symbol as Massive.com writes it: a class share's dash becomes a dot (``XXX-B`` ->
    ``XXX.B``); anything else is unchanged (upper-cased). ``None`` for a blank symbol (nothing to
    look up).
    """
    if symbol is None or not symbol.strip():
        return None
    return symbol.strip().upper().replace("-", ".")


def _num(v: object) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = v if isinstance(v, Decimal) else Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None  # quiet: not a number; the row's parser decides if the row stands
    return d if d.is_finite() else None


def _bar(o: object, h: object, low: object, c: object, v: object, otc: object) -> MassiveBar | None:
    close, volume = _num(c), _num(v)
    if close is None or volume is None or close <= 0 or volume < 0:
        return None
    return MassiveBar(_num(o), _num(h), _num(low), close, volume, otc is True)


def parse_grouped(text: str, *, session: date) -> GroupedDay:
    """One grouped-day body as a ``GroupedDay``. A row missing ``T`` / ``c`` / ``v``, or carrying a non-numeric,
    non-positive close or a negative volume, is skipped and counted. Raises ``ValueError`` on a body that is not
    a JSON object."""
    payload = json.loads(text, parse_float=Decimal)
    if not isinstance(payload, dict):
        raise ValueError("Massive.com grouped bars: the body is not a JSON object")
    out = GroupedDay(session=session, status=_status(payload))
    for r in payload.get("results") or []:
        sym = r.get("T") if isinstance(r, Mapping) else None
        bar = (
            _bar(r.get("o"), r.get("h"), r.get("l"), r.get("c"), r.get("v"), r.get("otc"))
            if isinstance(sym, str) and sym.strip()
            else None
        )
        if bar is None:
            out.skipped += 1
            if isinstance(sym, str) and sym.strip():
                out.unread.add(sym.strip())
            continue
        out.bars[sym.strip()] = bar  # the vendor's own spelling (a preferred reads ``SCHWpD``)
    return out


def _session_of_t(t: object) -> date | None:
    """A row's ``t`` (epoch milliseconds: the session's midnight on a range row, its close on a grouped row) as
    the market date it falls on."""
    if isinstance(t, bool) or not isinstance(t, (int, Decimal)):
        return None
    try:
        return datetime.fromtimestamp(int(t) / 1000, tz=market_tz()).date()
    except (OverflowError, OSError, ValueError):  # quiet: the caller counts the row as undated
        return None


def parse_range(text: str) -> RangeBars:
    """One per-ticker range body as ``{session: MassiveBar}``. A row with no readable ``t`` / close / volume is
    left out and noted (never patched). Raises ``ValueError`` on a body that is not a JSON object.
    """
    payload = json.loads(text, parse_float=Decimal)
    if not isinstance(payload, dict):
        raise ValueError("Massive.com range bars: the body is not a JSON object")
    out = RangeBars()
    for r in payload.get("results") or []:
        if not isinstance(r, Mapping):
            out.unread_undated += 1
            continue
        d = _session_of_t(r.get("t"))
        out.put(d, _bar(r.get("o"), r.get("h"), r.get("l"), r.get("c"), r.get("v"), r.get("otc")))
    return out


def _compact_range(bars: RangeBars) -> str:
    """The cache form: the bars, and what could not be read only when something could not."""

    def num(d: Decimal | None) -> str:
        return "null" if d is None else str(d)

    rows = ",".join(
        f'"{d.isoformat()}":[{num(b.open)},{num(b.high)},{num(b.low)},{num(b.close)},{num(b.volume)},'
        f"{'true' if b.otc else 'false'}]"
        for d, b in sorted(bars.items())
    )
    unread = ""
    if bars.unread_days:
        unread += f',"unread_days":{json.dumps(sorted(d.isoformat() for d in bars.unread_days))}'
    if bars.unread_undated:
        unread += f',"unread_undated":{bars.unread_undated}'
    return f'{{"bars":{{{rows}}}{unread}}}'


def _from_compact_range(text: str) -> RangeBars:
    payload = json.loads(text, parse_float=Decimal)
    out = RangeBars()
    for d, row in (payload.get("bars") or {}).items():
        out.put(
            date.fromisoformat(d),
            _bar(*row) if isinstance(row, list) and len(row) == 6 else None,
        )
    out.unread_days.update(date.fromisoformat(d) for d in payload.get("unread_days") or [])
    out.unread_undated += int(payload.get("unread_undated") or 0)
    return out


def _status(payload: Mapping[str, Any]) -> str | None:
    s = payload.get("status")
    return str(s) if s is not None else None


def _compact(day: GroupedDay) -> str:
    """The cache form: ``{"session", "status", "skipped", "bars": {T: [o, h, l, c, v, otc]}}`` (``unread`` too
    when a symbol's row could not be read), every number written as its exact decimal text (``str(Decimal)`` is
    valid JSON for every finite value)."""

    def num(d: Decimal | None) -> str:
        return "null" if d is None else str(d)

    rows = ",".join(
        f"{json.dumps(sym)}:[{num(b.open)},{num(b.high)},{num(b.low)},{num(b.close)},{num(b.volume)},"
        f"{'true' if b.otc else 'false'}]"
        for sym, b in day.bars.items()
    )
    meta = {"session": day.session.isoformat(), "status": day.status, "skipped": day.skipped}
    if day.unread:
        meta["unread"] = sorted(day.unread)
    head = json.dumps(meta)
    return f'{head[:-1]},"bars":{{{rows}}}}}'


def _from_compact(text: str, *, session: date) -> GroupedDay:
    payload = json.loads(text, parse_float=Decimal)
    out = GroupedDay(
        session=session, status=_status(payload), skipped=int(payload.get("skipped") or 0)
    )
    for sym, row in (payload.get("bars") or {}).items():
        bar = _bar(*row) if isinstance(row, list) and len(row) == 6 else None
        if bar is None:
            out.skipped += 1
            out.unread.add(sym)
            continue
        out.bars[sym] = bar
    out.unread.update(str(sym) for sym in payload.get("unread") or [])
    return out


Fetch = Callable[[str], str]


class Limiter(Protocol):
    def acquire(self) -> None: ...


class MassiveBarSource:
    """The keyed grouped-bars adapter. ``fetch`` is the socket seam (a test passes a fake that never touches the
    network); by default it is the paced, key-appending ``polite_get`` on ``limiter`` (the shared budget).
    """

    name = "polygon"

    def __init__(
        self,
        *,
        api_key: str,
        cache_dir: Path | None = None,
        fetch: Fetch | None = None,
        today: Callable[[], date] = market_today,
        limiter: Limiter | None = None,
        sleep: Callable[[float], None] | None = None,
        keep_days: int = CACHE_KEEP_DAYS,
        range_cache_dir: Path | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("MassiveBarSource requires a non-empty api_key")
        self._api_key = api_key
        self._cache_dir = cache_dir or _DEFAULT_CACHE
        # the range reads' cache: beside the grouped days by default, inside an explicit ``cache_dir`` otherwise
        self._range_cache = range_cache_dir or (
            _DEFAULT_RANGE_CACHE if cache_dir is None else cache_dir / "range"
        )
        self._fetch = fetch or self._live_fetch
        self._today = today
        self._limiter = limiter or LIMITER
        self._sleep = sleep or _SLEEP
        self._keep_days = keep_days

    def _scrub(self, s: str) -> str:
        return s.replace(self._api_key, "***")

    def _live_fetch(self, clean_url: str) -> str:
        sep = "&" if "?" in clean_url else "?"
        try:
            import httpx  # lazy, mirroring the other clients
        except ImportError:  # pragma: no cover  # quiet: polite_get raises it
            httpx = None
        try:
            resp = polite_get(
                f"{clean_url}{sep}apiKey={self._api_key}",
                timeout=get_settings().http_timeout_s,
                pre=self._limiter.acquire,  # the ONE Massive.com budget (split reference, fund shares)
                backoff_base=RETRY_WAIT_S,  # a 429 on a per-MINUTE tier clears next minute
                backoff_cap=RETRY_WAIT_S,
                sleep=self._sleep,
            )
        except Exception as e:
            # `from None` throughout: an httpx message embeds the full URL, apiKey included
            if httpx is not None and isinstance(e, httpx.HTTPStatusError):
                code = e.response.status_code
                if code == 403 and _NOT_SERVED in _body(e.response).lower():
                    raise NotServedYet(
                        f"Massive.com had not served {_session_of(clean_url)} yet (HTTP 403: before end of "
                        "day)"
                    ) from None
                raise MassiveBarsError(
                    f"Massive.com {_what(clean_url)}: HTTP {code} for {clean_url}"
                    f"{_STATUS_HINTS.get(code, '')}"
                ) from None
            raise MassiveBarsError(
                f"Massive.com {_what(clean_url)}: {clean_url} failed: {self._scrub(str(e))}"
            ) from None
        return resp.text

    def day(self, session: date, *, allow_live: bool) -> GroupedDay:
        """One session's grouped bars, cache-first; a day with no bars is returned, not kept. Raises ``CacheMiss``
        (cache-only and not cached), ``NotServedYet`` (a status) or ``MassiveBarsError``."""
        if (got := self._cached(session, allow_live=allow_live)) is not None:
            return got
        day = self._read_day(session)
        self._keep(day, self._copy(session))
        return day

    def reread(self, session: date, *, allow_live: bool) -> GroupedDay:
        """A past session's grouped bars read once more: one request, then its own cached copy, beside the
        first read. A day with no bars is not kept. Raises as ``day`` does."""
        if (got := self._cached(session, allow_live=allow_live, reread_only=True)) is not None:
            day = got
        else:
            day = self._read_day(session)
            self._keep(day, self._copy(session, reread=True))
        day.first_read = not self._copy(session).exists()
        return day

    def _copy(self, session: date, *, reread: bool = False) -> Path:
        return self._cache_dir / f"{session.isoformat()}{'.reread' if reread else ''}.json"

    def _cached(
        self, session: date, *, allow_live: bool, reread_only: bool = False
    ) -> GroupedDay | None:
        """The one choice between a session's two copies on disk: the re-read when there is one that can be
        read, else the first read (never under ``reread_only``). ``None`` = read it live; cache-only raises
        ``CacheMiss`` instead."""
        found = False
        for path in [self._copy(session, reread=True)] + (
            [] if reread_only else [self._copy(session)]
        ):
            if not path.exists():
                continue  # quiet: the other copy, a live read or the raise below answers
            found = True
            try:
                return _from_compact(path.read_text(encoding="utf-8"), session=session)
            except (ValueError, TypeError, AttributeError):  # quiet: as above
                continue
        if allow_live:
            return None
        if found:
            raise CacheMiss(
                f"the cached Massive.com grouped day {session.isoformat()} is unreadable"
            )
        raise CacheMiss(
            f"no cached Massive.com grouped day for {session.isoformat()} (live pulls disabled)"
        )

    def _read_day(self, session: date) -> GroupedDay:
        clean = grouped_url(session)
        text = self._fetch(clean)
        try:
            day = parse_grouped(text, session=session)
        except ValueError as e:
            raise MassiveBarsError(
                f"Massive.com grouped bars: unreadable body for {clean}: {self._scrub(str(e))}"
            ) from None
        day.live = True
        return day

    def _keep(self, day: GroupedDay, path: Path) -> None:
        """Write the day's copy; one with no bars is never kept, so the next ask reads it again."""
        if not day.bars:
            return
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(_compact(day), encoding="utf-8")
        self._prune()

    def bars(self, symbol: str, start: date, end: date, *, allow_live: bool) -> RangeBars:
        """One symbol's raw bars ``start..end``, cache-first per (symbol, start, end, market day): a
        re-read the same day makes no request, the next day reads again (a ``DELAYED`` day may be revised).
        Raises ``CacheMiss`` (cache-only and not cached), ``NotServedYet`` or ``MassiveBarsError``; ``ValueError``
        for a symbol that cannot name a cache file (never a request)."""
        if not _SYMBOL.match(symbol or ""):
            raise ValueError(f"Massive.com range bars: not a symbol: {symbol!r}")
        cache = self._range_dir()
        path = cache / (
            f"{self._today().isoformat()}__{symbol}__{start.isoformat()}__{end.isoformat()}.json"
        )
        if path.exists():
            try:
                return _from_compact_range(path.read_text(encoding="utf-8"))
            except (ValueError, TypeError, AttributeError):  # quiet: read live below, or raised
                if not allow_live:
                    raise CacheMiss(
                        f"the cached Massive.com range {symbol} {start}..{end} is unreadable"
                    ) from None
        if not allow_live:
            raise CacheMiss(
                f"no cached Massive.com range for {symbol} {start}..{end} (live pulls disabled)"
            )
        clean = range_url(symbol, start, end)
        text = self._fetch(clean)
        try:
            out = parse_range(text)
        except ValueError as e:
            raise MassiveBarsError(
                f"Massive.com range bars: unreadable body for {clean}: {self._scrub(str(e))}"
            ) from None
        cache.mkdir(parents=True, exist_ok=True)
        path.write_text(_compact_range(out), encoding="utf-8")
        self._prune(cache, _RANGE_NAME)
        return out

    def _range_dir(self) -> Path:
        return self._range_cache

    def _prune(self, directory: Path | None = None, pattern: re.Pattern[str] = _CACHE_NAME) -> None:
        """Remove the cached files of days more than ``keep_days`` before today (only names ``pattern`` reads:
        a grouped day's two copies, ``<day>__<symbol>__<start>__<end>.json`` for a range)."""
        cutoff = self._today() - timedelta(days=self._keep_days)
        for p in (directory or self._cache_dir).iterdir():
            m = pattern.match(p.name)
            if m is None:
                continue  # quiet: not one of this cache's files
            try:
                if date.fromisoformat(m.group(1)) < cutoff:
                    p.unlink()
            except (ValueError, OSError):  # quiet: an old cache file stays until the next prune
                continue  # a prune never costs the read


def _body(resp: Any) -> str:
    try:
        return str(resp.text)
    except Exception:  # noqa: BLE001  # quiet: the raised error still carries the HTTP status
        return ""


def _what(clean_url: str) -> str:
    return "range bars" if RANGE_PATH + "/" in clean_url else "grouped bars"


def _session_of(clean_url: str) -> str:
    tail = clean_url.split("?", 1)[0].rsplit("/", 1)[-1]
    return tail or clean_url


def default_bar_source(**kw: Any) -> MassiveBarSource | None:
    """The configured source, or ``None`` when no ``MASSIVE_API_KEY`` is set (the off switch)."""
    key = get_settings().polygon_api_key
    if not key:
        return None
    return MassiveBarSource(api_key=key, **kw)
