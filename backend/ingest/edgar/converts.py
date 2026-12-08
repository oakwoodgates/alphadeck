"""Deterministic convertible-note term extraction from EDGAR 8-Ks (the dilution overhang's facts).

The platform READS the filing — it never takes a number from a model (invariant #3 / CALL_LOGIC §8).
Convertible-note offering/closing 8-Ks and their pricing press releases use regular, boilerplate
phrasing ("$X aggregate principal amount of Y% convertible senior notes due ZZZZ", "initial conversion
rate of N shares per $1,000", "conversion price of approximately $P", ...), so the terms come out via
plain regex. This is the FIRST BRICK of the SEC filing-intelligence capability — tuned to this filing
class; generalizing across every dilution flavor/name is deferred.
"""

from __future__ import annotations

import html as _html
import logging
import re
from datetime import date, datetime
from uuid import UUID

import psycopg
from psycopg.types.json import Json
from pydantic import BaseModel

from db.bitemporal import append_fact
from db.change_stamp import mark_changed
from db.session import DEFAULT_TENANT_ID
from domain.settings import get_settings

# Scoped logger so a skipped/failed filing during a convert scan is VISIBLE in the logs (it propagates to
# the root handler), mirroring the discovery path — a tolerated skip is never silent.
_log = logging.getLogger("alphadeck.ingest.converts")


class ConvertTerms(BaseModel):
    """Convertible-note terms parsed from the filing — the structured facts behind a dilution signal."""

    principal_total_usd: float  # the definitive total (after any greenshoe)
    coupon_pct: float
    maturity_date: date
    conversion_rate: float  # shares per $1,000 principal
    conversion_price_usd: float
    base_principal_usd: float | None = None
    greenshoe_usd: float | None = None
    greenshoe_exercised_date: date | None = None
    issued_date: date | None = None
    max_conversion_shares: int | None = None  # ceiling at the make-whole max rate (the worst case)
    conversion_premium_pct: float | None = None  # over the reference price (pricing release only)
    reference_price_usd: float | None = None  # the pre-deal close (pricing release only)
    reference_date: date | None = None
    cap_price_usd: float | None = None
    cap_premium_pct: float | None = None
    capped_call_cost_usd: float | None = None
    redeemable_on_or_after: date | None = None


# Regular convert-8-K / pricing-release phrasing. From the issuance/closing 8-K unless noted (pricing).
_RE_TOTAL = r"Company issued \$([\d.,]+)\s*million aggregate principal"
_RE_COUPON = r"million principal amount of ([\d.]+)% Convertible Senior Notes"
_RE_MATURITY = r"Notes will mature on (\w+ \d{1,2}, \d{4})"
_RE_CONV_RATE = r"initial conversion rate is ([\d.]+) shares"
_RE_CONV_PRICE = r"initial conversion price of approximately \$([\d.]+)"
_RE_BASE = r"aggregate of \$([\d.,]+)\s*million principal amount of [\d.]+% Convertible"
_RE_GREENSHOE = r"additional \$([\d.,]+)\s*million aggregate principal"
_RE_GREENSHOE_DATE = r"exercised in full on (\w+ \d{1,2}, \d{4})"
_RE_ISSUED = r"On (\w+ \d{1,2}, \d{4}), the Company issued"
_RE_MAX_SHARES = r"([\d,]{6,}) shares[^.]*?may be issued upon conversion"
_RE_CAP_PRICE = r"cap price of the Capped Call Transactions is initially approximately \$([\d.]+)"
_RE_CAP_PREMIUM = r"premium of ([\d.]+)% over the last reported sale price"
_RE_CAP_COST = r"cost of the Capped Call Transactions was approximately \$([\d.,]+)\s*million"
_RE_REF_DATE = r"premium of [\d.]+% over the last reported sale price[^.]*?on (\w+ \d{1,2}, \d{4})"
_RE_REDEEM = r"redeem[^.]*?on or after (\w+ \d{1,2}, \d{4})"
_RE_CONV_PREMIUM = r"conversion price represents a premium of approximately ([\d.]+)%"  # pricing
_RE_REF_PRICE = r"last reported sale price of \$([\d.]+) per share"  # pricing


