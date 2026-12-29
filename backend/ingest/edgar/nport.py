"""N-PORT holdings for one fund series: locate, fetch, parse.

A trust files N-PORT per series under its own CIK, so the locator reads the browse-edgar ATOM feed
filtered by series id. ``NPORT-P`` also matches ``NPORT-P/A``. The feed states no report period:
``latest_nport_holdings`` reads the documents for it. The ATOM is mutably cached; each
``primary_doc.xml`` lives under ``forms/``. ``asof`` keeps only filings with ``filed <= asof``
(invariant #1). The parser is pure and namespace-aware; a missing or ``N/A`` field is ``None``.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date

from domain.coerce import to_float
from domain.settings import get_settings
from ingest.edgar.client import EdgarClient
from skips.dates import filed_or_report
from skips.tally import SkipReporter

_log = logging.getLogger(__name__)

# The archives path key is the TRUST's CIK — parsed from the entry's filing-href (browse-edgar builds it
# from the series' parent trust; N-PORT accessions are prefixed with the filing AGENT's CIK, which must
# never be used for the URL — the same trap `ciks_for` documents).
_HREF_CIK = re.compile(r"/Archives/edgar/data/(\d+)/")

# The ATOM window: newest-first filings fetched per series. ~4 N-PORTs/yr (quarterlies + amendments) →
# 40 covers ~10 years; an ``asof`` older than the window honestly resolves to None (no filing knowable).
_ATOM_COUNT = 40

NO_ACCESSION = "no accession"

# Documents that fail in a row before the read gives up: past this the source is down, not one filing.
_MAX_FAILED_READS = 3


@dataclass(frozen=True)
class NportFilingRef:
    """One located N-PORT filing for a series: the accession + when it was FILED (the knowability date,
    #1), the TRUST's CIK (the archives path key), whether it is an /A amendment, and the human filing
    index URL (the ``source_ref`` provenance link, #6)."""

    accession: str
    filed: date
    trust_cik: str
    is_amendment: bool
    index_url: str


@dataclass(frozen=True)
class Holding:
    """One ``invstOrSec`` position, identifiers normalized (``N/A``/empty → ``None`` — the SEC's explicit
    not-applicable must never be matched as a real identifier)."""

    name: str | None
    cusip: str | None
    isin: str | None
    ticker: str | None
    val_usd: float | None
    pct_val: float | None


@dataclass(frozen=True)
class NportReport:
    """A parsed N-PORT: ``series_id`` (the caller checks it against the requested series),
    ``report_date`` (the report-period label, not a knowability date), the fund's ``net_assets``
    with the ``total_assets`` and ``total_liabs`` it nets from, and the positions."""

    series_id: str | None
    report_date: date | None
    series_name: str | None
    net_assets: float | None = None
    total_assets: float | None = None
    total_liabs: float | None = None
    holdings: list[Holding] = field(default_factory=list)


def browse_nport_url(series_id: str) -> str:
    """The series-filtered browse-edgar ATOM URL (no ``dateb`` — the cache key must not vary by asof;
    ``asof`` filters client-side over ONE cached window)."""
    return (
        f"{get_settings().sec_browse_edgar_url}?action=getcompany&CIK={series_id}"
        f"&type=NPORT-P&dateb=&owner=include&count={_ATOM_COUNT}&output=atom"
    )


def listed_nports(
    client: EdgarClient,
    series_id: str,
    *,
    asof: date | None = None,
    skips: SkipReporter | None = None,
    dropped: list[str] | None = None,
) -> list[NportFilingRef]:
    """The series' listed N-PORT filings (one ATOM fetch, mutable-cached), newest filed first.

    Only ``filed <= asof`` counts (#1). A same-day NPORT-P/A comes before its original, then the
    accession decides. An unusable entry may be newer than the rest: ``skips`` takes one with no readable
    date, ``dropped`` the accession (or ``NO_ACCESSION``) of one with no accession or trust link.
    """
    atom = client.get_text(browse_nport_url(series_id), f"browse-nport/{series_id}.atom")
    refs: list[NportFilingRef] = []
    for entry in ET.fromstring(atom).findall("{*}entry"):
        content = entry.find("{*}content")
        if content is None:
            if dropped is not None:
                dropped.append(NO_ACCESSION)
            continue
        accession = (content.findtext("{*}accession-number") or "").strip()
        filed_raw = (content.findtext("{*}filing-date") or "").strip()
        ftype = (content.findtext("{*}filing-type") or "").strip()
        href = (content.findtext("{*}filing-href") or "").strip()
        if not ftype.startswith("NPORT-P"):
            continue  # quiet: another form, not a holdings report
        if not accession:
            if dropped is not None:
                dropped.append(NO_ACCESSION)
            continue
        filed = filed_or_report(
            filed_raw, skips, accession=accession, form=ftype, source="SEC's fund filing list"
        )
        if filed is None:
            continue  # quiet: filed_or_report reported it
        if asof is not None and filed > asof:
            continue  # quiet: not public yet at ``asof``
        cik_m = _HREF_CIK.search(href)
        if cik_m is None:  # no trust CIK, so no archives URL to fetch; never guessed
            if dropped is not None:
                dropped.append(accession)
            continue
        refs.append(
            NportFilingRef(
                accession=accession,
                filed=filed,
                trust_cik=f"{int(cik_m.group(1)):010d}",
                is_amendment=ftype.endswith("/A"),
                index_url=href,
            )
        )
    return sorted(refs, key=lambda r: (r.filed, r.is_amendment, r.accession), reverse=True)


def latest_nport_accession(
    client: EdgarClient,
    series_id: str,
    *,
    asof: date | None = None,
    skips: SkipReporter | None = None,
    dropped: list[str] | None = None,
) -> NportFilingRef | None:
    """The newest filed of ``listed_nports``, or ``None``. It may report an older period than another
    filing: ``latest_nport_holdings`` picks the holdings in force."""
    refs = listed_nports(client, series_id, asof=asof, skips=skips, dropped=dropped)
    return refs[0] if refs else None


def latest_nport_holdings(
    client: EdgarClient,
    series_id: str,
    *,
    asof: date | None = None,
    skips: SkipReporter | None = None,
    dropped: list[str] | None = None,
    passed_over: list[str] | None = None,
) -> tuple[NportFilingRef, NportReport] | None:
    """The holdings for the series' newest report period and their filing, or ``None``.

    Of one period's filings the first listed wins. The read stops at a filing no newer than the best period:
    it cannot report one that had not ended. ``passed_over`` takes a line per unusable filing. With no
    readable period anywhere, the newest filed is returned.
    """
    lost = passed_over if passed_over is not None else []
    best: tuple[NportFilingRef, NportReport] | None = None
    best_period: date | None = None
    no_period: tuple[NportFilingRef, NportReport] | None = None
    failed = 0
    for ref in listed_nports(client, series_id, asof=asof, skips=skips, dropped=dropped):
        if best_period is not None and ref.filed <= best_period:
            break
        try:
            report = parse_nport_holdings(fetch_nport(client, ref.trust_cik, ref.accession))
        except Exception as exc:  # noqa: BLE001 -- one bad document never hides the others (#9)
            _log.warning("nport: %s of %s could not be read: %s", ref.accession, series_id, exc)
            lost.append(f"N-PORT {ref.accession} could not be read")
            failed += 1
            if failed >= _MAX_FAILED_READS:
                break
            continue
        failed = 0
        period = report.report_date
        if report.series_id != series_id:
            lost.append(f"N-PORT {ref.accession} is for another fund series")
        elif period is None or period > ref.filed:  # a period after its own filing is a misprint
            lost.append(f"N-PORT {ref.accession} states no usable report period")
            no_period = no_period or (ref, report)
        elif best_period is None or period > best_period:
            best, best_period = (ref, report), period
    return best or no_period


def nport_doc_url(trust_cik: str | int, accession: str) -> str:
    """The EDGAR Archives URL for an N-PORT's raw primary XML (every electronic N-PORT names it
    ``primary_doc.xml``). Built from the TRUST's CIK — never the accession's filing-agent prefix."""
    return (
        f"{get_settings().sec_archives_base}/{int(trust_cik)}/"
        f"{accession.replace('-', '')}/primary_doc.xml"
    )


def fetch_nport(client: EdgarClient, trust_cik: str | int, accession: str) -> str:
    """Fetch one N-PORT primary doc — IMMUTABLE ``forms/`` cache class (an accession's document never
    changes; paid for once, ever)."""
    return client.get_text(
        nport_doc_url(trust_cik, accession), f"forms/{accession}/primary_doc.xml"
    )


def _clean(value: str | None) -> str | None:
    """Normalize an identifier: strip; ``N/A``/empty → ``None`` (the SEC's explicit not-applicable —
    matching it as a real identifier would cross-join every N/A row)."""
    if value is None:
        return None
    v = value.strip()
    return None if not v or v.upper() == "N/A" else v


def parse_nport_holdings(xml: str) -> NportReport:
    """Parse an N-PORT primary doc into its series identity + holdings. PURE (no I/O).

    Local-name matching throughout (the doc rides the ``edgar/nport`` default namespace). Defensive to
    the ``parse_identity`` standard: a sparse/odd doc yields ``None`` fields and whatever holdings ARE
    readable — never a raise mid-walk that would silently drop the rest (#9). ``valUSD``/``pctVal``
    coerce via ``to_float`` (malformed → ``None``).
    """
    root = ET.fromstring(xml)
    gen = root.find(".//{*}genInfo")
    series_id = _clean(gen.findtext("{*}seriesId")) if gen is not None else None
    if series_id is None:
        # fall back to the header's seriesClassInfo (both carry it on a well-formed doc)
        series_id = _clean(root.findtext(".//{*}seriesClassInfo/{*}seriesId"))
    series_name = _clean(gen.findtext("{*}seriesName")) if gen is not None else None
    report_date: date | None = None
    rep_raw = _clean(gen.findtext("{*}repPdDate")) if gen is not None else None
    if rep_raw is not None:
        try:
            report_date = date.fromisoformat(rep_raw)
        except ValueError:
            report_date = None  # quiet: a label; the holdings are kept
    # the fund-level financials — the ETF-sleeve internals (#6): net assets = AUM, plus the gross
    # assets / liabilities it nets down from. Direct children of ``fundInfo`` (unique per doc), the
    # same defensive contract as the holding numbers: missing/malformed → None, never a crash.
    fund = root.find(".//{*}fundInfo")

    def _fund_num(tag: str) -> float | None:
        if fund is None:
            return None
        try:
            return to_float(_clean(fund.findtext(f"{{*}}{tag}")))
        except ValueError:
            return None  # quiet: the fund's totals are read by no screen or call

    net_assets = _fund_num("netAssets")
    total_assets = _fund_num("totAssets")
    total_liabs = _fund_num("totLiabs")
    holdings: list[Holding] = []
    for sec in root.findall(".//{*}invstOrSec"):
        isin_el = sec.find("{*}identifiers/{*}isin")
        ticker_el = sec.find("{*}identifiers/{*}ticker")
        try:
            val_usd = to_float(_clean(sec.findtext("{*}valUSD")))
        except ValueError:
            val_usd = None  # quiet: a holding is matched and weighed without its dollar value
        try:
            pct_val = to_float(_clean(sec.findtext("{*}pctVal")))
        except ValueError:
            pct_val = None  # quiet: the holding is still matched and listed; its weight shows blank
        holdings.append(
            Holding(
                name=_clean(sec.findtext("{*}name")),
                cusip=_clean(sec.findtext("{*}cusip")),
                isin=_clean(isin_el.get("value")) if isin_el is not None else None,
                ticker=_clean(ticker_el.get("value")) if ticker_el is not None else None,
                val_usd=val_usd,
                pct_val=pct_val,
            )
        )
    return NportReport(
        series_id=series_id,
        report_date=report_date,
        series_name=series_name,
        net_assets=net_assets,
        total_assets=total_assets,
        total_liabs=total_liabs,
        holdings=holdings,
    )
