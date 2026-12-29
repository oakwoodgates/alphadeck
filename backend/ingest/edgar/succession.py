"""Successor-issuer evidence from EDGAR: pure readers over submissions JSON, plus SEC's ticker map.

A company can re-register under a new CIK and keep its ticker (Exchange Act Rule 12g-3: the
successor files an 8-K12B or 8-K12G3, the predecessor deregisters). Every filing leg reads
submissions by CIK, so a stale CIK stops a member's filings. This module only reads which
filings are succession or deregistration evidence and which CIK SEC's ticker map assigns a symbol;
the judgment lives in ``pipeline/successor_cik.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from domain.edgar_forms import SUCCESSION_8K_FORMS
from domain.settings import get_settings
from ingest.edgar.client import EdgarClient
from ingest.edgar.submissions import parse_item_codes
from skips.dates import filed_or_report
from skips.tally import SkipReporter

# The SUCCESSOR's first reports (8-K12B / 8-K12G3 / 8-K15D5 + amendments) — the ONE set, defined in
# ``domain/edgar_forms.py`` and shared with the 8-K tape (stored there, skipped by the event detectors).
# Here it is display evidence only — never a gate (the rule needs none of them).
SUCCESSION_FORMS = SUCCESSION_8K_FORMS
# The PREDECESSOR's deregistration: 15-12B (exchange-listed class), 15-12G (12(g) class), 15-15D (the
# 15(d) reporting suspension). Amendments ride along. Evidence only.
DEREGISTRATION_FORMS = frozenset({"15-12B", "15-12B/A", "15-12G", "15-12G/A", "15-15D", "15-15D/A"})

# SEC's ticker map, fetched through the polite cached ``EdgarClient`` under a MUTABLE key class (any prefix
# but ``forms/`` re-fetches on the client's TTL — the recurring pass's five minutes — so the nightly read is
# tonight's map, never the forever-cached copy ``securities/sec_tickers`` keeps for the populate path).
TICKER_MAP_CACHE_KEY = "files/company_tickers_exchange.json"


@dataclass(frozen=True)
class FilingRef:
    """One filing named as evidence: its form, FILING date, accession and (an 8-K-family form) its item
    codes as EDGAR resolved them (``()`` = none / not resolved)."""

    form: str
    filed: date
    accession: str
    items: tuple[str, ...] = ()

    def to_json(self) -> dict:
        return {
            "form": self.form,
            "filed": self.filed.isoformat(),
            "accession": self.accession,
            "items": list(self.items),
        }


def _filings(
    submissions: dict[str, Any], forms: frozenset[str], skips: SkipReporter | None = None
) -> tuple[FilingRef, ...]:
    """Every filing of ``forms`` in the ``recent`` window, newest first. A row with a blank or malformed
    date is reported to ``skips`` (never guessed); a sparse doc reads as none."""
    recent = (submissions.get("filings") or {}).get("recent") or {}
    names = recent.get("form") or []
    accns = recent.get("accessionNumber") or []
    dates = recent.get("filingDate") or []
    items = recent.get("items") or []
    out: list[FilingRef] = []
    for i, form in enumerate(names):
        if form not in forms:
            continue  # quiet: not one of the forms asked for
        accession = str(accns[i]) if i < len(accns) else ""
        filed = filed_or_report(
            dates[i] if i < len(dates) else None, skips, accession=accession, form=form
        )
        if filed is None:
            continue  # quiet: filed_or_report reported it
        out.append(
            FilingRef(
                form=str(form),
                filed=filed,
                accession=accession,
                items=tuple(parse_item_codes(items[i] if i < len(items) else None) or ()),
            )
        )
    out.sort(key=lambda f: f.filed, reverse=True)
    return tuple(out)


def succession_filings(
    submissions: dict[str, Any], skips: SkipReporter | None = None
) -> tuple[FilingRef, ...]:
    """The successor-issuer reports (``SUCCESSION_FORMS``) on a submissions doc, newest first."""
    return _filings(submissions, SUCCESSION_FORMS, skips)


def deregistration_filings(submissions: dict[str, Any]) -> tuple[FilingRef, ...]:
    """The deregistration filings (``DEREGISTRATION_FORMS``) on a submissions doc, newest first."""
    return _filings(submissions, DEREGISTRATION_FORMS)


# The PERIODIC REPORTS that prove a CIK carries a company's own earlier history (the predecessor-link relevance
# rule 2, ``succession_context``): the annual and quarterly reports, current and retired forms, and their
# amendments. Deliberately NOT here: a brand-new shell files an S-4 / F-4, 8-Ks, 425s, Forms 3/4/5 (its insiders
# register before the closing) and, a foreign one, 6-Ks BEFORE its succession report, so none of those can say
# the company's history sits on this CIK. 6-K is furnished, not a periodic report; a foreign filer's history shows
# in its 20-F / 40-F.
PERIODIC_FORMS = frozenset(
    {
        f + suffix
        for f in (
            "10-K",
            "10-K405",
            "10-KSB",
            "10-KT",
            "10-Q",
            "10-QSB",
            "10-QT",
            "20-F",
            "40-F",
        )
        for suffix in ("", "/A")
    }
)
# The forms that END a registrant's reporting or listing (relevance rule 3): any Form 15 (15-12B / 15-12G /
# 15-15D and a foreign issuer's 15F variants) and a Form 25 (25 / 25-NSE), with amendments. Filed by a CIK on or
# after its own succession report, they say this CIK is the OLDER entity of the pair, UNLESS the filed record shows
# the company carried on under it (``SuccessionContext.reporting_after_exit``): in a holding-company reorganization
# or a redomicile that keeps the CIK, the forms retiring the OLD shares (or later a class of warrants or notes) land
# on the very CIK that keeps reporting.
EXIT_FORMS = frozenset(
    {
        f + suffix
        for f in ("15-12B", "15-12G", "15-15D", "15F-12B", "15F-12G", "15F-15D", "25", "25-NSE")
        for suffix in ("", "/A")
    }
)
# The reports that show a CIK CARRIED ON after its newest exit form (rule 3's stand-down): ``PERIODIC_FORMS``
# without the amendments. An amendment re-files an EARLIER period (a 10-K/A after a Form 15 can be the last
# clean-up of a company that already stopped reporting), so on its own it never proves the company kept reporting.
CARRY_ON_FORMS = frozenset(f for f in PERIODIC_FORMS if not f.endswith("/A"))


@dataclass(frozen=True)
class SuccessionContext:
    """What a successor's own submissions say around its newest succession report, read from the
    ``recent`` window. ``own_history``: the newest periodic report strictly before it.
    ``window_reaches``: the window covers the days before it. ``exit_filing`` and ``latest_exit``:
    the oldest and newest exit form on or after it. ``reporting_after_exit``: the first carry-on
    report strictly after ``latest_exit`` (``_reporting_after``).
    """

    succession: FilingRef
    own_history: FilingRef | None = None
    window_reaches: bool = False
    exit_filing: FilingRef | None = None
    latest_exit: FilingRef | None = None
    reporting_after_exit: FilingRef | None = None

    @property
    def wrong_direction(self) -> bool:
        """Rule 3: an exit form on or after the anchor that the filed record does not show the company outliving."""
        return self.exit_filing is not None and self.reporting_after_exit is None


def succession_context(
    submissions: dict[str, Any],
    succession: tuple[FilingRef, ...] | None = None,
    skips: SkipReporter | None = None,
) -> SuccessionContext | None:
    """The ``SuccessionContext`` around the NEWEST of ``succession`` (default: the doc's own succession reports),
    or ``None`` when the doc lists none. Pure; a malformed date is reported to ``skips``, never guessed.
    """
    reports = succession if succession is not None else succession_filings(submissions, skips)
    if not reports:
        return None
    newest = max(reports, key=lambda f: f.filed)
    # Rules 2 and 3 measure from the succession ITSELF, never from a later amendment: an 8-K12B/A filed months on
    # would turn the successor's own first 10-Q into "earlier history" and put a Form 15 "before" the report. The
    # anchor is the newest ORIGINAL report. Only amendments in the window = the original is older than any of
    # them and its date is unknown: no periodic report can be proven earlier (the row stays loud), and an exit
    # form is measured from the oldest amendment (erring toward wrong direction, which is loud too).
    originals = [f for f in reports if not str(f.form).upper().endswith("/A")]
    if originals:
        anchor = max(originals, key=lambda f: f.filed).filed
        periodic = [f for f in _filings(submissions, PERIODIC_FORMS, skips) if f.filed < anchor]
    else:
        anchor = min(reports, key=lambda f: f.filed).filed
        periodic = []
    exits = [f for f in _filings(submissions, EXIT_FORMS, skips) if f.filed >= anchor]
    filings = submissions.get("filings") or {}
    recent = filings.get("recent") or {}
    dates: list[date] = []
    for raw in recent.get("filingDate") or []:
        try:
            dates.append(date.fromisoformat(str(raw)))
        except (TypeError, ValueError):
            continue  # quiet: only the window's oldest day is read here; one fewer date errs loud
    older_pages = bool(filings.get("files"))
    reaches = (not older_pages) or (bool(dates) and min(dates) < newest.filed)
    latest_exit = max(exits, key=lambda f: f.filed) if exits else None
    return SuccessionContext(
        succession=newest,
        own_history=periodic[0] if periodic else None,
        window_reaches=reaches,
        exit_filing=min(exits, key=lambda f: f.filed) if exits else None,
        latest_exit=latest_exit,
        reporting_after_exit=(
            _reporting_after(submissions, latest_exit) if latest_exit is not None else None
        ),
    )


def _recent_whole(submissions: dict[str, Any]) -> bool:
    """The ``recent`` arrays line up (as many filing dates as forms) and every exit form has a
    readable date. Older pages never matter: ``recent`` holds the newest filings, so anything filed
    after an exit form in it is in it too."""
    recent = (submissions.get("filings") or {}).get("recent") or {}
    names = recent.get("form") or []
    dates = recent.get("filingDate") or []
    if len(names) != len(dates):
        return False
    for form, raw in zip(names, dates, strict=True):
        if form in EXIT_FORMS:
            try:
                date.fromisoformat(str(raw))
            except (TypeError, ValueError):
                return False  # quiet: an unreadable exit date keeps the row loud
    return True


def _reporting_after(submissions: dict[str, Any], latest_exit: FilingRef) -> FilingRef | None:
    """Rule 3's stand-down (``SuccessionContext.reporting_after_exit``): the first ``CARRY_ON_FORMS`` report filed
    strictly after ``latest_exit``, when the doc also lists a ticker of its own and its ``recent`` arrays are whole.
    ``None`` whenever either sign of life is missing or unknown (an absent ``tickers`` key is unknown, never
    "none")."""
    tickers = submissions.get("tickers")
    if not isinstance(tickers, list) or not any(str(t or "").strip() for t in tickers):
        return None
    if not _recent_whole(submissions):
        return None
    after = [f for f in _filings(submissions, CARRY_ON_FORMS) if f.filed > latest_exit.filed]
    return min(after, key=lambda f: f.filed) if after else None


def _cik10(v: object) -> str | None:
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return None  # quiet: not a CIK, so there is no exact mapping to keep
    return f"{n:010d}" if n > 0 else None


def parse_ticker_map(raw: dict[str, Any]) -> dict[str, frozenset[str]]:
    """``SYMBOL -> {10-digit CIK, ...}`` from SEC's ticker map in either shape: the exchange variant
    (``{fields, data}`` rows) or the plain ``company_tickers.json``. Symbols are upper-cased; a row
    without a ticker or a CIK is skipped. A set: the file can list one symbol under two CIKs.
    """
    out: dict[str, set[str]] = {}

    def _add(ticker: object, cik: object) -> None:
        sym = str(ticker or "").strip().upper()
        c = _cik10(cik)
        if sym and c:
            out.setdefault(sym, set()).add(c)

    if isinstance(raw.get("fields"), list) and isinstance(raw.get("data"), list):
        idx = {f: i for i, f in enumerate(raw["fields"])}
        if "cik" in idx and "ticker" in idx:
            for row in raw["data"]:
                if isinstance(row, list) and len(row) > max(idx["cik"], idx["ticker"]):
                    _add(row[idx["ticker"]], row[idx["cik"]])
    else:
        for row in raw.values():
            if isinstance(row, dict):
                _add(row.get("ticker"), row.get("cik_str", row.get("cik")))
    return {k: frozenset(v) for k, v in out.items()}


def fetch_ticker_map(client: EdgarClient) -> dict[str, frozenset[str]]:
    """SEC's ticker map through the polite cached client (declared User-Agent, rate limit, key-classed
    TTL) — ONE request when the cached copy is past the client's TTL, none otherwise."""
    raw = client.get_json(get_settings().sec_company_tickers_url, TICKER_MAP_CACHE_KEY)
    return parse_ticker_map(raw)
