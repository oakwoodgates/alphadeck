"""Every nightly fetch that is still failing: Admin's Failing fetches card, derived from the run records.

One row per company and leg, standing until a pass that tried the fetch gets it clean. A pass that did not try it
(a card skipped or whose ingest raised, a company locked or deferred) neither clears nor counts it. Display only:
never paged, never a call input. No raw error leaves here (``short_reason``). Pure.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from http import HTTPStatus
from typing import Any
from uuid import UUID

from pipeline.cron_run_log import thesis_covered
from pipeline.name_errors import FILING_INDEX_LEG
from pipeline.nightly_issues import asof_of, finished_live

# how many of the newest run records are read: the most passes a row can count
RECORDS_READ = 20
NO_STATUS = "no HTTP status; see the run record"

# an HTTP client's own wording: "Client error '404 Not Found' for url ..."
_STATUS = re.compile(r"'([1-5]\d{2}) ")

Key = tuple[str, str]  # (security id, leg)


def short_reason(error: object) -> str:
    """The HTTP status an error names ("404 Not Found"), in the standard's words, else ``NO_STATUS``."""
    m = _STATUS.search(str(error or ""))
    if m is None:
        return NO_STATUS
    code = int(m.group(1))
    try:
        return f"{code} {HTTPStatus(code).phrase}"
    except ValueError:  # quiet: a status the standard does not name still shows its number
        return f"HTTP {code}"


@dataclass(frozen=True)
class FailingFetch:
    """``passes`` counts the passes running that failed; ``at_least`` = the failure reaches the oldest record
    read, so it may be older. ``since`` and ``last_failed`` are the as-ofs of the first and last of them.
    """

    security_id: UUID
    ticker: str | None
    leg: str
    passes: int
    at_least: bool
    since: date | None
    last_failed: date | None
    reason: str


@dataclass(frozen=True)
class FailingFetches:
    """``asof``: the newest finished live pass (``None`` = none in the records read, so nothing is known).
    ``unreadable`` counts damaged rows, whose failure is in no list."""

    asof: date | None
    passes_read: int
    rows: tuple[FailingFetch, ...]
    unreadable: int = 0


@dataclass
class _Card:
    """What one pass says of one thesis: the leg families it recorded and the companies it did not try."""

    name_legs: bool
    filing_index: bool
    untried: set[str]


@dataclass
class _Pass:
    asof: date | None
    failed: dict[Key, dict] = field(default_factory=dict)
    holders: dict[Key, set[str]] = field(default_factory=dict)
    cards: dict[str, _Card | None] = field(default_factory=dict)  # None: the pass tried nothing
    unreadable: int = 0
    whole: bool = True  # false: part of the roster could not be read, so absence proves nothing


def _uuid(v: object) -> str | None:
    try:
        return str(UUID(str(v)))
    except ValueError:
        return None  # quiet: the caller counts the row as unreadable


def _untried(entry: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    for key, not_tried in (
        ("company_lock_waits", lambda r: r.get("ingested") is False),
        ("onboarding", lambda r: r.get("deferred") is True),
    ):
        rows = entry.get(key)
        out |= {
            str(r.get("security_id"))
            for r in (rows if isinstance(rows, list) else [])
            if isinstance(r, Mapping) and not_tried(r)
        }
    return out


def _read_pass(doc: Mapping[str, Any]) -> _Pass:
    out = _Pass(asof=asof_of(doc))
    theses = doc.get("theses")
    if not isinstance(theses, list):
        out.unreadable, out.whole = 1, False
        return out
    for t in theses:
        tid = _uuid(t.get("id")) if isinstance(t, Mapping) else None
        if tid is None:
            out.unreadable += 1
            out.whole = False
            continue
        families: dict[str, bool] = {}
        for key, fixed_leg in (("name_errors", None), ("filing_index_errors", FILING_INDEX_LEG)):
            rows = t.get(key)
            families[key] = isinstance(rows, list)
            if key in t and not isinstance(rows, list):
                out.unreadable += 1
            for r in rows if isinstance(rows, list) else []:
                sid = _uuid(r.get("security_id")) if isinstance(r, Mapping) else None
                leg = fixed_leg or (r.get("leg") if sid else None)
                if sid is None or not isinstance(leg, str) or not leg:
                    out.unreadable += 1
                    families[key] = (
                        False  # a damaged row may be any company's: this card proves none clean
                    )
                    continue
                out.failed.setdefault((sid, leg), dict(r))
                out.holders.setdefault((sid, leg), set()).add(tid)
        tried = thesis_covered(dict(t)) and t.get("names_ingested") != 0
        out.cards[tid] = (
            _Card(families["name_errors"], families["filing_index_errors"], _untried(t))
            if tried
            else None
        )
    return out


def _over(p: _Pass, key: Key, holders: set[str]) -> bool:
    """Did ``p``, which has no failure for ``key``, end it: a card that held the company tried it clean, or none
    of those cards was on the roster? False = ``p`` says nothing of it."""
    sid, leg = key
    listed = [p.cards[t] for t in holders if t in p.cards]
    if not listed:
        return p.whole
    return any(
        c is not None
        and sid not in c.untried
        and (c.filing_index if leg == FILING_INDEX_LEG else c.name_legs)
        for c in listed
    )


def _row(passes: list[_Pass], first: int, key: Key) -> FailingFetch | None:
    """The row for a failure last seen on ``passes[first]``; ``None`` when a newer pass ended it."""
    holders = set(passes[first].holders[key])
    if any(_over(p, key, holders) for p in passes[:first]):
        return None
    count, since, at_least = 0, None, True
    for p in passes[first:]:
        if key in p.failed:
            count += 1
            since = p.asof
            holders |= p.holders[key]
        elif _over(p, key, holders):
            at_least = False
            break
    raw = passes[first].failed[key]
    return FailingFetch(
        security_id=UUID(key[0]),
        ticker=str(raw["ticker"]) if raw.get("ticker") else None,
        leg=key[1],
        passes=count,
        at_least=at_least,
        since=since,
        last_failed=passes[first].asof,
        reason=short_reason(raw.get("error")),
    )


def failing_fetches(payloads: Iterable[Mapping[str, Any]]) -> FailingFetches:
    """The fetches still failing as of the newest finished live pass in ``payloads`` (run records, newest
    first), the longest failing first."""
    passes = [_read_pass(d) for d in finished_live(payloads)]
    last_seen: dict[Key, int] = {}
    for i, p in enumerate(passes):
        for key in p.failed:
            last_seen.setdefault(key, i)
    rows = [r for key, i in last_seen.items() if (r := _row(passes, i, key)) is not None]
    rows.sort(key=lambda r: (-r.passes, r.ticker or "", str(r.security_id), r.leg))
    return FailingFetches(
        asof=passes[0].asof if passes else None,
        passes_read=len(passes),
        rows=tuple(rows),
        unreadable=sum(p.unreadable for p in passes),
    )
