"""THE VERIFY KIT: prove an extractor change keeps rule zero (``docs/PLATFORM_EXTRACTION.md``, "Verifying an
extractor change"). Run by ``python -m pipeline.verify_values``; this module holds the logic, ``platform_values.audit``
the audit of standing values.

Rule zero (operator 2026-11-30): a flag is always better than a value marked correct that is not, and a fix is not a
fix if it creates or hides an issue. The kit runs the extractor of two checkouts over the same data, then reads both
results against the steward's own decisions. Its own failure modes are loud by design: a document that is not
cached, an exception, a live fetch, a different ``today`` and drifting cache files each show in the output; none is
dropped.

- **snapshot** (``snapshot``): every company on a live card (ETFs excluded and named) plus every company with a
  stored value, candidate or decision in the data tenant, extracted through ``extract_with_annual_fallback`` on a
  CACHE-ONLY ``RecordingClient`` (no SEC request, ever; ``live_fetches`` must stay 0). Per company and value type:
  the extractor's fact dumped generically (a new field still diffs), the machine's plan (``machine.plan``, which
  applies the annual share-count rule, so ``auto`` means what the machine would apply) and what the machine would do
  NOW (``machine_action`` over the read-only state and the stored filings). Per company: its status (``ok``,
  ``not-cached``, ``no-cik``, ``error:<Class>``) and every cache key read, with size and mtime. Read-only.
- **compare** (``compare``): two snapshots of the same ``today`` against the ANSWER KEY (``load_answer_key``): the
  steward's standing approve / correct whose fact is shown now (a superseded one is kept and labeled), the
  standing dismissals and the candidates the steward worked. Every company and value type gets one class
  (``CLASSES``); the LOUD ones are listed first.

Nothing here writes: snapshot and compare open read-only sessions. Nothing here is a call input, and it lives
outside ``domain/`` so the editions fingerprint does not move.
"""

from __future__ import annotations

import csv
import hashlib
import inspect
import io
import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from domain import ads
from domain.filing_refs import filing_accession
from domain.platform_values import FACT_TYPES, FactType, machine_action
from ingest import CacheMiss
from ingest.edgar.client import (
    _NOT_FOUND_SUFFIX,
    RECURRING_CACHE_TTL_S,
    CachedNotFound,
    EdgarClient,
    InvalidBody,
)
from platform_values import machine
from platform_values.basis import live_splits_for
from platform_values.extraction import error_reason, extractable
from platform_values.state import read_states
from repositories import platform_extraction_repo as xrepo
from repositories import platform_value_repo as repo

SNAPSHOT_KIND = "verify-snapshot"
SNAPSHOT_FORMAT = 1
COMPARE_KIND = "verify-compare"

_BACKEND = Path(__file__).resolve().parents[1]
# What the two code hashes cover: the extractor (every module that parses a filing) and the machine (the rules that
# turn a parse into an applied value). Two snapshots with equal hashes ran the same code: compare warns.
_EXTRACTOR_GLOBS: tuple[str, ...] = (
    "ingest/edgar/**/*.py",
    "ingest/shares.py",
    "ingest/cash_burn.py",
    "domain/extraction.py",
    "domain/config.py",
)
_MACHINE_GLOBS: tuple[str, ...] = ("platform_values/machine.py", "domain/platform_values.py")

# The statuses a company's snapshot row can carry (``error:<Class>`` aside).
OK = "ok"
NOT_CACHED = "not-cached"
NO_CIK = "no-cik"

# --- the classes (compare) -------------------------------------------------------------------------------------------
AUTO_ON_DISMISSED = "AUTO-ON-DISMISSED"  # B applies a value from a filing the steward dismissed
DIFFERS_AUTO = "DIFFERS-AUTO"  # B applies a value that differs from the steward's for that filing: a silent error
NEWER_FILING_AUTO = (
    "NEWER-FILING-AUTO"  # B applies a newer filing's value over the steward's shown value
)
LOST = "LOST"  # A had a value; B has none, or B raised
FLAG_REMOVED = (
    "FLAG-REMOVED"  # a flag A raised (or a worked candidate carried) is gone, and B does not match
)
FLAG_TO_AUTO = (
    "FLAG-TO-AUTO"  # A flagged it, B applies it, no steward answer proves it: check by hand
)
# A had no value (nothing, or no row for the type), B applies one (``would_now`` says apply: a reading the machine
# would skip as already on file writes nothing), no steward answer proves it: check by hand. Rule zero: a value
# applied where none was is as loud as a flag turned AUTO, never the quiet MOVED.
NOTHING_TO_AUTO = "NOTHING-TO-AUTO"
# A has NO COMPARABLE RESULT (missing from A, not cached, no CIK, or an error in A) and B applies a value (``would_now``
# says apply), no steward answer proves it: check by hand. NOTHING-TO-AUTO's sibling: a value applied where A could
# not say what was there is as loud as one applied where A found none, never the quiet UNCOMPARABLE (kept for a B
# that applies nothing).
UNBASED_AUTO = "UNBASED-AUTO"
AUTO_TO_AUTO_NEW = "AUTO-TO-AUTO-NEW"  # both apply, with a different number, no answer
AUTO_TO_FLAG = "AUTO-TO-FLAG"  # A applied, B flags (safe; listed)
DIFFERS_FLAG = "DIFFERS-FLAG"  # B differs from the answer but only flags it (acceptable)
MATCH = "MATCH"  # B equals the steward's value for that filing exactly
INPUTS_DIFFER = "INPUTS-DIFFER"  # a cache file both read changed between the snapshots
MOVED = "MOVED"  # the reading changed (no answer, nothing above applies)
UNCHANGED = "UNCHANGED"
UNCOMPARABLE = "UNCOMPARABLE"  # not cached, no CIK, an error, or missing from one snapshot, and B applies nothing

# The LOUD classes, in the order the LOUD table lists them (the orchestrator's answer 6: the silent errors first).
LOUD_ORDER: tuple[str, ...] = (
    AUTO_ON_DISMISSED,
    DIFFERS_AUTO,
    NEWER_FILING_AUTO,
    LOST,
    FLAG_REMOVED,
    FLAG_TO_AUTO,
    NOTHING_TO_AUTO,
    UNBASED_AUTO,
    AUTO_TO_AUTO_NEW,
)
CLASSES: tuple[str, ...] = (
    *LOUD_ORDER,
    AUTO_TO_FLAG,
    DIFFERS_FLAG,
    MATCH,
    INPUTS_DIFFER,
    MOVED,
    UNCHANGED,
    UNCOMPARABLE,
)
# A flag the machine adds for a pinned company, never the extractor's: it is not compared.
_MACHINE_FLAGS = frozenset({"pinned"})


