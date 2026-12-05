"""A foreign filer's newer share count, from the financial statements a 6-K tags (steward W3, S22).

A 20-F filer's only share count used to be its year-end cover, up to a year old: LAES's 20-F says 191,525,129
ordinary shares at 2025-12-31, while its half-year statements, filed as 6-K Exhibit 99.1 (0001213900-26-099476,
2026-09-14), say "Issued and outstanding - 223,430,764" at 2026-06-30. This module finds such a 6-K and reads its
tagged counts. What it offers is only ever a candidate (FLAG), held to the same class and treasury rules as a 20-F by
the caller; nothing here sets a tier or weighs a class.

WHICH 6-K (``newest_tagged_6k``, no request: the submissions JSON already fetched). A 6-K whose submissions row says
``isXBRL`` carries tagged financial statements; a press release is never tagged (LAES: one of about 60 6-Ks in a year
is, the half-year report). Its ``reportDate`` is the statements' period end, which must be after the date of the count
it would replace. An untagged 6-K is never read: its counts sit under a column header, with no date of their own in
the row (rule zero), so those filers keep their year-end count, visibly stale.

WHAT IS READ (``read_interim``). Only tagged statement facts: the outstanding and issued counts
(``CommonStockSharesOutstanding`` / ``NumberOfSharesOutstanding``, ``...Issued``) at the document's own period end
(``dei:DocumentPeriodEndDate``), undimensioned or one class member each, each with the place it is printed. Never a
narrative number, never a hidden fact (one inside ``ix:header``), never a comparative column (another instant), never
an equity-statement column (another axis). A class with an issued count and no outstanding one is ``interim-issued-only``
(issued can include treasury); a class tagged with two figures is ``statement-count-conflict``; a period end after the
6-K's filing date is ``interim-after-filing``. The caller offers no value while any of these stands.

COST (``fetch_interim``). The index headers (one request: which documents the filing holds), then its EX-99 exhibits
and the 6-K document in that order, at most ``ExtractorConfig.interim_scan_max`` (2), stopping at the first that tags
a count. Every document of an accession is cached for good (``forms/``), so a 6-K is fetched once.

THE CANDIDATE (``interim_fact``). The classes are weighed by the filing's own words (steward W1,
``class_economics.weigh``, over the 6-K's text and the 20-F's), so LAES's F shares count five times; a single tagged
total beside a 20-F whose classes do not weigh 1 each is ``interim-classes-differ``. The candidate is ``Tier.FLAG``,
source ``interim-6k``, dated by the statements' period end, and names the 20-F reading it is newer than. Pure and
deterministic apart from ``fetch_interim``: regular expressions and the inline facts, no model (invariant 3), every
figure with its passage (invariant 6).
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
# 0229: the 6-K's own text states an ADS ratio that is not the 20-F's (or one it cannot read): the row is UNREAD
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


def _iso(v: object) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def tagged_6ks(submissions: dict[str, Any]) -> list[TaggedSixK]:
    """Every 6-K in the submissions ``recent`` arrays whose row says ``isXBRL``, with a readable filing date and
    period end, newest period end first (then newest filing). A 6-K/A is not read."""
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", []) or []

    def at(key: str, i: int) -> Any:
        arr = recent.get(key, []) or []
        return arr[i] if i < len(arr) else None

    out: list[TaggedSixK] = []
    for i, form in enumerate(forms):
        if form != "6-K" or parse_is_xbrl(at("isXBRL", i)) is not True:
            continue
        filed, report = _iso(at("filingDate", i)), _iso(at("reportDate", i))
        if filed is None or report is None or not at("accessionNumber", i):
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


def newest_tagged_6k(submissions: dict[str, Any], *, after: date) -> TaggedSixK | None:
    """The tagged 6-K with the newest period end strictly after ``after`` (the date of the count it would replace),
    and not after its own filing date; None when there is none."""
    for f in tagged_6ks(submissions):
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
    """The tagged counts of one 6-K document at its period end (the module docstring), or None when it tags no
    outstanding or issued count there. The period end is the document's own ``dei:DocumentPeriodEndDate``, else the
    submissions ``reportDate``. The counts are steward W2's statement reader's
    (``cover_statements.read_statement_counts``), run on the document without its ``ix:hidden`` block, so a hidden
    fact is never read even where its digits appear in the hidden dump."""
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
            continue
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
    """The share-count candidate from a readable 6-K (``reading.readable``), newer than the 20-F's ``annual``
    candidate: always ``Tier.FLAG``, source ``interim-6k``, dated by the statements' period end. Two or more classes
    are weighed by the filing's own words (the 6-K's text, then the 20-F's); a class the words do not decide, or a
    tagged total that cannot be split like the 20-F's classes, leaves no value.

    THE RATIO'S DAY (0229): the ratio is the 20-F's, read on the 20-F's filing date (``ads_ratio_read_on``), so a
    ratio change listed after it and on or before the 6-K's date withholds the cap (``domain.ads.ads_divisor``).
    ``ads_own`` is the ratio the 6-K's OWN text states (``annual_shares.ads_reading_in``): the same ratio re-dates
    the reading to the 6-K's filing date; a different one, or one it cannot read, makes the row ``unread``, flagged
    ``ads-ratio-stale`` (never silently one or the other)."""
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
    # the ADS ratio comes from the 20-F (W4): ``ads_at`` = its reading AT THE 6-K'S PERIOD END, a ratio change between
    # the two dates included; without it (a caller that read none) the 20-F candidate's own reading, unchanged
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
