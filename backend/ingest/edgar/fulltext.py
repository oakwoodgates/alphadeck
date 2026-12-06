"""EDGAR full-text search (EFTS) — the deterministic discovery enumerator (Slice 1).

Queries ``efts.sec.gov`` for every US filer whose filings mention a thesis's keywords and returns distinct
**CIKs** (+ the current name / ticker). DETERMINISTIC (an index query — re-running returns the same set),
CIK-keyed (no ticker-guessing, no rebrand/DBA problem — the CIK is the stable identity), and FREE. Discovery
only PROPOSES — the resolver + EXACT CIK membership decide (INVARIANT #11); nothing here sources a number (#3).

The precision filter (``>=2`` distinct keywords OR ``>=1`` SIGNAL keyword) drops the abbreviation-collision
noise (a miner that says "DMT" once, a retailer that says "LSD" once, a utility that says "MDMA") while keeping
the on-thesis names, which mention MANY of a theme's terms. A bake-off measured the separation: real names hit
5-11 keywords, collision noise hits one. The filter is FREE + deterministic — no LLM classifier.

Reaches EFTS through the existing ``EdgarClient`` (cache-first, polite, declared User-Agent). The keyword set is
supplied by the caller (a fixed list now; the per-thesis LLM keyword-gen is Slice 2).

The per-keyword pagination cap is PER TIER (``discover``): collision-prone BROAD terms enumerate SHALLOW,
discriminating SIGNAL terms enumerate DEEP — one loop, one cap site, the cap chosen per keyword.
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from domain.settings import get_settings
from ingest.edgar.client import InvalidBody

_EFTS_URL = "https://efts.sec.gov/LATEST/search-index"

# Operating filing root forms (amendments "/A" normalize to their root). Used to separate core operating
# issuer disclosures from structured notes (424B2), mutual-fund prospectuses (497/485BPOS), holdings reports
# (N-PORT/13F), and proxy boilerplate (DEF 14A).
OPERATING_FORMS: frozenset[str] = frozenset(
    {
        "10-K",
        "10-Q",
        "20-F",
        "40-F",
        "S-1",
        "F-1",
        "8-K",
        "425",
        "S-4",
        "10-KT",
        "10-QT",
        "6-K",
    }
)


def _normalize_form(form: str | None) -> str:
    """Normalize an SEC form label (collapsed whitespace, uppercase)."""
    return " ".join((form or "").split()).upper()


def is_operating_form(form: str | None) -> bool:
    """True when ``form`` (or its non-amendment root) is an operating-company SEC filing."""
    norm = _normalize_form(form)
    if not norm:
        return False
    root = norm[:-2] if norm.endswith("/A") else norm
    return root in OPERATING_FORMS


def filing_archive_url(cik: str, accession: str) -> str:
    """Build the standard SEC EDGAR archive index URL for ``(cik, accession)``."""
    base = get_settings().sec_archives_base
    cik_num = str(int(cik)) if cik.isdigit() else (cik.lstrip("0") or "0")
    nodash = accession.replace("-", "")
    return f"{base}/{cik_num}/{nodash}/{accession}-index.htm"


# Scoped to the discovery path (the codebase otherwise avoids logging); WARNINGs propagate to uvicorn's root
# handler, so a skipped page / a degraded run is VISIBLE in `docker compose logs` — never a silent gap.
_log = logging.getLogger("alphadeck.discovery")


class DiscoveryUnavailable(RuntimeError):
    """Discovery could not produce a trustworthy universe — the draft must FAIL VISIBLY (the endpoint maps this
    to HTTP 503) rather than silently fall back to model recall. The base of the discovery failure modes.
    """


class DiscoveryDegraded(DiscoveryUnavailable):
    """Too large a fraction of EFTS pages failed to fetch (AFTER ``polite_get``'s retries): the run could not
    enumerate the universe, so it must NOT be returned as if complete. Completeness-or-fail."""

    def __init__(self, failed: int, attempted: int) -> None:
        self.failed, self.attempted = failed, attempted
        self.ratio = failed / attempted if attempted else 1.0
        super().__init__(
            f"discovery degraded: {failed}/{attempted} EFTS pages failed ({self.ratio:.0%}) after retries"
        )


class EftsErrorBody(InvalidBody):
    """EFTS answered 2xx with a body that is NOT a search-results page — MEASURED 2026-10-23, an intermittent
    SEC-side fault: ``{"errorType": "ConnectionError", "errorMessage": "getaddrinfo EBUSY ...", ...}`` with no
    ``hits``. Read with ``.get`` defaults it looked like a real zero-hit page, so page 0 filed a live term
    under ``empty_terms`` and a deep page silently dropped its companies (#9), while coverage read 100%.
    Raising it makes the page FAIL: ``discover``'s ``_safe`` counts it, the retry pass retries it once, and a
    page still bad lands in ``failed_terms`` / ``DiscoveryDegraded`` — never ``empty_terms``. An
    ``InvalidBody``, so the ``EdgarClient`` never caches it and treats an old cached copy as a miss.
    """


def _check_efts_page(doc: Any) -> None:
    """A valid EFTS page is a JSON object with a ``hits`` object whose ``hits`` is a list (possibly empty:
    a real zero-hit page is valid, and stays ``empty_terms``) and whose ``total`` is an object with an int
    ``value``. Anything else raises ``EftsErrorBody``.

    ``total`` is required because pagination reads it: a page with hits but no total used to read total 0,
    so its deeper pages were never fetched and nothing said so (the same silent-drop class as the error
    reply). MEASURED read-only on prod 2026-10-23: all 1,691 cached EFTS pages carry ``hits.total`` as an
    object with an int ``value``, so the rule rejects no real page.
    """
    if not isinstance(doc, dict):
        raise EftsErrorBody(f"EFTS reply is not a JSON object ({type(doc).__name__})")
    hits = doc.get("hits")
    if isinstance(hits, dict) and isinstance(hits.get("hits"), list):
        total = hits.get("total")
        value = total.get("value") if isinstance(total, dict) else None
        if isinstance(value, int) and not isinstance(value, bool):
            return
        raise EftsErrorBody(
            f"EFTS reply has a hits list but no int hits.total.value (total={total!r:.80})"
        )
    if "errorType" in doc:
        detail = f"errorType={doc.get('errorType')!r}: {str(doc.get('errorMessage', ''))[:120]}"
    else:
        detail = f"no hits list (top-level keys: {sorted(doc)[:8]})"
    raise EftsErrorBody(f"EFTS reply is not a search-results page ({detail})")


class _JsonClient(Protocol):
    def get_json(
        self,
        url: str,
        cache_key: str,
        *,
        validate: Callable[[Any], None] | None = None,
    ) -> dict[str, Any]: ...


@dataclass
class Filer:
    """One US filer EFTS surfaced for a theme: a stable CIK + its current name/ticker + which keywords hit it
    (the keyword overlap the precision filter scores), plus additive filing-level metadata parsed from EFTS
    hits at zero extra HTTP cost."""

    cik: str
    name: str
    ticker: str | None
    keywords: set[str] = field(default_factory=set)
    hit_count: int = 0
    operating_hits: int = 0
    non_operating_hits: int = 0
    forms: set[str] = field(default_factory=set)
    latest_filing_date: str | None = None
    latest_form: str | None = None
    sample_filings: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class DiscoveryCoverage:
    """How much of the universe one ``discover`` run actually enumerated — the #9 rule-2/3 instrument. Every
    run carries it (a clean run reads ``pages_ok == pages_attempted``, ``retried == 0``), and the draft
    surfaces it to the operator, so a sub-threshold gap is VISIBLE on the surface, not just in a log line.
    """

    pages_ok: int  # pages fetched = attempted − still-failed (post-retry)
    pages_attempted: int  # phase A + phase B + the late offsets a retry-recovered page-0 owed
    failed_terms: list[
        str
    ]  # distinct keywords with >=1 page still failed after the retry pass (input order)
    retried: int  # pages given the second sweep (0 on a clean run)
    recovered: int  # of those, how many succeeded


@dataclass
class DiscoveryRun:
    """``discover``'s result: the enumerated universe + the run's own honesty report. ``capped_terms`` names
    every keyword whose EFTS total exceeded ITS tier's hit-cap (SIGNAL deep / BROAD shallow) — pages beyond
    the cap were NOT enumerated, so a name surfacing only that deep is invisible this run (#9 rule 4: the cap
    is a pathology backstop, and hitting it goes on the record, never silent). One flat, input-ordered list
    regardless of tier: the term-chip marker renders per term inside its own tier list, so a capped SIGNAL
    term and a capped BROAD term each surface independently. ``empty_terms`` is the zero-hit counterpart: a
    keyword whose page-0 came back with NO hits at all — a dead seed that placed no names, recorded so it is
    never silently discarded (#9). Only a VALID search-results page with zero hits counts: an error reply
    (``EftsErrorBody``) is a FAILED page, retried and then reported in ``coverage.failed_terms``."""

    filers: dict[str, Filer]
    coverage: DiscoveryCoverage
    capped_terms: list[str] = field(default_factory=list)
    empty_terms: list[str] = field(default_factory=list)


# "NAME  (TICKER[, TICKER2])  (CIK 000...)" — capture the ticker group that immediately precedes the CIK group.
_TICKER_RE = re.compile(r"\(([A-Z0-9]{1,6}(?:,\s?[A-Z0-9]{1,6})*)\)\s*\(CIK")
# The CIK a display string EMBEDS — the self-validating join key for a multi-CIK (joint) filing's hit.
_EMBED_CIK_RE = re.compile(r"\(CIK\s*(\d{10})\)")


def _parse_display(display_name: str) -> tuple[str, str | None]:
    """One display string -> (company name, first ticker or None). The name is everything before the first
    ``"  ("`` parenthetical group (the SEC formats both the ticker and the CIK as ``"  (...)"`` groups). Ticker
    is best-effort display only — the CIK (read from ``_source.ciks``, never parsed) is the identity.
    """
    name = display_name.split("  (")[0].strip()
    m = _TICKER_RE.search(display_name)
    ticker = m.group(1).split(",")[0].strip() if m else None
    return name, ticker


def _pair_hit(src: dict[str, Any]) -> list[tuple[str, str, str | None]]:
    """Pair ONE hit's CIKs with their OWN display names -> ``[(cik, name, ticker)]``.

    A joint filing (merger 425/S-4, tender offer SC TO, SC 13D/G, parent+subsidiary co-registrants,
    spinoff distributions) lists SEVERAL entities: ``_source.ciks`` and ``_source.display_names`` are
    parallel arrays, one entry per entity, and every display string embeds its own CIK
    (``"NAME  (TKR)  (CIK 0001234567)"``). The join is by that EMBEDDED CIK — self-validating and
    order-proof — with the parallel index as fallback only for a display that names no CIK at all. A CIK
    with no verified display gets NO label (name ``""`` / ticker ``None``), never another entity's:
    stamping ``display_names[0]`` across all of a filing's CIKs is exactly how merger counterparties
    swapped identities (KLAC↔LRCX, SIMO↔MXL — the misbind class). Labels are display-only; every CIK is
    still emitted regardless of labeling (#9 — recall never hangs on a parse).
    """
    ciks = src.get("ciks", [])
    displays = src.get("display_names") or []
    parsed: list[tuple[tuple[str, str | None], str | None]] = []
    for d in displays:
        m = _EMBED_CIK_RE.search(d)
        parsed.append((_parse_display(d), m.group(1) if m else None))
    by_embed = {cik: label for label, cik in parsed if cik is not None}
    rows: list[tuple[str, str, str | None]] = []
    for i, cik in enumerate(ciks):
        if cik in by_embed:
            name, ticker = by_embed[cik]
        elif i < len(parsed) and parsed[i][1] is None:
            name, ticker = parsed[i][
                0
            ]  # index-aligned display that names no CIK — accept, don't cross
        else:
            name, ticker = "", None  # no verified display for THIS cik — unlabeled, never a guess
        rows.append((cik, name, ticker))
    return rows


def _cache_key(keyword: str, frm: int) -> str:
    return f"efts/{re.sub(r'[^A-Za-z0-9_-]', '_', keyword)}_{frm}.json"


class _HitRow(tuple):
    """A 3-tuple ``(cik, name, ticker)`` that also carries additive EFTS filing metadata (``form``,
    ``file_date``, ``accession``) while staying 100% unpack- and equality-compatible with plain 3-tuples.
    """

    form: str | None
    file_date: str | None
    accession: str | None

    def __new__(
        cls,
        cik: str,
        name: str,
        ticker: str | None,
        *,
        form: str | None = None,
        file_date: str | None = None,
        accession: str | None = None,
    ) -> _HitRow:
        obj = super().__new__(cls, (cik, name, ticker))
        obj.form = form
        obj.file_date = file_date
        obj.accession = accession
        return obj


def _extract_hit_meta(src: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    """Read ``(form, file_date, accession)`` from one EFTS ``_source`` dict without extra HTTP requests."""
    raw_form = src.get("form")
    if not raw_form:
        root_forms = src.get("root_forms")
        if isinstance(root_forms, list) and root_forms:
            raw_form = root_forms[0]
    form = str(raw_form).strip() if isinstance(raw_form, str) and raw_form.strip() else None
    raw_date = src.get("file_date")
    file_date = str(raw_date).strip() if isinstance(raw_date, str) and raw_date.strip() else None
    raw_adsh = src.get("adsh")
    accession = str(raw_adsh).strip() if isinstance(raw_adsh, str) and raw_adsh.strip() else None
    return form, file_date, accession


def _fetch_page(
    client: _JsonClient, keyword: str, frm: int
) -> tuple[list[tuple[str, str, str | None]], int, int]:
    """Fetch ONE EFTS page (``&from=frm``) for ``keyword`` -> ``(rows, total, page_size)``. Each row is
    ``(cik, name, ticker)`` (carrying additive ``form`` / ``file_date`` / ``accession`` attributes), paired PER
    ENTITY by ``_pair_hit`` (a joint filing's counterparty never wears this filer's label); ``total`` is EFTS's
    reported hit count; ``page_size`` is this page's hit count (0 = past the end). Cache-first via
    ``client.get_json`` with the SAME ``cache_key`` as the sequential walk, so the parallel fan-out reuses the
    same cached pages.

    The body is VALIDATED first (``_check_efts_page``): an error reply raises ``EftsErrorBody`` — the
    client rejects it before its cache write (and treats a cached copy as a miss), and the page is checked
    again here, so no client (a fake included) can hand the parse below an unvalidated body.
    """
    q = urllib.parse.quote(f'"{keyword}"')
    data = client.get_json(
        f"{_EFTS_URL}?q={q}&from={frm}", _cache_key(keyword, frm), validate=_check_efts_page
    )
    _check_efts_page(data)
    hits = data.get("hits", {}).get("hits", [])
    rows: list[tuple[str, str, str | None]] = []
    for h in hits:
        src = h.get("_source", {})
        form, file_date, accession = _extract_hit_meta(src)
        for cik, name, ticker in _pair_hit(src):
            rows.append(
                _HitRow(
                    cik,
                    name,
                    ticker,
                    form=form,
                    file_date=file_date,
                    accession=accession,
                )
            )
    total = data.get("hits", {}).get("total", {}).get("value", 0)
    return rows, total, len(hits)


_SAMPLE_FILING_CAP = 3


def _record_sample_filing(
    f: Filer, *, form: str | None, file_date: str | None, accession: str | None
) -> None:
    """Keep up to ``_SAMPLE_FILING_CAP`` sample filings on ``f``, preferring operating forms and newest dates."""
    if not (form or file_date or accession):
        return
    url = filing_archive_url(f.cik, accession) if (accession and f.cik) else ""
    candidate = {
        "form": form or "",
        "file_date": file_date or "",
        "accession": accession or "",
        "url": url,
    }
    # Deduplicate by accession when present, else by (form, file_date)
    for existing in f.sample_filings:
        if accession and existing.get("accession") == accession:
            return
        if not accession and existing == candidate:
            return
    merged = [*f.sample_filings, candidate]
    # Operating forms first (op_rank 0 < 1), then newest file_date desc, then accession desc
    merged.sort(key=lambda e: (e.get("file_date", ""), e.get("accession", "")), reverse=True)
    merged.sort(key=lambda e: 0 if is_operating_form(e.get("form")) else 1)
    f.sample_filings = merged[:_SAMPLE_FILING_CAP]


def _merge_rows(
    uni: dict[str, Filer], keyword: str, rows: list[tuple[str, str, str | None]]
) -> None:
    """Union one page's rows into the CIK->Filer map: a new CIK seeds a Filer, an existing one adds the
    keyword; a MISSING label (an unlabeled multi-CIK row) is filled by the first labeled sighting, and a
    present label is never overwritten (first-verified-seen — deterministic under the fixed merge order).
    Order-independent on the CIK SET + the keyword tagging (what the precision filter scores); the label is
    best-effort DISPLAY for the un-placeable tail — placeable CIKs are relabeled from the MASTER row they
    bind to (bind-then-label, ``workbench.discovery.run_discovery``).
    """
    for row in rows:
        cik, name, ticker = row
        form: str | None = getattr(row, "form", None)
        file_date: str | None = getattr(row, "file_date", None)
        accession: str | None = getattr(row, "accession", None)
        f = uni.get(cik)
        if f is None:
            f = Filer(cik=cik, name=name, ticker=ticker, keywords={keyword})
            uni[cik] = f
        else:
            f.keywords.add(keyword)
            if not f.name and name:
                f.name = name
            if not f.ticker and ticker:
                f.ticker = ticker
        f.hit_count += 1
        if form:
            f.forms.add(form)
            if is_operating_form(form):
                f.operating_hits += 1
            else:
                f.non_operating_hits += 1
        if file_date:
            if f.latest_filing_date is None or file_date > f.latest_filing_date:
                f.latest_filing_date = file_date
                f.latest_form = form
            elif (
                file_date == f.latest_filing_date
                and form
                and (
                    not f.latest_form
                    or (is_operating_form(form) and not is_operating_form(f.latest_form))
                )
            ):
                f.latest_form = form
        elif form and f.latest_filing_date is None and f.latest_form is None:
            f.latest_form = form
        _record_sample_filing(f, form=form, file_date=file_date, accession=accession)


def ciks_for_keyword(
    client: _JsonClient, keyword: str, *, hit_cap: int = 1000
) -> dict[str, tuple[str, str | None]]:
    """``{cik: (name, ticker)}`` for the US filers whose filings mention ``keyword`` — the SEQUENTIAL per-keyword
    walk, kept as the determinism reference for the parallel ``discover``. Paginated (``&from=N``), CAPPED at
    ``hit_cap`` filing-hits — a pathological-keyword BACKSTOP, not a recall limiter (on-thesis filers file
    repeatedly and hit several keywords, so they surface early / under signal keywords; a low cap silently drops
    real names that surface deep — measured in the Slice-1 gate). The CIK is read from ``_source.ciks``.
    """
    out: dict[str, tuple[str, str | None]] = {}
    frm = 0
    while frm < hit_cap:
        rows, total, page_size = _fetch_page(client, keyword, frm)
        if page_size == 0:
            break
        for cik, name, ticker in rows:
            cur = out.get(cik)
            if cur is None:
                out[cik] = (name, ticker)
            elif not cur[0] or not cur[1]:
                # same fill-missing-label rule as _merge_rows (the parallel walk's determinism reference)
                out[cik] = (cur[0] or name, cur[1] or ticker)
        frm += page_size
        if frm >= total:
            break
    return out


def discover(
    client: _JsonClient,
    keywords: Iterable[str],
    *,
    hit_cap: int = 1000,
    broad: Iterable[str] = (),
    broad_hit_cap: int | None = None,
    max_workers: int = 8,
    degraded_ratio: float = 0.05,
) -> DiscoveryRun:
    """Run EFTS over the keyword set and union the distinct CIKs, each tagged with which keywords hit it — the
    RAW universe (high recall, PRE-filter; call ``precision_filter`` / ``classify`` on ``.filers`` next) plus
    the run's own honesty report (``.coverage`` + ``.capped_terms``).

    PARALLEL but rate-bounded: the per-keyword pages fan out over a ``max_workers`` thread pool, yet every
    ``get_json`` funnels through the ONE shared ``EdgarClient`` -> the ONE ``RateLimiter`` (the SEC fair-access
    budget is GLOBAL, not per-request), so concurrency removes the per-request-latency serialization WITHOUT
    exceeding the limit. Two phases: (A) page 0 of every keyword -> read ``total`` + the real ``page_size``;
    (B) fan out all remaining offsets. ``ThreadPoolExecutor.map`` yields in INPUT order, so the merge order is
    fixed run-to-run; the CIK set + keyword tagging are order-independent -> identical to the sequential walk
    (``ciks_for_keyword``, the gate's determinism reference — with the same per-keyword cap).

    THE CAP IS PER TIER — SIGNAL deep, BROAD shallow. Every keyword enumerates to ``hit_cap``, except the
    keywords in ``broad`` (the caller's SUBSET of ``keywords`` to enumerate shallow), which enumerate to
    ``broad_hit_cap``; ``broad_hit_cap=None`` means "the same as ``hit_cap``" — the single-cap behavior, so a
    caller that passes neither is byte-identical to before. Why: a BROAD term is collision-prone (a short
    generic token hits thousands of unrelated filers whose deep pages are nearly all noise, and a hit only
    corroborates — VERIFY, never places), while a SIGNAL term is a discriminating operator seed whose hit
    PLACES a name — a real name surfacing deep under a seed is exactly what a low cap silently dropped. A
    measured large draft showed per-tier capping keeps the placed-recall of a high global cap with far less
    verify noise. Still ONE loop and ONE cap site (``_offsets_for``) — merge order, coverage, the retry pass,
    and the run-wide degraded ratio are untouched; only the number each keyword is bounded by differs. The
    tier split is the caller's (``workbench.discovery.run_discovery`` sends a term stored in both tiers DEEP —
    recall-first). HITTING either cap is recorded per keyword (``capped_terms`` + a WARNING naming the cap
    that applied), never silent.

    COMPLETENESS-OR-FAIL (the reliability contract): a page that fails AFTER ``polite_get``'s retries is
    logged (keyword + offset) and skipped, then given ONE retry pass at the end — same client, same rate
    limiter, the same global politeness budget (a recovered page-0 also owes its never-enumerated deep pages;
    they are fetched inside the same pass). The retry reduces the failure FREQUENCY only; the failure MODE
    stays loud (#9 rule 5): if the still-failed fraction exceeds ``degraded_ratio`` the run raises
    ``DiscoveryDegraded`` (with post-retry counts), and a within-tolerance gap rides ``coverage`` onto the
    draft report — a run that couldn't fetch part of the universe NEVER presents itself as the whole.
    """
    kws = list(dict.fromkeys(k for k in keywords if k))  # de-dup, preserve order, drop blanks
    if not kws:
        return DiscoveryRun(filers={}, coverage=DiscoveryCoverage(0, 0, [], 0, 0))

    def _safe(keyword: str, frm: int, sink: list[tuple[str, int]]):
        try:
            return _fetch_page(client, keyword, frm)
        except (
            Exception
        ) as exc:  # noqa: BLE001 — a page that fails AFTER polite_get's retries is persistent;
            # log + skip it (never nuke the run), and count it toward the degraded threshold below. A 2xx
            # error reply lands here too (``EftsErrorBody``), so it is a failed page, never a zero-hit one.
            _log.warning(
                "discovery: EFTS page failed after retries; keyword=%r from=%d: %s",
                keyword,
                frm,
                exc,
            )
            sink.append((keyword, frm))
            return None

    capped: set[str] = set()
    # Zero-hit seeds — the too-FEW counterpart to ``capped`` (too many). Accumulated at the SERIAL page-0
    # branches below (never inside a threaded map), so no lock is needed. Returned as ``empty_terms``.
    empty: set[str] = set()
    # The keywords enumerated to the SHALLOW cap (the per-tier rule). With ``broad_hit_cap=None`` the set is
    # inert — every keyword takes ``hit_cap``, the single-cap behavior.
    shallow: set[str] = set(broad) if broad_hit_cap is not None else set()
    shallow_cap: int = broad_hit_cap if broad_hit_cap is not None else hit_cap

    def _cap_for(kw: str) -> tuple[str, int]:
        # PER-TIER: a BROAD (collision-prone) keyword is bounded by the shallow cap, every other keyword by the
        # deep one. Returns the dial's NAME too, so the WARNING names the cap that actually applied.
        return ("broad_hit_cap", shallow_cap) if kw in shallow else ("hit_cap", hit_cap)

    def _offsets_for(kw: str, total: int, page_size: int) -> list[tuple[str, int]]:
        # The keyword's remaining pages after a successful page-0 — the ONE site the cap applies (chosen per
        # keyword by ``_cap_for``), so the capped flag is detected here (no extra fetch: EFTS already reported
        # ``total``). Both phase B and the retry pass's late offsets come through here.
        dial, cap = _cap_for(kw)
        if total > cap:
            capped.add(kw)
            _log.warning(
                "discovery: keyword %r hit-capped: total=%d > %s=%d — pages beyond the cap NOT enumerated",
                kw,
                total,
                dial,
                cap,
            )
        limit = min(total, cap)
        return [(kw, frm) for frm in range(page_size, limit, page_size)]

    failed: list[tuple[str, int]] = []
    uni: dict[str, Filer] = {}
    # Phase A: page 0 of every keyword, concurrently (map preserves keyword order in its output).
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        page0 = list(ex.map(lambda kw: (kw, _safe(kw, 0, failed)), kws))
    offsets: list[tuple[str, int]] = []
    for kw, res in page0:
        if res is None:  # page-0 failed -> the keyword is unenumerable until the retry pass below
            continue
        rows, total, page_size = res
        _merge_rows(uni, kw, rows)
        if page_size == 0:
            # page-0 succeeded with ZERO hits — a dead seed (no EDGAR filer mentions it)
            empty.add(kw)
            continue
        offsets.extend(_offsets_for(kw, total, page_size))
    # Phase B: every remaining page, concurrently (map preserves offsets order -> deterministic merge).
    if offsets:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            for kw, res in ex.map(lambda o: (o[0], _safe(o[0], o[1], failed)), offsets):
                if res is not None:
                    _merge_rows(uni, kw, res[0])

    base_attempted = len(kws) + len(offsets)
    retried = len(failed)
    recovered = 0
    still_failed: list[tuple[str, int]] = []
    late_offsets: list[tuple[str, int]] = []
    if failed:
        # ONE retry pass over the failed subset — the same client -> the same RateLimiter -> polite_get's own
        # per-request retries, so the pass spends the same global politeness budget (no new dial). It reduces
        # the failure FREQUENCY only; the failure MODE stays loud (the post-retry degraded raise below).
        _log.warning("discovery: retrying %d failed EFTS pages (one pass)", retried)
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            retry = list(ex.map(lambda o: (o[0], o[1], _safe(o[0], o[1], still_failed)), failed))
        for kw, frm, res in retry:
            if res is None:
                continue
            recovered += 1
            rows, total, page_size = res
            _merge_rows(uni, kw, rows)
            if frm == 0 and page_size > 0:
                # A recovered page-0's deep pages were never enumerated in Phase B — the run still OWES them
                # (recovering only page 0 would be a silent partial). Fetch them inside the same pass; they
                # are first attempts (each still gets polite_get's internal retries), never a further pass.
                late_offsets.extend(_offsets_for(kw, total, page_size))
            elif frm == 0 and page_size == 0:
                # page-0 recovered on retry but ZERO hits — a dead seed, same as the phase-A branch
                empty.add(kw)
        if late_offsets:
            with ThreadPoolExecutor(max_workers=max_workers) as ex:
                for kw, res in ex.map(
                    lambda o: (o[0], _safe(o[0], o[1], still_failed)), late_offsets
                ):
                    if res is not None:
                        _merge_rows(uni, kw, res[0])

    attempted = base_attempted + len(late_offsets)
    if attempted and len(still_failed) / attempted > degraded_ratio:
        raise DiscoveryDegraded(len(still_failed), attempted)
    if (
        still_failed
    ):  # within tolerance, but NEVER silent — the gap rides coverage onto the draft report
        _log.warning(
            "discovery: completed with %d/%d pages skipped after the retry pass (within the %.0f%% tolerance): %s",
            len(still_failed),
            attempted,
            degraded_ratio * 100,
            still_failed[:20],
        )
    failed_kws = {kw for kw, _ in still_failed}
    return DiscoveryRun(
        filers=uni,
        coverage=DiscoveryCoverage(
            pages_ok=attempted - len(still_failed),
            pages_attempted=attempted,
            failed_terms=[k for k in kws if k in failed_kws],
            retried=retried,
            recovered=recovered,
        ),
        capped_terms=[k for k in kws if k in capped],
        empty_terms=[k for k in kws if k in empty],
    )


def precision_filter(filers: dict[str, Filer], *, signal: Iterable[str]) -> dict[str, Filer]:
    """Keep a filer iff it hit ``>=2`` DISTINCT keywords OR ``>=1`` SIGNAL keyword — dropping the
    abbreviation-collision noise while keeping the on-thesis names. (Gate-2 Check 1 scans what this DROPS for
    real on-thesis names, since a false NEGATIVE is silent.) The richer ``classify`` adds the VERIFY tier so a
    real-but-low-signal adjacent isn't silently lost."""
    sig = set(signal)
    return {cik: f for cik, f in filers.items() if len(f.keywords) >= 2 or (f.keywords & sig)}


@dataclass
class Discovery:
    """The classified EFTS universe as ``security_id``s, by tier (the resolver placed each by exact CIK
    membership — INVARIANT #11, the cleanest form).

    - ``placed`` — high-confidence: in-master AND hits >=1 SIGNAL (a seed — an operator-specified compound).
    - ``verify`` — LOWER-confidence (in-master, no signal, hits >=1 BROAD keyword — any count): the broad-only
      adjacents (ALKS/JUNS/PRTG-class) surfaced for the operator to promote, NEVER mixed into ``placed`` (an
      LLM-driven broad match auto-treated as on-thesis is the homonym/corroboration trap; discovery proposes,
      the operator decides — #11).

    A filer not in the master is omitted (foreign / no US ticker -> the LLM tail-sweep's job)."""

    placed: dict[str, UUID]  # cik -> security_id
    verify: dict[str, UUID]  # cik -> security_id


def classify(
    filers: dict[str, Filer],
    *,
    in_master_ids: dict[str, UUID],
    signal: Iterable[str],
    broad: Iterable[str],
) -> Discovery:
    """Classify discover()'d filers into the PLACED / VERIFY tiers, using the keyword tiers + the resolved
    in-master ids (``master.ids_for_ciks``). Only in-master CIKs are placeable; a not-in-master on-thesis name
    is the tail-sweep's job (Slice 3/4), omitted here.

    PLACED = in-master AND hits >=1 SIGNAL (a seed — an operator-specified compound). VERIFY = in-master AND no
    signal AND hits >=1 BROAD keyword (ANY broad-only count, 1 or more) — surfaced lower-confidence, kept
    SEPARATE from placed so an LLM-driven broad match never auto-places (#11: discovery proposes, the operator
    decides).

    SEEDS-ONLY-PLACE (the deterministic-PLACED rule): SIGNAL is the operator's seeds alone, so PLACED means
    exactly "hit a compound the operator specified" — DETERMINISTIC run-to-run (fixed seeds x deterministic
    EFTS) and clean. The OLD ">=2 distinct keywords -> PLACED" clause was dropped: with an LLM-PROPOSED broad
    set it placed corroborated names NON-deterministically (PLACED swung 96->184 on the same seeds across runs)
    for a +3 answer-key gain those names already had in VERIFY. Broad corroboration is a real signal — it
    belongs in "show me these" (VERIFY, visible + operator-promotable), NOT "auto-trust these" (PLACED),
    precisely because it is LLM-driven. Nothing is dropped; the split moves from PLACED to VERIFY.
    """
    sig, brd = set(signal), set(broad)
    placed: dict[str, UUID] = {}
    verify: dict[str, UUID] = {}
    for cik, f in filers.items():
        sid = in_master_ids.get(cik)
        if sid is None:
            continue  # not in the master -> not placeable here (the tail-sweep covers the foreign tail)
        if f.keywords & sig:  # >=1 SEED (operator-specified compound) -> high-confidence PLACED
            placed[cik] = sid
        elif f.keywords & brd:  # broad-only (any count, LLM-driven) -> VERIFY, never auto-placed
            verify[cik] = sid
    return Discovery(placed=placed, verify=verify)


# --- one phrase in ONE company's filings (the vendor filing search) ---------------------------------------------
# Not discovery: nothing above calls this and it places, ranks and resolves nothing. It asks EFTS where an exact
# phrase appears in the filings of one CIK the caller already holds (``pipeline/vendor_share_filing_search.py``:
# a vendor's share count, as steward evidence). It reuses the page check and the hit reader above, so an error
# reply is a FAILED search here too, never "no hit".

# A document name as EDGAR writes one: no path separator, nothing that could leave the filing's folder in a URL.
_DOCUMENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_PHRASE_HITS_KEPT = 5


@dataclass(frozen=True)
class PhraseHit:
    """One document the phrase appears in: its filing's ``accession``, the ``document`` (file name) inside it,
    the filing's ``form`` and the day it was ``filed`` (``YYYY-MM-DD``; either may be ``None`` when EFTS states
    none)."""

    accession: str
    document: str | None
    form: str | None
    filed: str | None


@dataclass(frozen=True)
class PhraseSearch:
    """EFTS's answer for one phrase in one company's filings: its own ``total`` (one hit is one document) and the
    newest ``hits`` kept (the filing day descending, then the accession)."""

    total: int
    hits: tuple[PhraseHit, ...]


def padded_cik(cik: str | None) -> str | None:
    """``cik`` as EFTS wants it (ten digits, zero-padded), or ``None`` for a missing or non-numeric one."""
    digits = (cik or "").strip()
    if not digits.isdigit() or len(digits) > 10 or int(digits) == 0:
        return None
    return digits.zfill(10)


def phrase_cache_key(cik10: str, phrase: str) -> str:
    """The cache key of one company-and-phrase search: its own namespace, never discovery's ``efts/`` keys."""
    return f"efts_phrase/{cik10}_{re.sub(r'[^A-Za-z0-9_-]', '_', phrase)}.json"


def _phrase_hit(hit: Any) -> PhraseHit | None:
    """One EFTS hit as a ``PhraseHit``. ``_id`` is ``"<accession>:<file name>"``; the accession is ``_source.adsh``
    when stated, else the ``_id``'s. A hit that names no accession cannot be linked and is dropped; a file name
    that is not a plain document name is kept as ``None`` (the link then goes to the filing's index).
    """
    if not isinstance(hit, dict):
        return None
    src = hit.get("_source") if isinstance(hit.get("_source"), dict) else {}
    form, filed, accession = _extract_hit_meta(src)
    head, _, tail = str(hit.get("_id") or "").partition(":")
    accession = accession or head.strip() or None
    if accession is None or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
        return None
    if form is None and isinstance(src.get("file_type"), str) and src["file_type"].strip():
        form = src["file_type"].strip()
    document = tail.strip() if _DOCUMENT_RE.fullmatch(tail.strip()) else None
    return PhraseHit(accession=accession, document=document, form=form, filed=filed)


def search_company_phrase(
    client: _JsonClient, phrase: str, cik: str, *, keep: int = _PHRASE_HITS_KEPT
) -> PhraseSearch:
    """Where the exact ``phrase`` appears in the filings of the company ``cik``: ONE EFTS request (the first page
    only), through ``client`` (the one ``EdgarClient``: its declared User-Agent, its cache, the shared SEC
    budget). No date filter: each hit carries its filing day and the caller shows it.

    Raises ``ValueError`` for a ``cik`` that is not a number; ``EftsErrorBody`` for a reply that is not a
    search-results page, or one that reports hits and lists none that can be linked. Any raise means the search
    FAILED: the caller stores nothing and asks again later, and never reads it as "not found"."""
    cik10 = padded_cik(cik)
    if cik10 is None:
        raise ValueError(f"not a CIK: {cik!r}")
    q = urllib.parse.quote(f'"{phrase}"', safe=",")
    data = client.get_json(
        f"{_EFTS_URL}?q={q}&ciks={cik10}",
        phrase_cache_key(cik10, phrase),
        validate=_check_efts_page,
    )
    _check_efts_page(data)
    total = data["hits"]["total"]["value"]
    found = {
        (h.accession, h.document): h
        for h in (_phrase_hit(raw) for raw in data["hits"]["hits"])
        if h is not None
    }
    if total < 0 or (total > 0) != bool(found):
        raise EftsErrorBody(
            f"EFTS reply reports {total} hit(s) and lists {len(found)} that can be linked"
        )
    newest = sorted(
        found.values(),
        key=lambda h: (h.filed or "", h.accession, h.document or ""),
        reverse=True,
    )
    return PhraseSearch(total=total, hits=tuple(newest[: max(0, keep)]))
