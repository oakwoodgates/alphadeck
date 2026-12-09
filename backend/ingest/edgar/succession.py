"""SUCCESSOR-ISSUER evidence from EDGAR (T7) — pure readers over a submissions JSON, plus SEC's ticker map.

THE CASE (MEASURED on prod, 2026-10-17). A company can re-register under a NEW CIK and keep its ticker: a
redomicile or a holding-company reorganization makes a new legal entity the SUCCESSOR ISSUER under Exchange
Act Rule 12g-3 (it files an **8-K12B**, or an 8-K12G3, as its first report), and the predecessor then
deregisters (a **15-12B / 15-12G / 15-15D**). UROY moved from CIK 0001711570 to 0002143673 (8-K12B
2026-07-28, Rule 12g-3(a)); REAX from 0001862461 to 0002136387 (8-K12B 2026-08-24, Rule 12g-3(c)). Every
filing leg reads ``fetch_submissions(client, sec.cik)``, so a member whose master row still holds the dead
CIK silently stops receiving its Form 4s, 8-Ks and 13D/Gs.

This module only READS: which filings on a submissions doc are succession / deregistration EVIDENCE, and
which CIK SEC's own ticker map assigns a symbol to. The judgment (is this member a successor case?) lives in
``pipeline/successor_cik.py``; the operator ratifies every re-point (#3). Deterministic, no LLM, no number.

A separate module on purpose: ``submissions.py`` is shared with other in-flight work, and nothing here
changes what any existing leg reads. The succession FORM SET itself lives in ``domain/edgar_forms.py``
(``SUCCESSION_8K_FORMS``), shared with the 8-K tape: since 2026-10-17 (operator decision)
``form8k_filings`` STORES these reports on the corporate-event tape too, and the event detectors skip them
by form — their items describe the succession itself (``docs/DETECTORS.md`` corporate_catalyst and corporate_risk).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from domain.edgar_forms import SUCCESSION_8K_FORMS
from domain.settings import get_settings
from ingest.edgar.client import EdgarClient
from ingest.edgar.submissions import parse_item_codes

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


def _filings(submissions: dict[str, Any], forms: frozenset[str]) -> tuple[FilingRef, ...]:
    """Every filing of ``forms`` in the ``recent`` window, newest first. A row with a blank or malformed
    date is skipped (never guessed); a sparse doc reads as none."""
    recent = (submissions.get("filings") or {}).get("recent") or {}
    names = recent.get("form") or []
    accns = recent.get("accessionNumber") or []
    dates = recent.get("filingDate") or []
    items = recent.get("items") or []
    out: list[FilingRef] = []
    for i, form in enumerate(names):
        if form not in forms:
            continue
        try:
            filed = date.fromisoformat(dates[i] if i < len(dates) else "")
        except (TypeError, ValueError):
            continue
        out.append(
            FilingRef(
                form=str(form),
                filed=filed,
                accession=str(accns[i]) if i < len(accns) else "",
                items=tuple(parse_item_codes(items[i] if i < len(items) else None) or ()),
            )
        )
    out.sort(key=lambda f: f.filed, reverse=True)
    return tuple(out)


def succession_filings(submissions: dict[str, Any]) -> tuple[FilingRef, ...]:
    """The successor-issuer reports (``SUCCESSION_FORMS``) on a submissions doc, newest first."""
    return _filings(submissions, SUCCESSION_FORMS)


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
    """What a successor issuer's OWN submissions say around its newest succession report (S31 relevance), read
    from the same ``recent`` window the ingest already walked (zero fetches):

    - ``own_history``: the newest periodic report (``PERIODIC_FORMS``) filed STRICTLY BEFORE the succession
      report: this CIK already carries the company's earlier history. ``None`` = none in the window.
    - ``window_reaches``: the ``recent`` window covers the days before the succession report (it lists an older
      filing, or EDGAR keeps no older page). False = the window starts on or after it and older pages exist, so
      the absence of a periodic report proves nothing (the row stays loud: erring toward visible).
    - ``exit_filing``: the oldest Form 15 / 25 (``EXIT_FORMS``) filed on or after the succession report: unless
      ``reporting_after_exit`` stands it down, this CIK looks like the PREDECESSOR (its successor files under
      another CIK). ``None`` = none.
    - ``latest_exit``: the NEWEST such exit form (the same as ``exit_filing`` when there is one). ``None`` = none.
    - ``reporting_after_exit``: the first report of ``CARRY_ON_FORMS`` filed STRICTLY AFTER ``latest_exit`` (a
      same-day report does not count), set only when the doc ALSO lists a ticker of its own (``tickers``, read off
      this same doc) and its ``recent`` arrays are whole. Both signs of life say the company carried on under this
      CIK: the exit forms retired a class (old shares, warrants, notes), not the registrant, so they do not make
      it the predecessor. ``None`` = either sign missing or unknown (the exit form counts: erring toward loud).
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
    submissions: dict[str, Any], succession: tuple[FilingRef, ...] | None = None
) -> SuccessionContext | None:
    """The ``SuccessionContext`` around the NEWEST of ``succession`` (default: the doc's own succession reports),
    or ``None`` when the doc lists none. Pure; a malformed date is skipped, never guessed."""
    reports = succession if succession is not None else succession_filings(submissions)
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
        periodic = [f for f in _filings(submissions, PERIODIC_FORMS) if f.filed < anchor]
    else:
        anchor = min(reports, key=lambda f: f.filed).filed
        periodic = []
    exits = [f for f in _filings(submissions, EXIT_FORMS) if f.filed >= anchor]
    filings = submissions.get("filings") or {}
    recent = filings.get("recent") or {}
    dates: list[date] = []
    for raw in recent.get("filingDate") or []:
        try:
            dates.append(date.fromisoformat(str(raw)))
        except (TypeError, ValueError):
            continue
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
    """The ``recent`` arrays line up (as many filing dates as forms) and every exit form in them has a readable
    date. False = the list is partial or malformed, so "the newest exit form" or "nothing filed after it" cannot be
    known. EDGAR's older pages (``files``) never matter here: ``recent`` holds the NEWEST filings, so whatever was
    filed after an exit form found in it is in it too."""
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
                return False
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
        return None
    return f"{n:010d}" if n > 0 else None


def parse_ticker_map(raw: dict[str, Any]) -> dict[str, frozenset[str]]:
    """``SYMBOL -> {10-digit CIK, ...}`` from SEC's ticker map, in either published shape: the EXCHANGE
    variant (``{fields, data}`` rows — ``company_tickers_exchange.json``, what the repo's settings point
    at) or the plain ``company_tickers.json`` (``{"0": {cik_str, ticker, title}, ...}``). Symbols are
    upper-cased; a row without a ticker or a CIK is skipped (exact mappings only, never a fuzzy guess). A
    set, because nothing stops the file listing one symbol under two CIKs — the caller must see both.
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
