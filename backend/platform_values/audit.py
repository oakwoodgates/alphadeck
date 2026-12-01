"""THE AUDIT of standing share counts (the verify kit, ``docs/PLATFORM_EXTRACTION.md``, "Verifying an extractor
change"): every share count shown today, set by the machine, the steward or carried from V1, re-read against its own
filing and companyfacts FROM THE CACHE (never a request) and checked for the silent errors rule zero names.

Each check is a ``Finding`` with a severity (``high``, ``normal``, ``info``). The checks:

- ``ads-one-unproven``: ADS status ``known`` with ratio 1. The evidence sentence is quoted; HIGH when it carries a
  fraction word (``one-tenth``: today's ratio parser reads it as 1), the filing has a ratio-change sentence (one
  sentence with a change word, the depositary noun, and "ratio" or "represents" with a number:
  ``ratio_change_sentence``), a parenthesized number in the evidence disagrees with 1, or the only ratio statement is
  the registration-table row.
- ``adr-suspected-1to1`` (a HEURISTIC, labeled so): an ``annual-cover`` count with no ADS status whose ticker is five
  letters ending in Y (an OTC ADR's shape) on an OTC or unknown exchange.
- ``first-of-multi-class``: the value is the first printed count of a cover that prints several (all are shown),
  unless the first is the total of the others.
- ``class-sum-unweighted``: the value is a sum of classes (its note says so), every class weighted 1.
- ``no-statement-crosscheck`` / ``statement-disagrees``: a 20-F/40-F count with no companyfacts statement tag
  (``us-gaap:CommonStockSharesOutstanding``, ``ifrs-full:NumberOfSharesOutstanding``) dated the same day, or one
  that disagrees beyond its rounding (``statement_precision``: the row's ``decimals``, else the place a figure
  ending in three or more zeros is rounded at).
- ``value-not-in-passage``: an annual count companyfacts supplied "CHOSEN over the cover", or one the cover does not
  print; never on a value a standing steward correction wrote (a correction differs from the cover by design).
- ``stale-18m``: dated more than ``STALE_DAYS`` before today.
- ``carried-v1``: a V1 value (``operator``) with no steward decision and no candidate of its filing behind it.
- ``single-source-auto`` (``info``): a periodic AUTO value read from the companyfacts cover tag alone. Counted in
  the header and listed in the CSV, never in the LOUD table.

A STEWARD-set value whose only findings are structural (``STRUCTURAL``) is listed in its own table, "Reviewed by
the steward; structural findings", and is not LOUD; a HIGH finding or ``stale-18m`` keeps it loud. Machine and
carried values keep their loudness.

A value whose filing or companyfacts is not cached is listed UNAUDITED with the reason (the checks that need no
document still run); it is never skipped.

``apply_flags`` (``--apply --as <steward>``): one ``value_flag`` per value with a LOUD finding, as the steward's
account, through ``platform_values.flags.raise_flag`` (its lock, its state read: ``seen_fact_id`` is the value
shown), every reason in its note (which opens ``Audit:``); no allowance charge and no Slack message (both are the
user route's). It skips a value that already has an open flag (anyone's) and refuses in the nightly window and while
a pass holds the call-of-record lock. It changes no value (invariant 10: a flag is a recommendation; the steward
decides).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from domain import ads
from domain.config import DEFAULT_EXTRACTOR_CONFIG, ExtractorConfig
from domain.platform_values import ANNUAL_COVER_SOURCE, QUARTERLY_COVER_SOURCE, ratifier_kind
from ingest import CacheMiss
from ingest.edgar import ads_ratio
from ingest.edgar import annual_shares as ann
from ingest.edgar.client import CachedNotFound, InvalidBody
from ingest.edgar.converts import clean_filing_text
from platform_values.state import read_states
from platform_values.verify import RecordingClient, accession_of, doc_cache_key
from repositories import platform_value_repo as repo

STALE_DAYS = 548  # 18 months
NOTE_MAX = 2000  # the flag note's limit (``app.routers.value_flags``: Prose up to 2,000)
NOTE_PREFIX = "Audit:"

HIGH, NORMAL, INFO = "high", "normal", "info"
# The findings about a value's shape, not its reading: on a steward-set value they go to the reviewed table.
STRUCTURAL = frozenset({"class-sum-unweighted", "first-of-multi-class", "no-statement-crosscheck"})

# fraction words a ratio phrase can carry; today's parser reads ``one-tenth`` as 1 (it rejects only half, quarter
# and third)
_FRACTION_RE = re.compile(
    r"\b(?:half|quarter|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|twentieth|fortieth|fiftieth|"
    r"hundredth|thousandth)s?\b",
    re.IGNORECASE,
)
# A RATIO-CHANGE sentence (LGHL: "Effective from November 26, 2025, the ratio ... changed from one (1) ADS ..."):
# ONE sentence carrying a change word, the depositary noun, and either the word "ratio" with a number or
# "represent(s/ing)" followed by a number. "Effective tax rate" or "the effective portion of changes in fair value"
# names no ADS; "Each ADS represents one ordinary share" has no change word (it is evidence FOR 1:1).
_CHANGE_WORD_RE = re.compile(r"\bchang(?:e|ed|es|ing)\b", re.IGNORECASE)
_DEPOSITARY_RE = re.compile(r"\bADSs?\b|\bADRs?\b|\bdepositar", re.IGNORECASE)
_NUMBER = r"(?:\d[\d,]*|" + "|".join(sorted(ads_ratio._UNITS, key=len, reverse=True)) + r")\b"
_RATIO_WORD_RE = re.compile(r"\bratio\b", re.IGNORECASE)
_REPRESENTS_NUMBER_RE = re.compile(
    r"\brepresent(?:s|ing)?\W{1,4}(?:\(\s*)?" + _NUMBER, re.IGNORECASE
)
_ANY_NUMBER_RE = re.compile(r"\b" + _NUMBER, re.IGNORECASE)
# a sentence ends at a period that is not part of an ellipsis or a number, followed by white space
_SENTENCE_END_RE = re.compile(r"(?<!\.)\.(?!\.)(?=\s|$)")
_PAREN_INT_RE = re.compile(r"\(\s*([\d,]+)\s*\)")
_STATEMENT_TAGS: tuple[tuple[str, str], ...] = (
    ("us-gaap", "CommonStockSharesOutstanding"),
    ("ifrs-full", "NumberOfSharesOutstanding"),
)
_CLASS_SUM_NOTES = (
    "Multiple share classes",  # the periodic path (companyfacts dual-class or the inline per-class sum)
    "their SUM is offered",  # the annual path's inline per-class cover (D5)
)
_SINGLE_SOURCE_NOTE = (
    "Cover-page shares outstanding as of"  # the periodic AUTO from the dei cover tag alone
)
_CF_CHOSEN_NOTE = "CHOSEN over the"  # the annual path's companyfacts winner ("companyfacts count ... CHOSEN over the")


@dataclass(frozen=True)
class Finding:
    check: str
    severity: str
    detail: str


@dataclass
class AuditRow:
    """One standing share count and what the audit found."""

    security_id: UUID
    ticker: str | None
    fact_id: UUID
    value: float
    valid_from: date
    source: str | None
    source_ref: str | None
    ratified_by: str | None
    ads_ratio: Any
    ads_ratio_status: str | None
    findings: list[Finding] = field(default_factory=list)
    unaudited: list[str] = field(default_factory=list)

    @property
    def _flagged(self) -> list[Finding]:
        return [f for f in self.findings if f.severity in (HIGH, NORMAL)]

    @property
    def reviewed(self) -> bool:
        """A STEWARD-set value whose every finding is structural (``STRUCTURAL``): the steward already looked at this
        value, so it is listed in its own table, not LOUD. A HIGH finding or ``stale-18m`` keeps it loud; machine and
        carried values keep their loudness."""
        flagged = self._flagged
        return (
            ratifier_kind(self.ratified_by) == "steward"
            and bool(flagged)
            and all(f.check in STRUCTURAL and f.severity != HIGH for f in flagged)
        )

    @property
    def loud(self) -> bool:
        return bool(self._flagged) and not self.reviewed

    @property
    def high(self) -> bool:
        return any(f.severity == HIGH for f in self.findings)

    def note(self) -> str:
        """The flag note: ``Audit:`` then every LOUD finding, bounded to ``NOTE_MAX``."""
        parts = [f"{f.check}: {f.detail}" for f in self.findings if f.severity != INFO]
        text = f"{NOTE_PREFIX} " + " | ".join(parts)
        return text if len(text) <= NOTE_MAX else text[: NOTE_MAX - 1] + "…"


# --- the pure checks -------------------------------------------------------------------------------------------------


def _bounds(text: str, offset: int, length: int, reach: int = 1280) -> tuple[int, int]:
    """The sentence around ``text[offset:offset + length]``: ``(start, end)``, looking back at most ``reach``."""
    ends = [m.end() for m in _SENTENCE_END_RE.finditer(text, max(0, offset - reach), offset)]
    start = ends[-1] if ends else max(0, offset - reach)
    nxt = _SENTENCE_END_RE.search(text, offset + length)
    return start, (nxt.end() if nxt else len(text))


def ratio_change_sentence(text: str) -> str | None:
    """The first sentence that changes the ADS ratio (the rule above ``_CHANGE_WORD_RE``), whitespace collapsed, or
    None."""
    for m in _CHANGE_WORD_RE.finditer(text):
        start, end = _bounds(text, m.start(), len(m.group(0)))
        if end - start > 2000:
            continue  # a run-on block (a table), not a sentence
        s = text[start:end]
        if not _DEPOSITARY_RE.search(s):
            continue
        if (_RATIO_WORD_RE.search(s) and _ANY_NUMBER_RE.search(s)) or _REPRESENTS_NUMBER_RE.search(
            s
        ):
            return re.sub(r"\s+", " ", s).strip()
    return None


def _sentence(text: str, offset: int, length: int, cap: int = 320) -> str:
    """The sentence around ``text[offset:offset + length]``, whitespace collapsed, at most ``cap`` characters."""
    start, end = _bounds(text, offset, length, reach=cap * 4)
    if end - start > cap * 2:  # a run-on "sentence" (a table): keep a window around the match
        start, end = max(start, offset - cap // 3), min(end, offset + length + cap // 2)
    s = re.sub(r"\s+", " ", text[start:end]).strip()
    return s if len(s) <= cap else s[: cap - 1] + "…"


def ads_one_findings(
    text: str | None, *, has_f6: bool, cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG
) -> Finding:
    """``ads-one-unproven`` for a value stored as ADS ratio 1 ``known``, over the CLEANED filing text (None: not
    cached, the finding stands without its evidence). HIGH on a fraction word, a ratio-change sentence, a
    parenthesized number other than 1 in the evidence, or a registration-table row as the only statement.
    """
    if text is None:
        return Finding(
            "ads-one-unproven", NORMAL, "ADS ratio 1 stored as known; the filing is not cached"
        )
    m = ann._COVER_INSTRUCTION_RE.search(text) or ann._COVER_INSTRUCTION_ALT_RE.search(text)
    cue = m.start() if m else len(text)
    # the statements the reader finds (W4's reading; its hits do not depend on the count's date)
    hits = ann._detect_ads_ratio(text, cue, has_f6, cfg, date.max).hits
    why: list[str] = []
    best = next((h for h in hits if h[2] is not None), hits[0] if hits else None)
    quote = _sentence(text, best[1], len(best[0])) if best else ""
    if best is not None:
        if _FRACTION_RE.search(best[0]) or _FRACTION_RE.search(quote):
            why.append("a fraction word")
        nums = {int(n.replace(",", "")) for n in _PAREN_INT_RE.findall(best[0])}
        if nums - {1}:
            why.append(f"parenthesized {', '.join(str(n) for n in sorted(nums - {1}))}")
    change = ratio_change_sentence(text)
    if change:
        cut = change if len(change) <= 320 else change[:319] + "…"
        why.append(f'a ratio-change sentence: "{cut}"')
    prose = [
        h
        for arm in (ann._ADS_ARM_A, ann._ADS_ARM_C, ann._ADS_ARM_D)
        for h in arm.finditer(text)
        if re.search(r"ADS|ADR|American [Dd]epositar", h.group(0))
        and not text[max(0, h.start() - 8) : h.start()].lower().endswith("from ")
    ]
    if hits and not prose:
        why.append("only a registration-table row states it")
    if not hits:
        detail = "ADS ratio 1 stored as known; no ratio statement found in the filing"
        return Finding("ads-one-unproven", HIGH, detail)
    detail = f'ADS ratio 1 stored as known; evidence: "{quote}"'
    if why:
        return Finding("ads-one-unproven", HIGH, f"{detail}; HIGH: {'; '.join(why)}")
    return Finding("ads-one-unproven", NORMAL, detail)


def cover_counts(text: str, cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG) -> list[float] | None:
    """The counts an annual cover prints after its instruction (the extractor's own regexes), or None when the
    instruction is not found."""
    m = ann._COVER_INSTRUCTION_RE.search(text) or ann._COVER_INSTRUCTION_ALT_RE.search(text)
    if m is None:
        return None
    segment = text[m.end() : m.end() + cfg.annual_cover_segment_chars]
    return [float(re.sub(r"[,\s]", "", n.group(0))) for n in ann._COUNT_RE.finditer(segment)]


def statement_rows(
    companyfacts: Mapping[str, Any] | None, on: date
) -> list[tuple[str, float, float]]:
    """The companyfacts statement share counts (``_STATEMENT_TAGS``) dated ``on``: ``(tag, value, precision)``, the
    precision from ``statement_precision``."""
    facts = (companyfacts or {}).get("facts", {})
    out: list[tuple[str, float, float]] = []
    for ns, concept in _STATEMENT_TAGS:
        units = facts.get(ns, {}).get(concept, {}).get("units", {})
        for unit_rows in units.values():
            for r in unit_rows:
                if r.get("end") == on.isoformat() and r.get("val") is not None:
                    v = float(r["val"])
                    out.append((f"{ns}:{concept}", v, statement_precision(v, r.get("decimals"))))
    return sorted(set(out))


def statement_precision(value: float, decimals: Any = None) -> float:
    """The place a statement figure is rounded at: ``10 ** -decimals`` when the row states a negative ``decimals``
    (zero, a positive one or ``INF`` is exact), else a whole figure ending in three or more zeros is read as rounded
    at its last nonzero place (ARM's 1,064,000,000: millions), else exact (1)."""
    if decimals is not None:
        try:
            d = int(decimals)
        except (TypeError, ValueError):
            return 1.0  # INF: exact
        return float(10**-d) if d < 0 else 1.0
    if value != int(value):
        return 1.0
    n, zeros = int(abs(value)), 0
    while n and n % 10 == 0:
        n //= 10
        zeros += 1
    return float(10**zeros) if zeros >= 3 else 1.0


def statement_agrees(value: float, figure: float, precision: float) -> bool:
    """Does ``value`` round to ``figure`` at the statement's precision? A gap inside the rounding is agreement."""
    if precision <= 1:
        return value == figure
    return abs(value - figure) <= precision / 2


def _is_otc_adr_shape(ticker: str | None, exchange: str | None) -> bool:
    t = (ticker or "").upper()
    ex = (exchange or "").upper()
    return len(t) == 5 and t.isalpha() and t.endswith("Y") and (not ex or ex.startswith("OTC"))


def audit_value(
    row: AuditRow,
    *,
    text: str | None,
    companyfacts: Mapping[str, Any] | None,
    companyfacts_known: bool,
    annual: bool,
    has_f6: bool,
    exchange: str | None,
    note: str | None,
    decision: str | None,
    has_candidate: bool,
    today: date,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
) -> list[Finding]:
    """Every check over one standing value. PURE: the caller reads the cache and the database. ``text`` is the
    CLEANED filing (None: not cached); ``companyfacts_known``: companyfacts was read (a document or a cached 404;
    False: not cached); ``annual``: the cited filing is a 20-F or 40-F; ``decision``: the action of the standing
    steward decision that wrote this value (``approve`` / ``correct``), else None. A steward's correction differs
    from the cover by design, so ``value-not-in-passage`` is never raised on one."""
    out: list[Finding] = []
    value = float(row.value)
    if row.ads_ratio_status == "known" and row.ads_ratio is not None and float(row.ads_ratio) == 1:
        out.append(ads_one_findings(text, has_f6=has_f6, cfg=cfg))
    if (
        row.source == ANNUAL_COVER_SOURCE
        and row.ads_ratio_status is None
        and _is_otc_adr_shape(row.ticker, exchange)
    ):
        out.append(
            Finding(
                "adr-suspected-1to1",
                NORMAL,
                f"HEURISTIC: {row.ticker} has an OTC ADR's shape (five letters ending in Y) and prices 1:1 with no "
                "ADS status",
            )
        )
    printed = cover_counts(text, cfg) if (text is not None and annual) else None
    if (
        printed is not None
        and len(printed) > 1
        and value == printed[0]
        and printed[0]
        != sum(printed[1:])  # the first is the total of the rest (HSAI): no class taken alone
    ):
        out.append(
            Finding(
                "first-of-multi-class",
                NORMAL,
                f"the value is the first of {len(printed)} counts the cover prints: "
                + ", ".join(f"{p:,.0f}" for p in printed),
            )
        )
    if note and any(s in note for s in _CLASS_SUM_NOTES):
        out.append(
            Finding(
                "class-sum-unweighted",
                NORMAL,
                "a sum of share classes, every class weighted 1 (its note says so)",
            )
        )
    if annual:
        if not companyfacts_known:
            pass  # UNAUDITED: the caller lists companyfacts as not cached
        else:
            rows = statement_rows(companyfacts, row.valid_from)
            if not rows:
                out.append(
                    Finding(
                        "no-statement-crosscheck",
                        NORMAL,
                        f"no companyfacts statement share count dated {row.valid_from.isoformat()}"
                        + ("" if companyfacts is not None else " (companyfacts has no document)"),
                    )
                )
            elif not any(statement_agrees(value, v, p) for _, v, p in rows):
                tag, v, p = min(rows, key=lambda r: abs(r[1] - value))
                at = f", rounded at {p:,.0f}" if p > 1 else ""
                out.append(
                    Finding(
                        "statement-disagrees",
                        NORMAL,
                        f"{tag} {v:,.0f}{at} vs the value {value:,.0f} (gap {value - v:+,.0f})",
                    )
                )
    corrected = decision == "correct"
    if corrected:
        pass  # a correction is the steward's own figure: the cover not printing it is the point
    elif annual and note and "companyfacts count" in note and _CF_CHOSEN_NOTE in note:
        out.append(
            Finding(
                "value-not-in-passage",
                NORMAL,
                "companyfacts' count was CHOSEN over the cover: the located passage does not show it",
            )
        )
    elif annual and printed is not None and value not in printed and sum(printed) != value:
        out.append(
            Finding(
                "value-not-in-passage",
                NORMAL,
                "the cover prints "
                + (", ".join(f"{p:,.0f}" for p in printed) or "no count")
                + f", not {value:,.0f}",
            )
        )
    elif annual and text is not None and printed is None and row.source == ANNUAL_COVER_SOURCE:
        out.append(
            Finding(
                "value-not-in-passage",
                NORMAL,
                "the cover instruction is not found in the cited filing",
            )
        )
    age = (today - row.valid_from).days
    if age > STALE_DAYS:
        out.append(
            Finding(
                "stale-18m",
                NORMAL,
                f"as of {row.valid_from.isoformat()}, {age} days before {today.isoformat()}",
            )
        )
    if ratifier_kind(row.ratified_by) == "carried" and decision is None and not has_candidate:
        out.append(
            Finding(
                "carried-v1",
                NORMAL,
                "a V1 value carried over: no steward decision and no candidate of its filing",
            )
        )
    if (
        ratifier_kind(row.ratified_by) == "machine"
        and row.source == QUARTERLY_COVER_SOURCE
        and note
        and note.startswith(_SINGLE_SOURCE_NOTE)
    ):
        out.append(
            Finding(
                "single-source-auto",
                INFO,
                "a periodic AUTO value from the companyfacts cover tag alone (no second source)",
            )
        )
    return out


# --- the run (reads the database read-only and the cache) -----------------------------------------------------------


def _read_json(client: RecordingClient, key: str) -> tuple[dict | None, str | None]:
    """``(document, None)``; ``(None, None)`` for a cached 404; ``(None, reason)`` when not cached / unreadable."""
    try:
        return json.loads(client.get_text("", key)), None
    except CachedNotFound:
        return None, None
    except (CacheMiss, InvalidBody, ValueError) as exc:
        return None, f"{key} not cached" if isinstance(exc, CacheMiss) else f"{key} unreadable"


def _form_of(subs: Mapping[str, Any] | None, accession: str | None) -> str | None:
    recent = ((subs or {}).get("filings") or {}).get("recent") or {}
    for acc, form in zip(recent.get("accessionNumber") or [], recent.get("form") or []):
        if acc == accession:
            return form
    return None


@dataclass
class AuditReport:
    today: date
    rows: list[AuditRow]
    database: str
    cache_dir: str
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def loud(self) -> list[AuditRow]:
        return sorted(
            (r for r in self.rows if r.loud),
            key=lambda r: (not r.high, r.ticker or "", str(r.security_id)),
        )


def audit(
    conn: psycopg.Connection,
    *,
    today: date,
    cache_dir: Path,
    tickers: Iterable[str] = (),
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
) -> AuditReport:
    """Every share count shown on ``today`` (data tenant; ``tickers`` scopes it), audited. Read-only: the caller passes
    a read-only connection; the cache is read through a cache-only ``RecordingClient``."""
    ids = list(repo.companies_with_platform_rows(conn))
    masters = repo.master_rows(conn, ids)
    want = {t.strip().upper() for t in tickers if t.strip()}
    if want:
        ids = [s for s in ids if (masters.get(s, {}).get("ticker") or "").upper() in want]
    states = read_states(conn, ids, "shares_outstanding", asof=today)
    shown = {sid: st.value for sid, st in states.items() if st.value is not None}
    decided = {
        d["fact_id"]: d["action"]
        for d in repo.closing_decisions_for_companies(conn, list(shown))
        if d["fact_id"] is not None and not d["undone"]
    }
    client = RecordingClient(cache_dir=cache_dir)
    rows: list[AuditRow] = []
    for sid, v in sorted(
        shown.items(), key=lambda kv: (masters.get(kv[0], {}).get("ticker") or "", str(kv[0]))
    ):
        m = masters.get(sid, {})
        row = AuditRow(
            security_id=sid,
            ticker=m.get("ticker"),
            fact_id=v["id"],
            value=float(v["shares"]),
            valid_from=v["valid_from"],
            source=v.get("source"),
            source_ref=v.get("source_ref"),
            ratified_by=v.get("ratified_by"),
            ads_ratio=ads.ratio_float(v),
            ads_ratio_status=v.get("ads_ratio_status"),
        )
        cik = m.get("cik")
        cik_n = int(cik) if cik and str(cik).strip().isdigit() else None
        text = None
        key = doc_cache_key(row.source_ref)
        if key is None:
            row.unaudited.append("the value cites no EDGAR filing document")
        else:
            try:
                text = clean_filing_text(client.get_text(row.source_ref or "", key))
            except (CacheMiss, InvalidBody):
                row.unaudited.append(f"{key} not cached")
        subs = cf = None
        cf_known = False
        if cik_n is None:
            row.unaudited.append("no CIK")
        else:
            subs, why = _read_json(client, f"submissions/CIK{cik_n:010d}.json")
            if why:
                row.unaudited.append(why)
            cf, why = _read_json(client, f"companyfacts/CIK{cik_n:010d}.json")
            cf_known = why is None
            if why:
                row.unaudited.append(why)
        form = _form_of(subs, accession_of(row.source_ref))
        annual = form in ("20-F", "40-F") or row.source == ANNUAL_COVER_SOURCE
        forms = ((subs or {}).get("filings") or {}).get("recent", {}).get("form") or []
        has_candidate = False
        if ratifier_kind(row.ratified_by) == "carried" and v["id"] not in decided:
            has_candidate = any(
                c.get("source_ref") == row.source_ref
                for c in repo.candidates_for(conn, sid, "shares_outstanding", limit=200)
            )
        row.findings = audit_value(
            row,
            text=text,
            companyfacts=cf,
            companyfacts_known=cf_known,
            annual=annual,
            has_f6=any(str(f).startswith("F-6") for f in forms),
            exchange=m.get("exchange"),
            note=v.get("note"),
            decision=decided.get(v["id"]),
            has_candidate=has_candidate,
            today=today,
            cfg=cfg,
        )
        rows.append(row)
    conn.rollback()
    counts = Counter(f.check for r in rows for f in r.findings)
    counts["values"] = len(rows)
    counts["loud_values"] = sum(r.loud for r in rows)
    counts["reviewed_values"] = sum(r.reviewed for r in rows)
    counts["unaudited_values"] = sum(bool(r.unaudited) for r in rows)
    counts["live_fetches"] = client.live_fetches
    return AuditReport(
        today=today,
        rows=rows,
        database=f"{conn.info.dbname}@{conn.info.host}",
        cache_dir=str(cache_dir),
        counts=dict(counts),
    )


# --- the report -----------------------------------------------------------------------------------------------------


def _cell(x: Any) -> str:
    return str(x if x not in (None, "") else "-").replace("|", "/").replace("\n", " ")


def _value_text(r: AuditRow) -> str:
    if r.ads_ratio_status == "known":
        ads_text = f" (ADS {r.ads_ratio}:1)"
    elif r.ads_ratio_status == "unread":
        ads_text = " (ADS unread)"
    elif r.ads_ratio_status == "terminated":
        ads_text = " (ADR terminated)"
    else:
        ads_text = ""
    return f"{r.value:,.0f}{ads_text}"


def render_markdown(rep: AuditReport) -> str:
    c = rep.counts
    totals = ("values", "loud_values", "reviewed_values", "unaudited_values", "live_fetches")
    checks = sorted(k for k in c if k not in totals)
    lines = [
        f"# Verify audit: standing share counts on {rep.today.isoformat()}",
        "",
        f"- database: {rep.database}",
        f"- cache: {rep.cache_dir}",
        f"- values audited: {c.get('values', 0):,}; LOUD: {c.get('loud_values', 0):,}; reviewed by the steward "
        f"(structural only): {c.get('reviewed_values', 0):,}; UNAUDITED (not cached): "
        f"{c.get('unaudited_values', 0):,}",
        f"- single-source-auto (not loud; in the CSV): {c.get('single-source-auto', 0):,}",
        f"- live SEC fetches: {c.get('live_fetches', 0)}",
        "- findings: " + (", ".join(f"{k} {c[k]:,}" for k in checks) or "none"),
        "",
        f"## LOUD ({len(rep.loud)})",
        "",
        "| severity | ticker | value | as of | set by | findings |",
        "|---|---|---|---|---|---|",
    ]
    for r in rep.loud:
        found = "; ".join(f"{f.check}: {f.detail}" for f in r.findings if f.severity != INFO)
        lines.append(
            "| "
            + " | ".join(
                _cell(x)
                for x in (
                    "HIGH" if r.high else "normal",
                    r.ticker,
                    _value_text(r),
                    r.valid_from.isoformat(),
                    r.ratified_by,
                    found,
                )
            )
            + " |"
        )
    if not rep.loud:
        lines.append("| none | | | | | |")
    reviewed = [r for r in rep.rows if r.reviewed]
    lines += [
        "",
        f"## Reviewed by the steward; structural findings ({len(reviewed)})",
        "",
        "| ticker | value | as of | set by | findings |",
        "|---|---|---|---|---|",
    ]
    for r in reviewed:
        found = "; ".join(f"{f.check}: {f.detail}" for f in r.findings if f.severity != INFO)
        lines.append(
            "| "
            + " | ".join(
                _cell(x)
                for x in (r.ticker, _value_text(r), r.valid_from.isoformat(), r.ratified_by, found)
            )
            + " |"
        )
    if not reviewed:
        lines.append("| none | | | | |")
    un = [r for r in rep.rows if r.unaudited]
    lines += ["", f"## UNAUDITED ({len(un)})", ""]
    lines += [f"- {r.ticker}: {'; '.join(r.unaudited)}" for r in un] or ["- none"]
    return "\n".join(lines) + "\n"


def render_csv(rep: AuditReport) -> str:
    import csv
    import io

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        [
            "ticker",
            "security_id",
            "fact_id",
            "value",
            "ads_ratio",
            "ads_ratio_status",
            "as_of",
            "source",
            "set_by",
            "loud",
            "severity",
            "checks",
            "findings",
            "unaudited",
            "source_ref",
        ]
    )
    for r in rep.rows:
        w.writerow(
            [
                r.ticker,
                r.security_id,
                r.fact_id,
                f"{r.value:.0f}",
                r.ads_ratio if r.ads_ratio is not None else "",
                r.ads_ratio_status or "",
                r.valid_from.isoformat(),
                r.source or "",
                r.ratified_by or "",
                "yes" if r.loud else "",
                (
                    "high"
                    if r.high
                    else (
                        "normal"
                        if r.loud
                        else ("reviewed" if r.reviewed else ("info" if r.findings else ""))
                    )
                ),
                ";".join(f.check for f in r.findings),
                " | ".join(f"{f.check}: {f.detail}" for f in r.findings),
                "; ".join(r.unaudited),
                r.source_ref or "",
            ]
        )
    return buf.getvalue()


def to_json(rep: AuditReport) -> dict[str, Any]:
    return {
        "kind": "verify-audit",
        "today": rep.today.isoformat(),
        "database": rep.database,
        "cache_dir": rep.cache_dir,
        "counts": rep.counts,
        "rows": [
            {
                "ticker": r.ticker,
                "security_id": str(r.security_id),
                "fact_id": str(r.fact_id),
                "value": r.value,
                "ads_ratio": float(r.ads_ratio) if r.ads_ratio is not None else None,
                "ads_ratio_status": r.ads_ratio_status,
                "as_of": r.valid_from.isoformat(),
                "source": r.source,
                "source_ref": r.source_ref,
                "set_by": r.ratified_by,
                "loud": r.loud,
                "reviewed": r.reviewed,
                "high": r.high,
                "findings": [f.__dict__ for f in r.findings],
                "unaudited": r.unaudited,
            }
            for r in rep.rows
        ],
    }


# --- apply: one flag per LOUD value ----------------------------------------------------------------------------------


@dataclass
class ApplyResult:
    raised: list[str] = field(default_factory=list)
    skipped_open: list[str] = field(default_factory=list)
    skipped_changed: list[str] = field(default_factory=list)


def apply_flags(
    connect_fn: Callable[[], psycopg.Connection],
    rep: AuditReport,
    *,
    steward_user_id: UUID,
    should_stop: Callable[[], str | None] = lambda: None,
) -> tuple[ApplyResult, str | None]:
    """One ``value_flag`` per LOUD value, as ``steward_user_id`` (see the module docstring), one commit each.
    ``should_stop`` (the nightly window, a pass) is checked before each flag; ``(result, the stop reason)``.
    """
    from platform_values import flags
    from repositories import value_flag_repo

    res = ApplyResult()
    conn = connect_fn()
    try:
        for r in rep.loud:
            why = should_stop()
            if why is not None:
                return res, why
            label = r.ticker or str(r.security_id)
            conn.rollback()
            if any(o["shares"] > 0 for o in value_flag_repo.open_counts(conn, [r.security_id])):
                res.skipped_open.append(label)
                conn.rollback()
                continue
            try:
                raised = flags.raise_flag(
                    conn,
                    user_id=steward_user_id,
                    security_id=r.security_id,
                    value_type="shares_outstanding",
                    note=r.note(),
                    charge=lambda: True,  # no allowance: the steward's audit, not a user's flag
                )
            except flags.FlagConflict:
                conn.rollback()
                res.skipped_open.append(label)
                continue
            if raised.flag.get("seen_fact_id") != r.fact_id:
                conn.rollback()  # the value changed since the audit read it: nothing written
                res.skipped_changed.append(label)
                continue
            conn.commit()
            res.raised.append(label)
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
    return res, None


__all__ = [
    "HIGH",
    "INFO",
    "NORMAL",
    "NOTE_PREFIX",
    "STALE_DAYS",
    "ApplyResult",
    "AuditReport",
    "AuditRow",
    "Finding",
    "ads_one_findings",
    "apply_flags",
    "audit",
    "audit_value",
    "cover_counts",
    "render_csv",
    "render_markdown",
    "statement_rows",
    "to_json",
]