# The stripper's three steps, each the same as one plain ``re.sub`` but LINEAR in the input. The plain subs
# (``(?is)<(script|style).*?</\1>``, ``<[^>]+>``, ``(?is)<ix:header\b.*?</ix:header\s*>``) rescan to the end of the
# text from every opening that has no close after it, so a document of unclosed ``<style`` or stray ``<`` took
# minutes (2 MB: 48 to 68 s). Each step below gives byte-identical output (``tests/ingest/test_strip_linear.py``
# compares them with the plain subs on every recorded fixture and on generated inputs): an opening with no close
# after it can never match, and neither can any later opening of that kind, so the scan stops trying there.
_SCRIPT_STYLE_OPEN = re.compile(r"(?i)<(script|style)")
_SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style).*?</\1>")
_TAG_RE = re.compile(r"<[^>]+>")
# An inline-XBRL document's hidden header: the ``ix:hidden`` facts and the ``ix:resources`` contexts, which no reader
# of the printed page sees.
_IX_HEADER_RE = re.compile(r"(?is)<ix:header\b.*?</ix:header\s*>")
_IX_HEADER_CLOSE = re.compile(r"(?i)</ix:header\s*>")


def _drop_script_style(html: str) -> str:
    """``re.sub(r"(?is)<(script|style).*?</\1>", " ", html)``, linear: an opening whose close (its own name, any
    case) does not follow is skipped, and once a name has no close left every later opening of it is skipped at once.
    """
    out: list[str] = []
    last = pos = 0
    dead: set[str] = set()  # names with no close after the place they were last looked for
    while True:
        m = _SCRIPT_STYLE_OPEN.search(html, pos)
        if m is None:
            break
        name = m.group(1)
        if name.lower() in dead:
            pos = m.start() + 1
            continue
        # a cheap test first: no close of this name in any case fold after the opening means no match here or later.
        # When one exists the match itself runs from this opening (the backreference's own case rule, which is
        # narrower than a case-insensitive literal: "</ſcript>" is not a close of "<script"), and stops at its close
        end = None
        if re.compile("(?i)</" + re.escape(name) + ">").search(html, m.end()) is not None:
            whole = _SCRIPT_STYLE_RE.match(html, m.start())
            end = None if whole is None else whole.end()
        if end is None:  # no close after here: none after any later opening of this name either
            dead.add(name.lower())
            pos = m.start() + 1
            continue
        out.append(html[last : m.start()])
        out.append(" ")
        last = pos = end
    out.append(html[last:])
    return "".join(out)


def _drop_tags(t: str) -> str:
    """``re.sub(r"<[^>]+>", " ", t)``, linear: no ``<`` after the last ``>`` can match, so only the text up to it is
    scanned (inside it every ``<`` meets a ``>``, and a match never reaches past the first one)."""
    last = t.rfind(">")
    if last < 0:
        return t
    return _TAG_RE.sub(" ", t[: last + 1]) + t[last + 1 :]


def _drop_ix_header(html: str) -> str:
    """``_IX_HEADER_RE.sub(" ", html)``, linear: no opening after the last close can match, and a match never reaches
    past it, so only the text up to the last close's end is scanned."""
    end = -1
    for close in _IX_HEADER_CLOSE.finditer(html):
        end = close.end()
    if end < 0:
        return html
    return _IX_HEADER_RE.sub(" ", html[:end]) + html[end:]


def clean_filing_text(html: str) -> str:
    """Strip an EDGAR HTML filing to flat, single-spaced text for regex extraction."""
    t = _drop_tags(_drop_script_style(html))
    return re.sub(r"\s+", " ", _html.unescape(t)).strip()


def visible_text(html: str) -> str:
    """``clean_filing_text`` of what the printed page shows: the inline-XBRL header (hidden facts, contexts) dropped.
    A located passage is cut from this text, so it quotes the page a person can check, never the hidden dump (VPG's
    cover passage was "12,297,543 12,256,197 ... 1,022,887", its hidden facts, steward issue S12).
    """
    return clean_filing_text(_drop_ix_header(html))


def _one(text: str, pattern: str, field: str) -> str:
    m = re.search(pattern, text, re.IGNORECASE)
    if not m:
        raise ValueError(f"convert parse: could not extract {field}")
    return m.group(1)


def _opt(text: str, pattern: str) -> str | None:
    m = re.search(pattern, text, re.IGNORECASE)
    return m.group(1) if m else None


