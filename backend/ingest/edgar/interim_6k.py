"""A foreign filer's newer share count, from the financial statements a 6-K tags.

A 20-F filer's cover count can be up to a year old. ``newest_tagged_6k`` picks a 6-K flagged
``isXBRL`` whose period end is newer than the count it would replace; an untagged 6-K is never
read: its counts carry no date. ``read_interim`` reads the tagged statement
counts at the period end; ``fetch_interim`` fetches at most ``interim_scan_max`` documents.
``interim_fact`` builds a ``Tier.FLAG`` candidate. No model (invariant #3).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from domain import ads
from domain.config import DEFAULT_EXTRACTOR_CONFIG, ExtractorConfig
from domain.extraction import ExtractedFact, LocatedPassage, Tier
from domain.settings import get_settings
from ingest.edgar import class_economics as ce
from ingest.edgar import cover_statements as cs
from ingest.edgar import inline_xbrl as ix
from ingest.edgar.ads_ratio import AdsReading
from ingest.edgar.client import EdgarClient
from ingest.edgar.converts import visible_text
from ingest.edgar.extract import (
    CLASS_ECONOMICS_CONFLICT,
    CLASS_ECONOMICS_UNREAD,
    CLASS_WEIGHTED,
    CLASS_ZERO_BY_DENIAL,
)
from ingest.edgar.filing_index import parse_is_xbrl

INTERIM_SOURCE = "interim-6k"
INTERIM_6K = "interim-6k"
INTERIM_ISSUED_ONLY = "interim-issued-only"
INTERIM_AFTER_FILING = "interim-after-filing"
INTERIM_COUNT_UNLOCATED = "interim-count-unlocated"
INTERIM_CLASSES_DIFFER = "interim-classes-differ"
# the 6-K's own text states an ADS ratio that is not the 20-F's (or one it cannot read): the row is
# UNREAD
ADS_RATIO_STALE = "ads-ratio-stale"
INTERIM_UNREAD = (
    "interim-unread"  # rides the 20-F candidate when a newer tagged 6-K could not be read
)

# one <DOCUMENT> of an accession's SGML header (the index headers, or a full submission): TYPE, SEQUENCE, FILENAME
_SGML_DOC_RE = re.compile(r"<TYPE>([^<\s]+)\s*<SEQUENCE>[^<]*<FILENAME>([^<\s]+)", re.I)
_HTM = (".htm", ".html")
_IX_HIDDEN_RE = re.compile(r"(?is)<ix:hidden\b.*?</ix:hidden\s*>")
# the class weights that make a single tagged total unusable: the 20-F weighed its classes unequally, or could not
_UNEQUAL_CLASSES = frozenset({CLASS_WEIGHTED, CLASS_ECONOMICS_UNREAD, CLASS_ECONOMICS_CONFLICT})
# the two documents read as one text for class terms (``annual_shares._NOTES_JOIN``)
_JOIN = ". \n"


@dataclass(frozen=True)
class TaggedSixK:
    """A 6-K whose submissions row says it carries XBRL: its accession, primary document, filing date, period end
    (``reportDate``) and SEC acceptance as listed."""

    accession: str
    primary_doc: str
    filed: date
    report_date: date
    accepted: str = ""


@dataclass(frozen=True)
class InterimCount:
    """One tagged count at the period end: its class key (``inline_xbrl.class_key``; "" for an undimensioned count),
    the member, the value, the figure as printed and the passage that shows it."""

    key: str
    member: str | None
    value: float
    shown: str
    passage: LocatedPassage

    @property
    def label(self) -> str:
        return ix.member_label(self.member)


@dataclass(frozen=True)
class InterimReading:
    """What one 6-K's statements tag at their period end. ``flags`` always holds ``interim-6k``; any other flag means
    the caller offers no value. ``outstanding`` and ``issued`` are per class, in document order."""

    filing: TaggedSixK
    source_ref: str
    period_end: date
    outstanding: tuple[InterimCount, ...]
    issued: tuple[InterimCount, ...]
    flags: tuple[str, ...]
    # the document's visible text, where the class terms are read
    text: str = ""

    @property
    def readable(self) -> bool:
        return bool(self.outstanding) and self.flags == (INTERIM_6K,)


# ---------------------------------------------------------------------------------------------------------------
# which 6-K
# ---------------------------------------------------------------------------------------------------------------


# why a tagged 6-K is passed over, named for the steward
SIX_K_UNDATED = (
    "a tagged 6-K with no readable filing date, period end or accession, so its count was not read"
)


def _iso(v: object) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None  # quiet: tagged_6ks passes over the filing and reports it


def tagged_6ks(
    submissions: dict[str, Any], *, dropped: list[tuple[str, date | None]] | None = None
) -> list[TaggedSixK]:
    """Every 6-K in the submissions ``recent`` arrays whose row says ``isXBRL``, with a readable filing date and
    period end, newest period end first (then newest filing). A 6-K/A is not read. ``dropped`` collects the
    accession ("" when blank) and filing date of each tagged one left out."""
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", []) or []

    def at(key: str, i: int) -> Any:
        arr = recent.get(key, []) or []
        return arr[i] if i < len(arr) else None

    out: list[TaggedSixK] = []
    for i, form in enumerate(forms):
        if form != "6-K" or parse_is_xbrl(at("isXBRL", i)) is not True:
            continue  # quiet: not a 6-K, or one with no tagged numbers
        filed, report = _iso(at("filingDate", i)), _iso(at("reportDate", i))
        if filed is None or report is None or not at("accessionNumber", i):
            if dropped is not None:
                dropped.append((str(at("accessionNumber", i) or ""), filed))
            continue
        out.append(
            TaggedSixK(
                accession=str(at("accessionNumber", i)),
                primary_doc=str(at("primaryDocument", i) or ""),
                filed=filed,
                report_date=report,
                accepted=str(at("acceptanceDateTime", i) or ""),
            )
        )
    return sorted(out, key=lambda f: (f.report_date, f.filed), reverse=True)


def newest_tagged_6k(
    submissions: dict[str, Any], *, after: date, dropped: list[str] | None = None
) -> TaggedSixK | None:
    """The tagged 6-K with the newest period end strictly after ``after`` (the date of the count it would replace),
    and not after its own filing date; None when there is none. ``dropped`` collects each tagged 6-K left out
    that may be newer: one filed on or before ``after`` cannot end a period past it."""
    left_out: list[tuple[str, date | None]] = []
    filings = tagged_6ks(submissions, dropped=left_out)
    if dropped is not None:
        dropped.extend(acc or "no accession" for acc, on in left_out if on is None or on > after)
    for f in filings:
        if f.report_date <= after:
            return None
        if f.report_date <= f.filed:
            return f
    return None


def document_candidates(header: str, primary_doc: str) -> list[str]:
    """The HTML documents to try, from the accession's SGML header (the ``-index-headers.html`` page, or a full
    submission's header): its EX-99 exhibits in the header's order, then the 6-K document itself. The header is read
    unescaped (the index page serves its tags HTML-escaped)."""
    docs = _SGML_DOC_RE.findall(html.unescape(header))
    ex99 = [n for t, n in docs if t.upper().startswith("EX-99") and n.lower().endswith(_HTM)]
    main = [n for t, n in docs if t.upper() == "6-K" and n.lower().endswith(_HTM)]
    if not main and primary_doc.lower().endswith(_HTM):
        main = [primary_doc]
    return list(dict.fromkeys([*ex99, *main]))


# ---------------------------------------------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------------------------------------------


def read_interim(raw: str, filing: TaggedSixK, source_ref: str) -> InterimReading | None:
    """The tagged counts of one 6-K document at its period end (``dei:DocumentPeriodEndDate``, else
    ``reportDate``), or None when it tags none there. Counts come from
    ``cover_statements.read_statement_counts`` with the ``ix:hidden`` block removed, so a hidden
    fact is never read. Any flag beside ``interim-6k`` means the caller offers no value."""
    ctx = ix.read_contexts(raw)
    period = ix.document_period_end(raw, ctx) or filing.report_date
    counts = cs.read_statement_counts(_IX_HIDDEN_RE.sub(" ", raw), period, source_ref)
    if not counts.outstanding and not counts.issued and not counts.conflicts:
        return None
    flags = [INTERIM_6K]
    if any(k not in counts.outstanding for k in counts.issued):
        flags.append(INTERIM_ISSUED_ONLY)
    if counts.conflicts:
        flags.append(cs.STATEMENT_COUNT_CONFLICT)
    if counts.unlocated:
        flags.append(INTERIM_COUNT_UNLOCATED)
    if period > filing.filed:
        flags.append(INTERIM_AFTER_FILING)

    def mine(c: cs.StatementCount) -> InterimCount:
        return InterimCount(c.key, c.member, c.value, c.shown, c.passage)

    return InterimReading(
        filing=filing,
        source_ref=source_ref,
        period_end=period,
        outstanding=tuple(mine(c) for c in counts.outstanding.values()),
        issued=tuple(mine(c) for c in counts.issued.values()),
        flags=tuple(flags),
        text=visible_text(raw),
    )


# ---------------------------------------------------------------------------------------------------------------
# fetching
# ---------------------------------------------------------------------------------------------------------------


def _archives(cik: int, accession: str) -> str:
    return f"{get_settings().sec_archives_base}/{int(cik)}/{accession.replace('-', '')}"


def fetch_interim(
    client: EdgarClient,
    cik: int,
    filing: TaggedSixK,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
) -> tuple[InterimReading | None, str]:
    """(reading, why) for one tagged 6-K: the index headers, then each candidate document (``document_candidates``)
    up to ``cfg.interim_scan_max``, cache-first, the first that tags a count. ``why`` names the outcome:
    ``read``, ``no-document`` (the header lists no HTML document) or ``no-share-count`` (none of the documents
    fetched tags one)."""
    base = _archives(cik, filing.accession)
    headers_name = f"{filing.accession}-index-headers.html"
    header = client.get_text(f"{base}/{headers_name}", f"forms/{filing.accession}/{headers_name}")
    docs = document_candidates(header, filing.primary_doc)
    if not docs:
        return None, "no-document"
    for doc in docs[: cfg.interim_scan_max]:
        url = f"{base}/{doc}"
        raw = client.get_text(url, f"forms/{filing.accession}/{doc}")
        if "nonfraction" not in raw.lower():
            continue  # quiet: this document tags no counts; with none left the result is ``no-share-count``, flagged
        reading = read_interim(raw, filing, url)
        if reading is not None:
            return reading, "read"
    return None, "no-share-count"


# ---------------------------------------------------------------------------------------------------------------
# the candidate
# ---------------------------------------------------------------------------------------------------------------


def _n(v: float) -> str:
    return f"{v:,.0f}"


def _classes(
    reading: InterimReading, annual: ExtractedFact
) -> tuple[list[InterimCount] | None, str]:
    """The counts to weigh, or None with the reason: an undimensioned total beside class counts is dropped when it is
    their sum; a single tagged total stands only when the 20-F's classes each weighed 1 (or it had one).
    """
    counts = list(reading.outstanding)
    total = next((c for c in counts if c.key == ""), None)
    parts = [c for c in counts if c.key != ""]
    if total is not None and parts:
        if total.value != sum(c.value for c in parts):
            return None, (
                f"the 6-K tags a total {_n(total.value)} beside classes that sum to "
                f"{_n(sum(c.value for c in parts))}"
            )
        counts = parts
    if len(counts) == 1 and _UNEQUAL_CLASSES & set(annual.flags):
        return None, (
            "the 6-K tags one count, while the 20-F's classes do not each weigh one share"
        )
    return counts, ""


def interim_fact(
    annual: ExtractedFact,
    reading: InterimReading,
    *,
    annual_text: str,
    today: date,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
    ads_at: AdsReading | None = None,
    ads_own: AdsReading | None = None,
) -> ExtractedFact:
    """The ``Tier.FLAG`` share-count candidate from a readable 6-K, dated by the statements' period
    end. Classes are weighed by the 6-K's and 20-F's words. The ADS ratio is the 20-F's.
    ``ads_own``, the 6-K's own stated ratio: the same one re-dates the read to the 6-K's filing
    date; a different or unreadable one makes it unread, flagged ``ads-ratio-stale``."""
    flags = [INTERIM_6K]
    counts, why = _classes(reading, annual)
    value: float | None = None
    weighting: ce.Weighting | None = None
    passages: list[LocatedPassage] = []
    for c in reading.outstanding:
        if not any(c.shown in p.excerpt for p in passages):
            passages.append(c.passage)
    if counts is None:
        flags.append(INTERIM_CLASSES_DIFFER)
    elif len(counts) == 1:
        value = counts[0].value
    else:
        words = f"{reading.text}{_JOIN}{annual_text}"
        weighting = ce.weigh(
            [ce.class_from_member(c.member, c.label, c.value) for c in counts], words, cfg=cfg
        )
        if weighting.conflict:
            flags.append(CLASS_ECONOMICS_CONFLICT)
        elif weighting.unresolved:
            flags.append(CLASS_ECONOMICS_UNREAD)
        else:
            if weighting.ratio:
                flags.append(CLASS_WEIGHTED)
            if weighting.zero_by_denial:
                flags.append(CLASS_ZERO_BY_DENIAL)
        value = weighting.figure
        # the class terms' passages cite the 6-K; one read past its text is the 20-F's
        cut = len(reading.text) + len(_JOIN)
        for p in ce.passages(weighting, reading.source_ref):
            if p.offset is not None and p.offset > len(reading.text):
                p = p.model_copy(
                    update={"source_ref": annual.source_ref, "offset": max(0, p.offset - cut)}
                )
            passages.append(p)
    age = (today - reading.period_end).days
    if age > cfg.annual_stale_cover_days:
        flags.append("stale-cover")
    shown = " + ".join(f"{c.label} {c.shown}" for c in reading.outstanding)
    note = (
        f"Interim financial statements tagged in 6-K {reading.filing.accession} (filed "
        f"{reading.filing.filed.isoformat()}): outstanding {shown} as of {reading.period_end.isoformat()} "
        f"({age} days old), dated by the filing's inline XBRL (the printed table dates its columns)."
    )
    if counts is None:
        note += f" No value is offered: {why}."
    elif weighting is not None:
        note += f" {ce.describe(weighting)}"
    annual_value = "no value" if annual.value is None else _n(annual.value)
    note += (
        f" Newer than the {annual.source} candidate ({annual_value} as of {annual.event_date.isoformat()}, "
        "not offered). A 6-K count is always the steward's to confirm: it has no cover beside it."
    )
    # the ADS ratio comes from the 20-F: ``ads_at`` = its reading AT THE 6-K'S PERIOD END, a ratio
    # change between the two dates included; without it, the 20-F candidate's own reading, unchanged
    if ads_at is not None:
        status, changes_on = ads_at.status, ads_at.changes_on
        ratio_int, ratio_exact = ads.storage(ads_at.ratio)
        flags.extend(ads_at.flags)
        if status == "known":
            note += f" {ads_at.why}, read from the 20-F at the 6-K's date."
        elif status == "terminated":
            note += f" No ADS ratio applies: {ads_at.why}."
        elif status == "unread":
            note += f" The 20-F's ADS ratio is UNREAD ({ads_at.why}): the market cap is withheld."
    else:
        status, changes_on = annual.ads_ratio_status, annual.ads_ratio_changes_on
        ratio_int, ratio_exact = annual.ads_ratio, annual.ads_shares_per_ads
        if status == "known" and ads.ratio_of(
            {"ads_ratio": ratio_int, "ads_shares_per_ads": ratio_exact}
        ):
            shown = ratio_exact if ratio_exact is not None else ratio_int
            note += f" ADS ratio {shown:g}:1, read from the 20-F."
        flags.extend(f for f in annual.flags if f.startswith("ads-"))
    read_on = annual.ads_ratio_read_on if status == "known" else None
    if ads_own is not None and ads_own.status is not None:
        ratio = (
            ads.ratio_of({"ads_ratio": ratio_int, "ads_shares_per_ads": ratio_exact})
            if status == "known"
            else None
        )
        if ads_own.status == "known" and ratio is not None and ads_own.ratio == ratio:
            read_on = reading.filing.filed
            note += f" The 6-K states the same ADS ratio ({ads_own.why})."
        elif ads_own.status == "terminated" and status == "terminated":
            pass  # both say the program ended: the 20-F's reading stands
        else:
            stated = (
                f"{ads_own.ratio}:1"
                if ads_own.status == "known" and ads_own.ratio is not None
                else f"a ratio it cannot settle ({ads_own.why})"
            )
            note += (
                f" The 6-K's own text states {stated}, not the 20-F's reading: the ADS ratio on this count is "
                "UNREAD and the market cap is withheld until the steward sets it."
            )
            status, changes_on, ratio_int, ratio_exact, read_on = "unread", None, None, None, None
            flags.append(ADS_RATIO_STALE)
    return ExtractedFact(
        fact_type="shares_outstanding",
        tier=Tier.FLAG,
        value=value,
        source=INTERIM_SOURCE,
        source_ref=reading.source_ref,
        event_date=reading.period_end,
        flags=flags,
        located_passages=[*passages, *annual.located_passages[:1]],
        note=note,
        ads_ratio=ratio_int,
        ads_ratio_status=status,
        ads_shares_per_ads=None if ratio_exact is None else float(ratio_exact),
        ads_ratio_changes_on=changes_on,
        ads_ratio_read_on=read_on,
    )


def interim_unread(
    annual: ExtractedFact, filing: TaggedSixK, why: str, reading: InterimReading | None
) -> ExtractedFact:
    """The 20-F candidate, flagged ``interim-unread`` with the reason, when a newer tagged 6-K could not be read: the
    year-end count stays visible as what it is, never silently current."""
    flags = sorted(set(reading.flags) - {INTERIM_6K}) if reading is not None else [why]
    note = (
        f"{annual.note} A newer tagged 6-K ({filing.accession}, period {filing.report_date.isoformat()}) could not "
        f"be read: {', '.join(flags)}."
    ).strip()
    return annual.model_copy(
        update={
            "flags": [*annual.flags, INTERIM_UNREAD],
            "note": note,
        }
    )


__all__ = [
    "ADS_RATIO_STALE",
    "INTERIM_6K",
    "INTERIM_AFTER_FILING",
    "INTERIM_CLASSES_DIFFER",
    "INTERIM_COUNT_UNLOCATED",
    "INTERIM_ISSUED_ONLY",
    "INTERIM_SOURCE",
    "INTERIM_UNREAD",
    "InterimCount",
    "interim_fact",
    "interim_unread",
    "InterimReading",
    "TaggedSixK",
    "document_candidates",
    "fetch_interim",
    "newest_tagged_6k",
    "read_interim",
    "tagged_6ks",
]