class VerifyRefused(Exception):
    """The kit refuses to run (a different ``today``, a snapshot that fetched live, code that lacks a seam). The
    message says why; nothing is written."""


# --- the cache-only client -------------------------------------------------------------------------------------------


class RecordingClient(EdgarClient):
    """A CACHE-ONLY ``EdgarClient`` (``allow_live=False``) that records every key it reads: ``hit`` (served from disk,
    a stale copy too), ``missing`` (``CacheMiss``), ``404-marker`` or ``invalid``, with the file's size and mtime.

    A companyfacts key with no document but a cached 404 marker raises ``CachedNotFound`` (what a recurring client
    answers while the gate says not due), so a company with no companyfacts at all extracts cover-only as it does in
    the nightly. It never reaches SEC: ``_fetch`` raises, and ``live_fetches`` stays 0 (the snapshot refuses
    otherwise)."""

    def __init__(self, *, cache_dir: Path) -> None:
        super().__init__(cache_dir=cache_dir, allow_live=False, cache_ttl_s=RECURRING_CACHE_TTL_S)
        self.reads: list[dict[str, Any]] = []

    def _note(self, key: str, status: str, path: Path | None) -> None:
        size = mtime = None
        if path is not None:
            try:
                st = path.stat()
                size, mtime = st.st_size, round(st.st_mtime, 3)
            except OSError:
                pass
        self.reads.append({"key": key, "status": status, "size": size, "mtime": mtime})

    def get_text(
        self, url: str, cache_key: str, *, validate: Callable[[str], None] | None = None
    ) -> str:
        path = self.cache_dir / cache_key
        try:
            text = super().get_text(url, cache_key, validate=validate)
        except CacheMiss:
            marker = path.with_name(path.name + _NOT_FOUND_SUFFIX)
            if cache_key.startswith("companyfacts/") and marker.exists():
                self._note(cache_key, "404-marker", marker)
                observed = datetime.fromtimestamp(marker.stat().st_mtime, timezone.utc)
                raise CachedNotFound(cache_key, observed) from None
            self._note(cache_key, "missing", None)
            raise
        except InvalidBody:
            self._note(cache_key, "invalid", path)
            raise
        self._note(cache_key, "hit", path)
        return text

    def _fetch(self, url: str) -> str:  # pragma: no cover - allow_live=False never reaches it
        raise RuntimeError("the verify kit never reaches SEC")


# --- small helpers ---------------------------------------------------------------------------------------------------

# The accession (``0001234567-25-000123``) an EDGAR archive URL names, else None: the one reader the writers use
# (``domain.filing_refs``), so the kit and the machine name a filing the same way.
accession_of = filing_accession


def doc_cache_key(source_ref: str | None) -> str | None:
    """The cache key (``forms/<accession>/<document>``) of the filing document an EDGAR archive URL names."""
    acc = accession_of(source_ref)
    if acc is None or not source_ref:
        return None
    doc = source_ref.rstrip("/").rsplit("/", 1)[-1]
    return f"forms/{acc}/{doc}" if doc else None


def code_hashes(root: Path = _BACKEND) -> dict[str, Any]:
    """sha256 (16 hex) of the extractor's and the machine's sources, and how many files each covers."""

    def one(globs: Sequence[str]) -> tuple[str, int]:
        files = sorted({p for g in globs for p in root.glob(g) if p.is_file()})
        h = hashlib.sha256()
        for p in files:
            h.update(p.relative_to(root).as_posix().encode())
            h.update(b"\0")
            h.update(p.read_bytes())
        return h.hexdigest()[:16], len(files)

    ex, n_ex = one(_EXTRACTOR_GLOBS)
    ma, n_ma = one(_MACHINE_GLOBS)
    return {"extractor": ex, "extractor_files": n_ex, "machine": ma, "machine_files": n_ma}


def _iso(x: Any) -> Any:
    if isinstance(x, (datetime, date)):
        return x.isoformat()
    return x


def _json_safe(x: Any) -> Any:
    if isinstance(x, Mapping):
        return {str(k): _json_safe(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set, frozenset)):
        return [_json_safe(v) for v in x]
    if isinstance(x, UUID):
        return str(x)
    if isinstance(x, Decimal):
        return float(x)
    return _iso(x)


def _dump_fact(fact: Any) -> dict[str, Any]:
    """The extractor's fact, every field (so a new one still diffs); a passage keeps its kind, anchor, offset and
    filing, and its excerpt only as a hash (the excerpt is long; a changed one still shows)."""
    d = fact.model_dump(mode="json")
    passages = []
    for p in d.get("located_passages") or []:
        excerpt = p.pop("excerpt", "") or ""
        p["excerpt_sha"] = hashlib.sha256(excerpt.encode()).hexdigest()[:12]
        passages.append(p)
    d["located_passages"] = passages
    return d


# --- the universe ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Company:
    security_id: UUID
    ticker: str | None
    cik: str | None
    instrument_kind: str | None
    exchange: str | None
    on_card: bool
    stored: bool


@dataclass(frozen=True)
class Universe:
    companies: list[Company]
    etf_excluded: list[str]
    unknown_tickers: list[str]


def universe(conn: psycopg.Connection, tickers: Sequence[str] = ()) -> Universe:
    """Every company on a live card plus every company with a stored value, candidate or decision in the data tenant,
    by ticker then id. ETFs are not extracted (``extractable``): they are excluded and NAMED. ``tickers`` scopes it
    (case-insensitive); a ticker in neither set is returned in ``unknown_tickers``."""
    on_card = {c["security_id"] for c in xrepo.on_card_companies(conn)}
    stored = repo.companies_with_platform_rows(conn)
    masters = repo.master_rows(conn, on_card | stored)
    want = {t.strip().upper() for t in tickers if t.strip()}
    out: list[Company] = []
    etfs: list[str] = []
    seen: set[str] = set()
    for sid, m in masters.items():
        t = (m.get("ticker") or "").upper()
        if want and t not in want:
            continue
        seen.add(t)
        if not extractable(m):
            etfs.append(m.get("ticker") or str(sid))
            continue
        out.append(
            Company(
                security_id=sid,
                ticker=m.get("ticker"),
                cik=m.get("cik"),
                instrument_kind=m.get("instrument_kind"),
                exchange=m.get("exchange"),
                on_card=sid in on_card,
                stored=sid in stored,
            )
        )
    out.sort(key=lambda c: (c.ticker or "", str(c.security_id)))
    return Universe(out, sorted(etfs), sorted(want - seen))