def _usd_m(s: str | None) -> float | None:
    return round(float(s.replace(",", "")) * 1_000_000, 2) if s else None


def _md(s: str | None) -> date | None:
    return datetime.strptime(s, "%B %d, %Y").date() if s else None  # "June 1, 2032"


def parse_convert_terms(issuance_text: str, pricing_text: str = "") -> ConvertTerms:
    """Parse the definitive deal from the issuance/closing 8-K, enriched by the pricing press release
    (the conversion premium + reference price live only there). Pure + deterministic; raises if the
    core terms aren't present (i.e. this isn't a recognized convert 8-K).
    """
    i, p = issuance_text, pricing_text
    return ConvertTerms(
        principal_total_usd=_usd_m(_one(i, _RE_TOTAL, "principal_total")),
        coupon_pct=float(_one(i, _RE_COUPON, "coupon")),
        maturity_date=_md(_one(i, _RE_MATURITY, "maturity")),
        conversion_rate=float(_one(i, _RE_CONV_RATE, "conversion_rate")),
        conversion_price_usd=float(_one(i, _RE_CONV_PRICE, "conversion_price")),
        base_principal_usd=_usd_m(_opt(i, _RE_BASE)),
        greenshoe_usd=_usd_m(_opt(i, _RE_GREENSHOE)),
        greenshoe_exercised_date=_md(_opt(i, _RE_GREENSHOE_DATE)),
        issued_date=_md(_opt(i, _RE_ISSUED)),
        max_conversion_shares=int(s.replace(",", "")) if (s := _opt(i, _RE_MAX_SHARES)) else None,
        cap_price_usd=float(s) if (s := _opt(i, _RE_CAP_PRICE)) else None,
        cap_premium_pct=float(s) if (s := _opt(i, _RE_CAP_PREMIUM)) else None,
        capped_call_cost_usd=_usd_m(_opt(i, _RE_CAP_COST)),
        reference_date=_md(_opt(i, _RE_REF_DATE)),
        redeemable_on_or_after=_md(_opt(i, _RE_REDEEM)),
        conversion_premium_pct=float(s) if (s := _opt(p, _RE_CONV_PREMIUM)) else None,
        reference_price_usd=float(s) if (s := _opt(p, _RE_REF_PRICE)) else None,
    )


def ingest_convert_terms(
    conn: psycopg.Connection,
    security_id: UUID,
    terms: ConvertTerms,
    accession: str,
    *,
    shares_outstanding: float | None = None,
    shares_outstanding_ref: str | None = None,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    recorded_at=None,
) -> UUID:
    """Append parsed convert terms to fact_dilution (append-only; the caller owns the transaction).

    ``shares_outstanding`` (with its ``_ref`` provenance) is the seeded basis for the % overhang.
    """
    if terms.issued_date is None:
        raise ValueError("convert ingest: terms.issued_date (the fact's valid_from) is required")
    values: dict = {
        "tenant_id": tenant_id,
        "security_id": security_id,
        "instrument_kind": "convertible_notes",
        "accession": accession,
        "principal_total_usd": terms.principal_total_usd,
        "shares_outstanding": shares_outstanding,
        "shares_outstanding_ref": shares_outstanding_ref,
        "terms": Json(terms.model_dump(mode="json")),
        "valid_from": terms.issued_date,
    }
    if recorded_at is not None:
        values["recorded_at"] = recorded_at
    fid = append_fact(conn, "fact_dilution", values)
    # written outside the company write lock: move the company's change stamp (the dashboards' cache)
    mark_changed(conn, [security_id])
    return fid


def _filing_doc_url(cik: str | int, accession: str, doc: str) -> str:
    return f"{get_settings().sec_archives_base}/{int(cik)}/{accession.replace('-', '')}/{doc}"


def _is_convert_issuance(text: str) -> bool:
    """A convert ISSUANCE/closing 8-K (the definitive deal) — distinct from the pricing announcement,
    which says 'announced the pricing', not 'the Company issued'."""
    low = text.lower()
    return (
        "convertible senior notes" in low
        and "aggregate principal amount" in low
        and "the company issued" in low
    )


class ConvertScanDegraded(RuntimeError):
    """Every 8-K a convert scan fetched FAILED (after ``polite_get``'s retries) — a SYSTEMATIC fault (EDGAR
    unreachable / throttled out), NOT "this company issued no convertibles". Returning ``None`` here would
    masquerade a fetch outage as a clean "no convert found" — the exact skip-and-count masking the Form 4
    tz-offset drop taught: a nonzero (or invisible) skip count is not proof the skips are benign. So the scan
    RAISES instead, and the caller sees the fault rather than a false-empty dilution read. (Mirrors
    ``ingest.edgar.fulltext.DiscoveryDegraded`` — degradation is LOUD, INVARIANT #9 rule 3/5.)
    """

    def __init__(self, cik: str | int, failed: int, scanned: int) -> None:
        self.cik, self.failed, self.scanned = cik, failed, scanned
        super().__init__(
            f"convert scan for CIK {cik} degraded: all {failed}/{scanned} 8-K fetches failed after retries"
        )


def _tolerable_fetch_error(e: Exception) -> bool:
    """Is ``e`` ONE filing's fetch failure (skip-and-count) rather than a SYSTEMIC fault?

    Tolerated: a single unreadable document — a live fetch that still failed after ``polite_get``'s 429/5xx
    retries (an ancient accession 404s, a transient network error) → ``httpx.HTTPError``. NOT tolerated
    (re-raised loud): ``CacheMiss`` (live disabled + not cached — hits every doc, not one), a missing
    User-Agent (``RuntimeError``), DB errors, anything unexpected. Mirrors the fetch half of
    ``pipeline.ingest_thesis._tolerable_filing_error``; the parse errors it also tolerates can't fire here —
    the filing is parsed OUTSIDE the fetch ``try`` and a malformed match is meant to propagate.
    """
    try:
        import httpx  # lazy, mirroring the clients — the package imports without it
    except ImportError:  # pragma: no cover — with httpx absent, no httpx error can have been raised
        return False
    return isinstance(e, httpx.HTTPError)


def discover_convert_issuance(
    client, cik: str | int, *, max_scan: int = 40
) -> tuple[ConvertTerms, str] | None:
    """Autonomously find a company's convertible-note ISSUANCE 8-K from just its CIK, and parse it.

    Scans recent 8-Ks (newest first) via the submissions API and returns (ConvertTerms, accession) for
    the first convert issuance found, else None. The platform finds the filing itself — no accession is
    handed in. Live/network (cache-first). The pricing-release enrichment (conversion premium +
    reference price) lives in a separate exhibit and is left to the seed/fixtures for now.

    FAIL-VISIBLE, never false-empty: one unreadable 8-K (``_tolerable_fetch_error``) is skipped-and-COUNTED
    with a warning, so a single bad filing can't abort the scan; a SYSTEMIC fault (``CacheMiss`` / missing
    UA / DB) re-raises immediately; and if EVERY fetched 8-K failed the scan raises ``ConvertScanDegraded``
    rather than returning ``None`` — a fetch outage must not read as "no convert issued" (the Form 4
    skip-and-count masking lesson; INVARIANT #9 rule 3/5).
    """
    from ingest.edgar.submissions import fetch_submissions

    recent = fetch_submissions(client, cik).get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    accns = recent.get("accessionNumber", [])
    docs = recent.get("primaryDocument", [])
    scanned = 0  # 8-Ks we ATTEMPTED to fetch (bounded by max_scan)
    fetch_failed = 0  # of those, how many failed the fetch (tolerated + counted)
    for form, accession, doc in zip(forms, accns, docs):
        if form != "8-K" or not doc:
            continue
        if scanned >= max_scan:
            break
        scanned += 1
        try:
            raw = client.get_text(_filing_doc_url(cik, accession, doc), f"forms/{accession}/{doc}")
        except Exception as e:
            # One unreadable filing is skipped-and-COUNTED (never silently); a systemic fault is re-raised.
            if not _tolerable_fetch_error(e):
                raise
            fetch_failed += 1
            _log.warning("convert-scan: 8-K %s fetch failed for CIK %s: %s", accession, cik, e)
            continue
        text = clean_filing_text(raw)
        if _is_convert_issuance(text):
            return parse_convert_terms(text), accession
    if scanned and fetch_failed == scanned:
        # EVERY fetched 8-K failed — systematic, not "no converts issued". Surface it; never a false-empty.
        raise ConvertScanDegraded(cik, fetch_failed, scanned)
    return None