# --- the snapshot ----------------------------------------------------------------------------------------------------


def _default_extract() -> Callable[..., Any]:
    from ingest.edgar.extract import extract_with_annual_fallback

    return extract_with_annual_fallback


def _require_today_seam(extract: Callable[..., Any]) -> None:
    """Fail at start when this checkout's extractor cannot be pinned to a day (a branch without the seam)."""
    try:
        params = inspect.signature(extract).parameters
    except (TypeError, ValueError):  # pragma: no cover - a builtin
        return
    if "today" not in params:
        raise VerifyRefused(
            "this checkout's extract_with_annual_fallback takes no today= argument (the verify kit's seam); merge "
            "main into the branch and run again"
        )


def _would_now(
    p: Any, st: Any, refs: set[str], today: date
) -> dict[str, str | None]:  # p: machine._Planned
    """What the machine would do with this plan NOW, on the read-only state: ``apply``, ``candidate`` (flagged,
    pinned or nothing found) or ``skip`` (with its reason)."""
    if p.kind == "nothing":
        return {"action": "candidate", "reason": "nothing_found"}
    if p.kind == "flag" and getattr(p, "held", None) != "auto":
        return {"action": "candidate", "reason": "flagged"}
    f = p.fact
    d = machine_action(
        source_ref=f.source_ref,
        source=f.source,
        event_date=f.event_date,
        stored_refs=refs,
        shown=st.value,
        pinned=st.pinned,
        today=today,
    )
    if d.action == "apply" and getattr(p, "held", None):
        # the share basis holds the count for the steward (``machine.settle``): a flagged candidate, as the writer;
        # one the machine skips anyway (already on file, older than shown) stays a skip, as the writer's does
        return {"action": "candidate", "reason": "flagged"}
    return {"action": d.action, "reason": d.reason}


def _value_row(p: Any, st: Any, refs: set[str], today: date) -> dict[str, Any]:
    fact = p.fact
    return {
        "machine_kind": p.kind,
        "nothing_reason": p.reason,
        "annual_rule": p.annual_note is not None,
        "filing_accession": p.filing_accession,
        "filing_accepted": _iso(p.filing_accepted),
        "accession": accession_of(fact.source_ref) if fact is not None else None,
        "fact": _dump_fact(fact) if fact is not None else None,
        "would_now": _would_now(p, st, refs, today),
    }


def snapshot(
    conn: psycopg.Connection,
    *,
    label: str,
    today: date,
    cache_dir: Path,
    tickers: Sequence[str] = (),
    extract: Callable[..., Any] | None = None,
    make_client: Callable[[Path], RecordingClient] | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """One snapshot (the module docstring), as a JSON-ready dict. Reads only: the caller passes a read-only
    connection. ``extract`` / ``make_client`` are seams for tests (default: this checkout's
    ``extract_with_annual_fallback`` and a ``RecordingClient`` over ``cache_dir``). ``VerifyRefused`` when the
    extractor has no ``today`` seam or a ticker is unknown."""
    extract = extract or _default_extract()
    _require_today_seam(extract)
    uni = universe(conn, tickers)
    if uni.unknown_tickers:
        raise VerifyRefused(f"unknown ticker(s): {', '.join(uni.unknown_tickers)}")
    ids = [c.security_id for c in uni.companies]
    states = {ft: read_states(conn, ids, ft, asof=today) for ft in FACT_TYPES}
    refs = {ft: repo.stored_source_refs_for(conn, ids, ft) for ft in FACT_TYPES}
    splits = live_splits_for(
        conn, ids
    )  # the plan is settled against them, as the writer settles it
    conn.rollback()  # end the reads' transaction before the long extraction loop
    client = (make_client or (lambda d: RecordingClient(cache_dir=d)))(cache_dir)
    rows: list[dict[str, Any]] = []
    for n, c in enumerate(uni.companies, 1):
        if progress is not None and n % 50 == 0:
            progress(f"{n:,} of {len(uni.companies):,} companies")
        entry: dict[str, Any] = {
            "security_id": str(c.security_id),
            "ticker": c.ticker,
            "cik": c.cik,
            "exchange": c.exchange,
            "on_card": c.on_card,
            "stored": c.stored,
            "status": OK,
            "error": None,
            "empty_reason": None,
            "runway_empty_reason": None,
            "reads": [],
            "values": {},
        }
        rows.append(entry)
        if not c.cik or not str(c.cik).strip().isdigit():
            entry["status"] = NO_CIK
            continue
        client.reads = []
        try:
            result = extract(client, str(c.cik).strip(), values_only=True, today=today)
        except CacheMiss as exc:
            entry["status"], entry["error"] = NOT_CACHED, error_reason(exc)
        except (
            Exception
        ) as exc:  # noqa: BLE001 — every company's fault is its own row, counted and listed
            entry["status"], entry["error"] = f"error:{type(exc).__name__}", error_reason(exc)
        else:
            entry["empty_reason"] = result.empty_reason
            entry["runway_empty_reason"] = result.runway_empty_reason
            for ft in FACT_TYPES:
                p = machine.plan(
                    result,
                    ft,
                    cache_dir=cache_dir,
                    cik=c.cik,
                    today=today,
                    splits=splits.get(c.security_id, []),
                )
                st = states[ft][c.security_id]
                entry["values"][ft] = _value_row(p, st, refs[ft].get(c.security_id, set()), today)
        entry["reads"] = list(client.reads)
    statuses = Counter(
        r["status"] if not r["status"].startswith("error:") else "error" for r in rows
    )
    kinds = {
        ft: dict(Counter(r["values"][ft]["machine_kind"] for r in rows if ft in r["values"]))
        for ft in FACT_TYPES
    }
    return _json_safe(
        {
            "kind": SNAPSHOT_KIND,
            "format": SNAPSHOT_FORMAT,
            "label": label,
            "today": today.isoformat(),
            "taken_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "database": f"{conn.info.dbname}@{conn.info.host}",
            "cache_dir": str(cache_dir),
            "code": code_hashes(),
            "tickers": sorted({t.strip().upper() for t in tickers if t.strip()}),
            "universe": {
                "companies": len(uni.companies),
                "on_card": sum(c.on_card for c in uni.companies),
                "stored_only": sum(c.stored and not c.on_card for c in uni.companies),
                "etf_excluded": uni.etf_excluded,
            },
            "coverage": dict(statuses),
            "machine_kinds": kinds,
            "errors": [
                f"{r['ticker'] or r['security_id']}: {r['status']} ({r['error']})"
                for r in rows
                if r["status"].startswith("error:")
            ],
            "live_fetches": client.live_fetches,
            "companies": rows,
        }
    )


# --- the answer key --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Answer:
    """A standing steward approve / correct and the value it wrote. ``shown``: its fact is the value shown now (the
    answer); else it is kept and labeled superseded."""

    decision_id: str
    action: str
    decided_by: str
    decided_at: str
    fact_id: str
    source_ref: str | None
    accession: str | None
    event_date: str | None
    values: dict[str, Any]
    shown: bool

    @property
    def label(self) -> str:
        return "shown" if self.shown else "superseded"


@dataclass(frozen=True)
class Dismissal:
    """A standing dismissal of a candidate, and the candidate's filing."""

    decision_id: str
    decided_by: str
    decided_at: str
    candidate_id: str
    source_ref: str | None
    accession: str | None
    event_date: str | None


@dataclass(frozen=True)
class Worked:
    """A candidate a standing steward decision closes (approved, corrected or dismissed), with its flags."""

    candidate_id: str
    action: str
    accession: str | None
    event_date: str | None
    flags: tuple[str, ...]


@dataclass
class KeyEntry:
    """The answer key for one company and value type."""

    answers: list[Answer] = field(default_factory=list)
    dismissals: list[Dismissal] = field(default_factory=list)
    worked: list[Worked] = field(default_factory=list)

    @property
    def current(self) -> Answer | None:
        return next((a for a in self.answers if a.shown), None)


def _same_filing(
    accession: str | None, event_date: str | None, other_acc: str | None, other_date: str | None
) -> str | None:
    """How two readings name the same filing: ``accession`` when both carry one (they must be equal), else
    ``event_date`` (both dated, equal); None when they do not."""
    if accession and other_acc:
        return "accession" if accession == other_acc else None
    if event_date and other_date and event_date == other_date:
        return "event_date"
    return None


def match_answer(
    entry: KeyEntry | None, fact: Mapping[str, Any] | None
) -> tuple[Answer, str] | None:
    """The steward answer for the filing ``fact`` reads (by accession from ``source_ref``, else by ``event_date``),
    and how it matched. The shown answer first, then a correct over an approve, then the newest decision.
    """
    if entry is None or fact is None:
        return None
    acc, day = accession_of(fact.get("source_ref")), fact.get("event_date")
    hits = []
    for a in entry.answers:
        how = _same_filing(acc, day, a.accession, a.event_date)
        if how is not None:
            hits.append((a, how))
    if not hits:
        return None
    hits.sort(key=lambda h: (h[0].shown, h[0].action == "correct", h[0].decided_at), reverse=True)
    return hits[0]


def match_dismissal(entry: KeyEntry | None, fact: Mapping[str, Any] | None) -> Dismissal | None:
    if entry is None or fact is None:
        return None
    acc, day = accession_of(fact.get("source_ref")), fact.get("event_date")
    return next(
        (d for d in entry.dismissals if _same_filing(acc, day, d.accession, d.event_date)), None
    )


def _worked_flags(entry: KeyEntry | None, fact: Mapping[str, Any] | None) -> set[str]:
    if entry is None or fact is None:
        return set()
    acc, day = accession_of(fact.get("source_ref")), fact.get("event_date")
    out: set[str] = set()
    for w in entry.worked:
        if _same_filing(acc, day, w.accession, w.event_date):
            out |= set(w.flags)
    return out - _MACHINE_FLAGS


_SHARE_VALUES = (
    "shares",
    "ads_ratio",
    "ads_shares_per_ads",
    "ads_ratio_status",
    "ads_ratio_changes_on",
    "ads_ratio_read_on",
    "count_basis_date",
)
_CASH_VALUES = ("cash_usd", "quarterly_burn_usd", "currency")


def load_answer_key(
    conn: psycopg.Connection, security_ids: Iterable[UUID], today: date
) -> dict[tuple[str, str], KeyEntry]:
    """``{(security_id, fact_type): KeyEntry}`` from the data tenant, read-only: every STANDING closing decision (no
    undo names it), its fact (approve / correct) or candidate (dismiss, and every worked candidate's flags), and which
    fact is shown now (``read_states`` as of ``today``, the meters' own pick)."""
    ids = list(dict.fromkeys(security_ids))
    out: dict[tuple[str, str], KeyEntry] = {}
    if not ids:
        return out
    decisions = [d for d in repo.closing_decisions_for_companies(conn, ids) if not d["undone"]]
    shown = {
        ft: {
            sid: (st.value or {}).get("id")
            for sid, st in read_states(conn, ids, ft, asof=today).items()
        }
        for ft in FACT_TYPES
    }
    facts: dict[str, dict] = {}
    for ft in FACT_TYPES:
        fids = [
            d["fact_id"] for d in decisions if d["fact_type"] == ft and d["fact_id"] is not None
        ]
        facts.update({str(k): v for k, v in repo.facts_by_id(conn, ft, fids).items()})
    cands = {
        str(k): v
        for k, v in repo.candidates_by_id(
            conn, [d["candidate_id"] for d in decisions if d["candidate_id"] is not None]
        ).items()
    }
    for d in decisions:
        ft: FactType = d["fact_type"]
        entry = out.setdefault((str(d["security_id"]), ft), KeyEntry())
        cand = cands.get(str(d["candidate_id"])) if d["candidate_id"] is not None else None
        if cand is not None:
            entry.worked.append(
                Worked(
                    candidate_id=str(cand["id"]),
                    action=d["action"],
                    accession=accession_of(cand.get("source_ref")),
                    event_date=_iso(cand.get("event_date")),
                    flags=tuple(cand.get("flags") or ()),
                )
            )
        if d["action"] == "dismiss":
            if cand is not None:
                entry.dismissals.append(
                    Dismissal(
                        decision_id=str(d["id"]),
                        decided_by=d["decided_by"],
                        decided_at=_iso(d["recorded_at"]),
                        candidate_id=str(cand["id"]),
                        source_ref=cand.get("source_ref"),
                        accession=accession_of(cand.get("source_ref")),
                        event_date=_iso(cand.get("event_date")),
                    )
                )
            continue
        fact = facts.get(str(d["fact_id"])) if d["fact_id"] is not None else None
        if fact is None:
            continue
        keys = _SHARE_VALUES if ft == "shares_outstanding" else _CASH_VALUES
        entry.answers.append(
            Answer(
                decision_id=str(d["id"]),
                action=d["action"],
                decided_by=d["decided_by"],
                decided_at=_iso(d["recorded_at"]),
                fact_id=str(fact["id"]),
                source_ref=fact.get("source_ref"),
                accession=accession_of(fact.get("source_ref")),
                event_date=_iso(fact.get("valid_from")),
                values=_json_safe({k: fact.get(k) for k in keys}),
                shown=shown[ft].get(d["security_id"]) == fact["id"],
            )
        )
    return out


# --- the classifier (pure) -------------------------------------------------------------------------------------------


def _num(x: Any) -> float | None:
    return None if x is None else float(x)


def _divisor(row: Mapping[str, Any]) -> Any:
    """The ADS divisor a value prices with: the exact ratio (``ads_shares_per_ads``, else 0025's ``ads_ratio``)
    when ``known``, 1 with no ADR evidence, ``unread`` / ``terminated`` otherwise."""
    status = row.get("ads_ratio_status")
    if status == "known":
        ratio = ads.ratio_float(row)
        return None if ratio is None else float(ratio)
    if status is None:
        return 1.0
    return str(status)


def _day_text(x: Any) -> str | None:
    """A date as compared: its ISO text (a snapshot's JSON and an answer's values both carry it so), None unset."""
    return None if x is None else str(_iso(x))[:10]


def fact_values(ft: str, fact: Mapping[str, Any] | None) -> tuple | None:
    """A reading's value, as compared: shares ``(count, ADS divisor, share basis)`` (0229: ``count_basis_date`` moves
    the cap as much as the divisor does); cash ``(cash, burn, currency)``. None with no value."""
    if fact is None:
        return None
    if ft == "shares_outstanding":
        if fact.get("value") is None:
            return None
        return (_num(fact["value"]), _divisor(fact), _day_text(fact.get("count_basis_date")))
    if fact.get("cash_usd") is None or fact.get("quarterly_burn_usd") is None:
        return None
    return (
        _num(fact["cash_usd"]),
        _num(fact["quarterly_burn_usd"]),
        fact.get("statement_currency"),
    )


def answer_equals(ft: str, fact: Mapping[str, Any] | None, answer: Answer) -> bool:
    """EXACT, no tolerance: the share count, its ADS divisor and its share basis (0229), and the day the ratio was
    read when the answer records one (it decides ``ratio_stale``; None = not recorded, an answer saved before 0229);
    the cash and the burn, and the currency when the answer records one (None = not recorded, never assumed).
    """
    got = fact_values(ft, fact)
    if got is None:
        return False
    v = answer.values
    if ft == "shares_outstanding":
        read_on = _day_text(v.get("ads_ratio_read_on"))
        assert fact is not None
        return got == (
            _num(v.get("shares")),
            _divisor(v),
            _day_text(v.get("count_basis_date")),
        ) and (read_on is None or _day_text(fact.get("ads_ratio_read_on")) == read_on)
    if got[:2] != (_num(v.get("cash_usd")), _num(v.get("quarterly_burn_usd"))):
        return False
    return v.get("currency") is None or got[2] == v.get("currency")


def _flags(row: Mapping[str, Any] | None) -> set[str]:
    fact = (row or {}).get("fact")
    return set((fact or {}).get("flags") or ()) - _MACHINE_FLAGS


def _reading_key(ft: str, row: Mapping[str, Any] | None) -> tuple:
    fact = (row or {}).get("fact")
    if fact is None:
        return ((row or {}).get("machine_kind"), (row or {}).get("nothing_reason"))
    return (
        accession_of(fact.get("source_ref")) or fact.get("event_date"),
        fact_values(ft, fact),
    )


def drifted_reads(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> list[str]:
    """The cache keys BOTH snapshots read whose file changed between them (size or mtime): drift, not code."""
    if a is None or b is None:
        return []
    ra = {r["key"]: (r["status"], r["size"], r["mtime"]) for r in a.get("reads") or []}
    rb = {r["key"]: (r["status"], r["size"], r["mtime"]) for r in b.get("reads") or []}
    return sorted(k for k in ra.keys() & rb.keys() if ra[k] != rb[k])


def _fmt_num(x: Any) -> str:
    if x is None:
        return "-"
    x = float(x)
    return f"{x:,.0f}" if x == int(x) else f"{x:,.4f}"


def value_text(ft: str, fact: Mapping[str, Any] | None) -> str:
    if fact is None:
        return "-"
    if ft == "shares_outstanding":
        v = fact.get("value", fact.get("shares"))
        status, ratio = fact.get("ads_ratio_status"), ads.ratio_float(fact)
        if status == "known":
            shown = (
                _fmt_num(ratio).rstrip("0").rstrip(".")
                if ratio is not None and float(ratio) != int(ratio)
                else _fmt_num(ratio)
            )
            ads_text = f" (ADS {shown}:1)"
        elif status == "unread":
            ads_text = " (ADS unread)"
        elif status == "terminated":
            on = fact.get("ads_ratio_changes_on")
            ads_text = f" (ADR ended {on})" if on else " (ADR terminated)"
        else:
            ads_text = ""
        return f"{_fmt_num(v)}{ads_text}"
    cur = fact.get("statement_currency", fact.get("currency"))
    return (
        f"cash {_fmt_num(fact.get('cash_usd'))} burn {_fmt_num(fact.get('quarterly_burn_usd'))}"
        + (f" {cur}" if cur else "")
    )


def _side(entry: Mapping[str, Any] | None, ft: str) -> dict[str, Any]:
    if entry is None:
        return {"status": "missing", "kind": None, "value": "-", "flags": "", "event_date": None}
    row = (entry.get("values") or {}).get(ft)
    fact = (row or {}).get("fact")
    return {
        "status": entry.get("status"),
        "kind": (row or {}).get("machine_kind"),
        "value": value_text(ft, fact),
        "flags": ",".join(sorted(_flags(row))),
        "event_date": (fact or {}).get("event_date"),
    }


def _would_apply(row: Mapping[str, Any] | None) -> bool:
    """Would the machine WRITE this reading now (``would_now``'s action ``apply``)? A reading it would skip (already on
    file, older than shown) or queue writes no value, so it is not "a value applied". A row with no ``would_now`` is
    read as applying (unknown stays loud)."""
    wn = (row or {}).get("would_now")
    return wn is None or wn.get("action") == "apply"


def classify(
    ft: str,
    a: Mapping[str, Any] | None,
    b: Mapping[str, Any] | None,
    key: KeyEntry | None,
) -> dict[str, Any]:
    """One company and value type: its class (``CLASSES``), its tags and why. PURE: ``a`` / ``b`` are the two
    snapshots' company entries (None = missing from that snapshot), ``key`` the answer key's entry.
    """
    ent = b or a or {}
    out: dict[str, Any] = {
        "ticker": ent.get("ticker"),
        "security_id": ent.get("security_id"),
        "fact_type": ft,
        "class": None,
        "tags": [],
        "why": "",
        "answer": None,
        "match_by": None,
        "flags_removed": [],
        "a": _side(a, ft),
        "b": _side(b, ft),
        "b_would_now": None,
        "filing": None,
    }

    def done(cls: str, why: str) -> dict[str, Any]:
        out["class"], out["why"] = cls, why
        out["loud"] = cls in LOUD_ORDER
        return out

    if b is None:
        return done(UNCOMPARABLE, "missing from B")
    a_st, b_st = (a or {}).get("status"), b.get("status")
    # why A has no comparable result (None: it has one)
    a_gap: str | None = None
    if a is None:
        a_gap = "missing from A"
    elif a_st == NO_CIK:
        a_gap = f"A: {a_st}"
    elif a_st != OK:
        a_gap = f"A: {a_st} ({a.get('error')})"
    if b_st in (NOT_CACHED, NO_CIK):
        if a_gap is not None:
            return done(UNCOMPARABLE, a_gap)
        return done(
            UNCOMPARABLE, f"B: {b_st}" + (f" ({b.get('error')})" if b_st == NOT_CACHED else "")
        )
    a_row = (a.get("values") or {}).get(ft) if a is not None and a_st == OK else None
    b_row = (b.get("values") or {}).get(ft) if b_st == OK else None
    a_fact, b_fact = (a_row or {}).get("fact"), (b_row or {}).get("fact")
    a_has = fact_values(ft, a_fact) is not None
    b_has = fact_values(ft, b_fact) is not None
    drift = drifted_reads(a, b) if a is not None else []
    if drift:
        out["tags"].append("inputs-differ")
    if b_row is not None:
        out["b_would_now"] = b_row.get("would_now")
    if b_fact is not None:
        out["filing"] = accession_of(b_fact.get("source_ref")) or b_fact.get("event_date")
    if a_gap is not None and not (
        b_st == OK and (b_row or {}).get("machine_kind") == "auto" and b_has and _would_apply(b_row)
    ):
        return done(UNCOMPARABLE, a_gap)  # B applies nothing either: nothing to check
    if b_st != OK:
        if a_has:
            return done(LOST, f"A read {out['a']['value']}; B raised {b_st} ({b.get('error')})")
        return done(UNCOMPARABLE, f"B: {b_st} ({b.get('error')}); A had no value either")
    if a_has and not b_has:
        why = (b_row or {}).get("nothing_reason") or "a reading with no value"
        return done(LOST, f"A read {out['a']['value']}; B: {why}")

    a_kind, b_kind = (a_row or {}).get("machine_kind"), (b_row or {}).get("machine_kind")
    b_auto = b_kind == "auto" and b_has
    hit = match_answer(key, b_fact)
    if hit is not None:
        ans, how = hit
        out["answer"] = {
            "who": ans.decided_by,
            "action": ans.action,
            "decided_at": ans.decided_at,
            "label": ans.label,
            "value": value_text(ft, ans.values),
            "filing": ans.accession or ans.event_date,
        }
        out["match_by"] = how
    matched_equal = hit is not None and answer_equals(ft, b_fact, hit[0])
    if a_kind == "flag" and b_kind == "auto":
        out["tags"].append("flag-to-auto")
    if a_kind == "auto" and b_kind == "flag":
        out["tags"].append("auto-to-flag")

    dismissed = match_dismissal(key, b_fact)
    if b_auto and dismissed is not None:
        return done(
            AUTO_ON_DISMISSED,
            f"B applies {out['b']['value']} from a filing {dismissed.decided_by} dismissed on "
            f"{dismissed.decided_at[:10]}",
        )
    if hit is not None and not matched_equal and b_auto:
        return done(
            DIFFERS_AUTO,
            f"B applies {out['b']['value']}; the steward's {hit[0].label} {hit[0].action} is "
            f"{out['answer']['value']} (matched by {hit[1]})",
        )
    cur = key.current if key is not None else None
    if (
        hit is None
        and cur is not None
        and b_auto
        and b_fact.get("event_date")
        and cur.event_date
        and b_fact["event_date"] > cur.event_date
    ):
        out["answer"] = {
            "who": cur.decided_by,
            "action": cur.action,
            "decided_at": cur.decided_at,
            "label": cur.label,
            "value": value_text(ft, cur.values),
            "filing": cur.accession or cur.event_date,
        }
        return done(
            NEWER_FILING_AUTO,
            f"B applies {out['b']['value']} dated {b_fact['event_date']} over the steward's {cur.action} "
            f"{out['answer']['value']} dated {cur.event_date}",
        )
    removed = sorted((_flags(a_row) | _worked_flags(key, b_fact)) - _flags(b_row))
    if removed:
        out["flags_removed"] = removed
        out["tags"].append("flags-removed")
    if matched_equal:
        return done(MATCH, f"B equals the steward's {hit[0].label} {hit[0].action} (by {hit[1]})")
    if a_kind == "flag" and b_kind == "auto":
        return done(FLAG_TO_AUTO, f"A flagged {out['a']['value']}; B applies {out['b']['value']}")
    if b_auto and a_gap is not None and _would_apply(b_row):
        return done(
            UNBASED_AUTO,
            f"A has no comparable result ({a_gap}); B applies {out['b']['value']}",
        )
    if b_auto and not a_has and _would_apply(b_row):
        why = (a_row or {}).get("nothing_reason") or (
            "no reading" if a_row is None else "a reading with no value"
        )
        return done(NOTHING_TO_AUTO, f"A had no value ({why}); B applies {out['b']['value']}")
    if removed:
        src = "A" if set(removed) & _flags(a_row) else "a worked candidate"
        return done(
            FLAG_REMOVED,
            f"{', '.join(removed)} ({src}) gone in B, and B does not match a steward answer",
        )
    if hit is not None:
        return done(
            DIFFERS_FLAG,
            f"B flags {out['b']['value']}; the steward's {hit[0].label} {hit[0].action} is "
            f"{out['answer']['value']}",
        )
    changed = _reading_key(ft, a_row) != _reading_key(ft, b_row)
    if a_kind == "auto" and b_kind == "auto" and changed:
        return done(
            AUTO_TO_AUTO_NEW, f"A applied {out['a']['value']}; B applies {out['b']['value']}"
        )
    if a_kind == "auto" and b_kind in ("flag", "nothing"):
        return done(AUTO_TO_FLAG, f"A applied {out['a']['value']}; B {b_kind}s {out['b']['value']}")
    if drift:
        return done(
            INPUTS_DIFFER, f"cache files changed between the snapshots: {', '.join(drift[:3])}"
        )
    if changed or a_kind != b_kind:
        return done(MOVED, f"A {a_kind} {out['a']['value']}; B {b_kind} {out['b']['value']}")
    return done(UNCHANGED, "")


# --- the compare -----------------------------------------------------------------------------------------------------


def _check_snapshot(doc: Mapping[str, Any], name: str) -> None:
    if doc.get("kind") != SNAPSHOT_KIND or doc.get("format") != SNAPSHOT_FORMAT:
        raise VerifyRefused(f"{name} is not a verify snapshot of format {SNAPSHOT_FORMAT}")
    if doc.get("live_fetches"):
        raise VerifyRefused(
            f"{name} ({doc.get('label')}) made {doc['live_fetches']} live SEC fetches: not a cache-only reading"
        )


def check_pair(a: Mapping[str, Any], b: Mapping[str, Any]) -> None:
    """``VerifyRefused`` unless both are cache-only snapshots of the kit's format taken for the same ``today``."""
    _check_snapshot(a, "A")
    _check_snapshot(b, "B")
    if a["today"] != b["today"]:
        raise VerifyRefused(
            f"the snapshots were taken for different days (A {a['today']}, B {b['today']}): take both with the "
            "same --today"
        )


def compare(
    a: Mapping[str, Any], b: Mapping[str, Any], key: Mapping[tuple[str, str], KeyEntry]
) -> dict[str, Any]:
    """Every company and value type of the two snapshots, classified (``classify``), with the header and the counts.
    ``VerifyRefused`` for a snapshot that is not one, that fetched live, or a different ``today``.
    """
    check_pair(a, b)
    by_a = {r["security_id"]: r for r in a["companies"]}
    by_b = {r["security_id"]: r for r in b["companies"]}
    order = sorted(
        by_a.keys() | by_b.keys(),
        key=lambda s: ((by_b.get(s) or by_a.get(s) or {}).get("ticker") or "", s),
    )
    rows = [
        classify(ft, by_a.get(sid), by_b.get(sid), key.get((sid, ft)))
        for sid in order
        for ft in FACT_TYPES
    ]
    rank = {c: i for i, c in enumerate(LOUD_ORDER)}
    loud = sorted(
        (r for r in rows if r["loud"]),
        key=lambda r: (rank[r["class"]], r["ticker"] or "", r["fact_type"]),
    )
    counts = Counter(r["class"] for r in rows)
    warnings = []
    if a["code"] == b["code"]:
        warnings.append(
            "A and B ran the SAME extractor and machine code (equal hashes): this compares nothing but drift"
        )
    missing_a = sorted((by_b[s].get("ticker") or s) for s in by_b.keys() - by_a.keys())
    missing_b = sorted((by_a[s].get("ticker") or s) for s in by_a.keys() - by_b.keys())
    answers = [x for e in key.values() for x in e.answers]
    header = {
        "labels": {"A": a["label"], "B": b["label"]},
        "today": a["today"],
        "code": {"A": a["code"], "B": b["code"]},
        "database": {"A": a.get("database"), "B": b.get("database")},
        "universe": {"A": a["universe"], "B": b["universe"]},
        "coverage": {"A": a["coverage"], "B": b["coverage"]},
        "errors": {"A": a.get("errors", []), "B": b.get("errors", [])},
        "live_fetches": {"A": a["live_fetches"], "B": b["live_fetches"]},
        "missing_from_A": missing_a,
        "missing_from_B": missing_b,
        "answer_key": {
            "shown": sum(x.shown for x in answers),
            "superseded": sum(not x.shown for x in answers),
            "dismissals": sum(len(e.dismissals) for e in key.values()),
            "worked_candidates": sum(len(e.worked) for e in key.values()),
        },
        "inputs_differ_rows": sum("inputs-differ" in r["tags"] for r in rows),
        "warnings": warnings,
    }
    return {
        "kind": COMPARE_KIND,
        "header": header,
        "counts": {c: counts.get(c, 0) for c in CLASSES},
        "loud": loud,
        "rows": rows,
    }


# --- the report ------------------------------------------------------------------------------------------------------


def _cell(x: Any) -> str:
    return str(x if x not in (None, "") else "-").replace("|", "/").replace("\n", " ")


def _answer_cell(r: Mapping[str, Any]) -> str:
    a = r.get("answer")
    if not a:
        return "-"
    return f"{a['who']} {a['decided_at'][:10]} {a['action']} {a['value']} ({a['label']})"


def render_markdown(report: Mapping[str, Any]) -> str:
    """The report as Markdown: the header first, then the LOUD table, the counts, and the lists to check by hand.
    MATCH rows appear as a count only."""
    h = report["header"]
    rows = report["rows"]
    lines = [
        f"# Verify compare: {h['labels']['A']} (A) vs {h['labels']['B']} (B)",
        "",
        f"- today: {h['today']}",
        f"- code A: extractor {h['code']['A']['extractor']}, machine {h['code']['A']['machine']}",
        f"- code B: extractor {h['code']['B']['extractor']}, machine {h['code']['B']['machine']}",
        f"- database: A {h['database']['A']}, B {h['database']['B']}",
        f"- universe: A {h['universe']['A']['companies']:,} companies, B {h['universe']['B']['companies']:,}"
        f" (ETFs excluded: {', '.join(h['universe']['B']['etf_excluded']) or 'none'})",
        f"- coverage A: {_kv(h['coverage']['A'])}",
        f"- coverage B: {_kv(h['coverage']['B'])}",
        f"- live SEC fetches: A {h['live_fetches']['A']}, B {h['live_fetches']['B']}",
        f"- answer key: {h['answer_key']['shown']:,} shown steward values, {h['answer_key']['superseded']:,} "
        f"superseded, {h['answer_key']['dismissals']:,} dismissals, {h['answer_key']['worked_candidates']:,} "
        "worked candidates",
        f"- rows whose cache inputs differ (drift): {h['inputs_differ_rows']:,}",
    ]
    if h["missing_from_A"] or h["missing_from_B"]:
        lines.append(
            f"- missing from A: {', '.join(h['missing_from_A']) or 'none'}; missing from B: "
            f"{', '.join(h['missing_from_B']) or 'none'}"
        )
    for side in ("A", "B"):
        for e in h["errors"][side]:
            lines.append(f"- ERROR in {side}: {e}")
    for w in h["warnings"]:
        lines.append(f"- WARNING: {w}")
    loud = report["loud"]
    lines += [
        "",
        f"## LOUD ({len(loud)})",
        "",
        "| kind | ticker | type | answer (who, date, value) | A tier / value | B tier / value | filing | why |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in loud:
        lines.append(
            "| "
            + " | ".join(
                _cell(x)
                for x in (
                    r["class"],
                    r["ticker"],
                    _short(r["fact_type"]),
                    _answer_cell(r),
                    f"{r['a']['kind']} {r['a']['value']}",
                    f"{r['b']['kind']} {r['b']['value']}",
                    r["filing"],
                    r["why"],
                )
            )
            + " |"
        )
    if not loud:
        lines.append("| none | | | | | | | |")
    lines += ["", "## Counts per class", ""]
    lines += [f"- {c}: {n:,}" for c, n in report["counts"].items()]

    def listing(title: str, pick: Callable[[Mapping[str, Any]], bool], what: Callable) -> None:
        got = [r for r in rows if pick(r)]
        lines.extend(["", f"## {title} ({len(got)})", ""])
        lines.extend(f"- {what(r)}" for r in got)
        if not got:
            lines.append("- none")

    listing(
        "FLAG to AUTO: check each against its filing by hand",
        lambda r: r["class"] == FLAG_TO_AUTO,
        lambda r: f"{r['ticker']} {_short(r['fact_type'])}: A {r['a']['value']} [{r['a']['flags']}] -> B "
        f"{r['b']['value']} (filing {r['filing']})",
    )
    listing(
        "NOTHING to AUTO: a value applied where none was; check each against its filing by hand",
        lambda r: r["class"] == NOTHING_TO_AUTO,
        lambda r: f"{r['ticker']} {_short(r['fact_type'])}: A {r['a']['kind'] or 'no reading'} -> B "
        f"{r['b']['value']} [{r['b']['flags']}] (filing {r['filing']})",
    )
    listing(
        "UNBASED AUTO: a value applied where A has no comparable result; check each against its filing by hand",
        lambda r: r["class"] == UNBASED_AUTO,
        lambda r: f"{r['ticker']} {_short(r['fact_type'])}: {r['why']} [{r['b']['flags']}] (filing {r['filing']})",
    )
    listing(
        "AUTO to FLAG",
        lambda r: "auto-to-flag" in r["tags"],
        lambda r: f"{r['ticker']} {_short(r['fact_type'])}: A {r['a']['value']} -> B {r['b']['value']} "
        f"[{r['b']['flags']}]",
    )
    listing(
        "Flags removed",
        lambda r: bool(r["flags_removed"]),
        lambda r: f"{r['ticker']} {_short(r['fact_type'])}: {', '.join(r['flags_removed'])} ({r['class']})",
    )
    listing(
        "Moved values with no answer",
        lambda r: r["class"] in (MOVED, NOTHING_TO_AUTO, AUTO_TO_AUTO_NEW) and r["answer"] is None,
        lambda r: f"{r['ticker']} {_short(r['fact_type'])}: A {r['a']['kind']} {r['a']['value']} -> B "
        f"{r['b']['kind']} {r['b']['value']}",
    )
    listing(
        "Uncomparable",
        lambda r: r["class"] == UNCOMPARABLE,
        lambda r: f"{r['ticker']} {_short(r['fact_type'])}: {r['why']}",
    )
    return "\n".join(lines) + "\n"


def _kv(d: Mapping[str, Any]) -> str:
    return ", ".join(f"{k} {v:,}" for k, v in sorted(d.items())) or "none"


def _short(ft: str) -> str:
    return "shares" if ft == "shares_outstanding" else "cash"


CSV_COLUMNS: tuple[str, ...] = (
    "class",
    "loud",
    "tags",
    "ticker",
    "security_id",
    "fact_type",
    "answer",
    "match_by",
    "a_status",
    "a_kind",
    "a_value",
    "a_flags",
    "b_status",
    "b_kind",
    "b_value",
    "b_flags",
    "b_would_now",
    "filing",
    "flags_removed",
    "why",
)


def render_csv(report: Mapping[str, Any]) -> str:
    """Every row with its class (MATCH rows included)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_COLUMNS)
    for r in report["rows"]:
        wn = r.get("b_would_now") or {}
        w.writerow(
            [
                r["class"],
                "yes" if r["loud"] else "",
                ";".join(r["tags"]),
                r["ticker"],
                r["security_id"],
                r["fact_type"],
                _answer_cell(r) if r.get("answer") else "",
                r.get("match_by") or "",
                r["a"]["status"],
                r["a"]["kind"] or "",
                r["a"]["value"],
                r["a"]["flags"],
                r["b"]["status"],
                r["b"]["kind"] or "",
                r["b"]["value"],
                r["b"]["flags"],
                f"{wn.get('action')} {wn.get('reason') or ''}".strip() if wn else "",
                r["filing"] or "",
                ";".join(r["flags_removed"]),
                r["why"],
            ]
        )
    return buf.getvalue()


def write_outputs(
    base: Path, report: Mapping[str, Any], markdown: str, csv_text: str
) -> list[Path]:
    """``<base>.md``, ``<base>.csv`` and ``<base>.json``."""
    base.parent.mkdir(parents=True, exist_ok=True)
    paths = [base.with_suffix(".md"), base.with_suffix(".csv"), base.with_suffix(".json")]
    paths[0].write_text(markdown, encoding="utf-8")
    paths[1].write_text(csv_text, encoding="utf-8")
    paths[2].write_text(json.dumps(_json_safe(report), indent=1), encoding="utf-8")
    return paths


__all__ = [
    "CLASSES",
    "LOUD_ORDER",
    "Answer",
    "Company",
    "Dismissal",
    "KeyEntry",
    "RecordingClient",
    "Universe",
    "VerifyRefused",
    "Worked",
    "accession_of",
    "answer_equals",
    "check_pair",
    "classify",
    "code_hashes",
    "compare",
    "doc_cache_key",
    "drifted_reads",
    "fact_values",
    "load_answer_key",
    "match_answer",
    "render_csv",
    "render_markdown",
    "snapshot",
    "universe",
    "value_text",
    "write_outputs",
]
