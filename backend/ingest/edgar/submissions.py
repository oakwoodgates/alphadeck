from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from domain.edgar_forms import CORPORATE_EVENT_FORMS, ORDINARY_8K_FORMS
from domain.security import SecurityIdentity
from domain.settings import get_settings
from ingest import CacheMiss
from ingest.edgar.client import EdgarClient, InvalidBody
from skips.dates import filed_or_report
from skips.tally import SkipReporter

# EDGAR joins multiple filer-category attributes with a literal "<br>" (e.g. "Accelerated filer<br>Emerging
# growth company"). Strip any HTML tag → a clean " · "-joined string so the identity chip never shows raw markup.
_HTML_TAG = re.compile(r"<[^>]+>")


def submissions_url(cik: str | int) -> str:
    return f"{get_settings().sec_data_base}/submissions/CIK{int(cik):010d}.json"


def parse_identity(submissions: dict[str, Any]) -> SecurityIdentity:
    """Parse descriptive IDENTITY from a submissions JSON (pure, tolerant of missing keys): sector,
    exchange, ``status``, the SEC filer ``category`` (verbatim, markup stripped), former names,
    origin locators and foreign/domestic filer-form tells. ``status`` is a HEURISTIC ("active" = a
    current ticker AND exchange), never a hard "delisted" verdict. Machine-parsed identity, never a
    fact (invariant #3).
    """
    sector = (submissions.get("sicDescription") or "").strip() or None
    exchanges = [str(e).strip() for e in (submissions.get("exchanges") or []) if e]
    tickers = [str(t).strip() for t in (submissions.get("tickers") or []) if t]
    exchange = exchanges[0] if exchanges else None
    status = "active" if (tickers and exchanges) else "inactive"
    # EDGAR uses "<br>" to join multiple category attributes — strip HTML tags to a clean " · "-joined string
    # (never surface raw markup). e.g. "Non-accelerated filer<br>Smaller reporting company".
    category = _HTML_TAG.sub(" · ", submissions.get("category") or "")
    category = re.sub(r"\s+", " ", category).strip(" ·") or None
    former_names = [
        {"name": name, "from": fn.get("from") or "", "to": fn.get("to") or ""}
        for fn in (submissions.get("formerNames") or [])
        if (name := (fn.get("name") or "").strip())
    ]
    # Origin ingredients — defensive over sparse/old docs (missing/None keys tolerated throughout).
    business = (submissions.get("addresses") or {}).get("business") or {}
    incorporation = (submissions.get("stateOfIncorporationDescription") or "").strip() or None
    business_city = (business.get("city") or "").strip() or None
    business_country = (business.get("stateOrCountryDescription") or "").strip() or None
    # Foreign-form filings (each list newest-first): reused for both the bool and the form string.
    f20 = filings_of(submissions, "20-F")
    f40 = filings_of(submissions, "40-F")
    files_foreign_forms = bool(f20 or f40)
    # recent_foreign_form — the newer of the two by FILING date. Single-form is the common case (the FPI vs
    # MJDS regimes are mutually exclusive); compare ``filed`` only when both are present (an ISO date string,
    # so a lexicographic compare is chronological — 20-F wins an exact tie, deterministically).
    if f20 and f40:
        recent_foreign_form: str | None = "20-F" if f20[0]["filed"] >= f40[0]["filed"] else "40-F"
    elif f20:
        recent_foreign_form = "20-F"
    elif f40:
        recent_foreign_form = "40-F"
    else:
        recent_foreign_form = None
    # files_domestic_forms — the domestic veto: a recent 10-K/10-Q means the issuer DOES file Form 4, so the
    # foreign-filer tell must abstain even with a stale foreign form on file.
    files_domestic_forms = bool(filings_of(submissions, "10-K") or filings_of(submissions, "10-Q"))
    return SecurityIdentity(
        sector=sector,
        exchange=exchange,
        status=status,
        category=category,
        former_names=former_names,
        incorporation=incorporation,
        business_city=business_city,
        business_country=business_country,
        files_foreign_forms=files_foreign_forms,
        files_domestic_forms=files_domestic_forms,
        recent_foreign_form=recent_foreign_form,
    )


def fetch_submissions(client: EdgarClient, cik: str | int) -> dict[str, Any]:
    return client.get_json(submissions_url(cik), f"submissions/CIK{int(cik):010d}.json")


def filings_of(submissions: dict[str, Any], form: str) -> list[dict[str, str]]:
    """List a company's filings of one ``form`` type (newest first) from a submissions JSON:
    ``{accession, primary_doc, filed, report_date, accepted}``. ``filed`` is the FILING date;
    ``report_date`` is the PERIOD OF REPORT, a different date. ``accepted`` is the raw SEC
    ``acceptanceDateTime``. Both are ``""`` when the row lacks one.
    """
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    accns = recent.get("accessionNumber", [])
    docs = recent.get("primaryDocument", [])
    dates = recent.get("filingDate", [])
    reports = recent.get("reportDate", [])
    accepts = recent.get("acceptanceDateTime", [])
    return [
        {
            "accession": accns[i],
            "primary_doc": docs[i],
            "filed": dates[i],
            "report_date": reports[i] if i < len(reports) else "",
            "accepted": accepts[i] if i < len(accepts) else "",
        }
        for i, f in enumerate(forms)
        if f == form
    ]


def index_filings(submissions: dict[str, Any]) -> list[dict[str, str]]:
    """EVERY row of the submissions ``filings.recent`` arrays, ALL forms, in EDGAR's
    (reverse-chrono) order: ``{form, accession, primary_doc, filed, accepted_raw, is_xbrl}``. Raw
    strings, never judged here: a missing entry reads ``""`` so the caller can COUNT a row it cannot
    store. ``recent`` only (the older pages would cost extra requests). ``is_xbrl`` is the row's
    ``isXBRL`` as given. Pure.
    """
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", []) or []
    accns = recent.get("accessionNumber", []) or []
    docs = recent.get("primaryDocument", []) or []
    dates = recent.get("filingDate", []) or []
    accepts = recent.get("acceptanceDateTime", []) or []
    xbrl = recent.get("isXBRL", []) or []

    def at(arr: list[Any], i: int) -> str:
        v = arr[i] if i < len(arr) else None
        return "" if v is None else str(v)

    n = max(len(forms), len(accns))
    return [
        {
            "form": at(forms, i),
            "accession": at(accns, i),
            "primary_doc": at(docs, i),
            "filed": at(dates, i),
            "accepted_raw": at(accepts, i),
            "is_xbrl": at(xbrl, i),
        }
        for i in range(n)
    ]


def form4_filings(submissions: dict[str, Any]) -> list[dict[str, str]]:
    """List Form 4 filings from a submissions JSON (``filings_of``'s rows; ``accepted`` = the raw
    SEC ``acceptanceDateTime``)."""
    return filings_of(submissions, "4")


def filed_on_or_after(filings: list[dict[str, Any]], since: date | None) -> list[dict[str, Any]]:
    """The windowed read for a name whose history is still onboarding: keep the filings FILED on
    or after ``since`` (``None`` = every filing). A filing whose ``filed`` date cannot be read is
    KEPT: the window may cost a fetch, never a filing (invariant #9). Pure."""
    if since is None:
        return filings
    out = []
    for f in filings:
        try:
            filed = date.fromisoformat(str(f.get("filed") or "")[:10])
        except ValueError:
            out.append(f)
            continue  # quiet: kept, not dropped
        if filed >= since:
            out.append(f)
    return out


# The SEC DELISTING forms: the deterministic EVIDENCE a stopped tape may be a close (invariant #3).
# Form 25 / 25-NSE = notification of removal from listing; Form 15-12B / 15-12G = deregistration or
# suspension of the reporting duty, filed after.
#
# A form ON FILE is not, by itself, a close: a company files these for ANY of its listed classes (a
# warrant delisting while the common keeps trading). So this module only REPORTS the filings
# (``delisting_filings``); the judgment, whether one was filed near the tape's last bar, lives in
# ``pipeline/tape_health.py``.
DELISTING_FORMS = frozenset({"25-NSE", "25", "15-12B", "15-12G"})


@dataclass(frozen=True)
class DelistingFiling:
    """One SEC delisting-form filing (a member of ``DELISTING_FORMS``): the form type, its FILING
    date, the accession, the primary document and the company's CIK. The last three keep the
    filing citable (invariant #6) and let a reader open its document (``form4_doc_url``) to learn
    which security class it removes. ``cik`` is ``""`` when the submissions doc carries none."""

    form: str
    filed: date
    accession: str
    primary_doc: str = ""
    cik: str = ""


def delisting_filings(
    submissions: dict[str, Any], skips: SkipReporter | None = None
) -> tuple[DelistingFiling, ...]:
    """EVERY SEC delisting-form filing in a submissions JSON, newest first (a same-day tie keeps
    EDGAR's order); ``()`` when there are none. Deliberately does NOT pick one: which filing
    explains a stopped tape depends on the tape's last bar, which only the monitor has. A row with a
    blank or malformed date is reported to ``skips``, never guessed.
    """
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    accns = recent.get("accessionNumber", [])
    docs = recent.get("primaryDocument", [])
    dates = recent.get("filingDate", [])
    cik = str(submissions.get("cik") or "").strip()  # so the record can open its own document
    out: list[DelistingFiling] = []
    for i, form in enumerate(forms):
        if form not in DELISTING_FORMS:
            continue  # quiet: not a delisting form
        accession = accns[i] if i < len(accns) else ""
        filed = filed_or_report(
            dates[i] if i < len(dates) else None, skips, accession=accession, form=form
        )
        if filed is None:
            continue  # quiet: filed_or_report reported it
        out.append(
            DelistingFiling(
                form=form,
                filed=filed,
                accession=accession,
                primary_doc=docs[i] if i < len(docs) else "",
                cik=cik,
            )
        )
    out.sort(key=lambda d: d.filed, reverse=True)
    return tuple(out)


# The DEREGISTRATION forms: a Form 15 ends (or suspends) the duty to report under section 12(b),
# 12(g) or 15(d); the 15F variants are a foreign private issuer's. Kept HERE, beside
# ``DELISTING_FORMS``, and not in ``domain/edgar_forms.py``: it is evidence for the price-feed
# panel, never an input to a call.
DEREGISTRATION_FORMS = frozenset({"15-12B", "15-12G", "15-15D", "15F-12B", "15F-12G", "15F-15D"})

# The 8-K items that say what happened to the equity before a Form 15, with SEC's own item titles (Form 8-K).
# These titles are the ONLY words the evidence carries: a bankruptcy and an acquisition both end in a Form 15,
# and only one of them cancels the equity, so no word is ever read out of a filing's document.
DEREGISTRATION_EVENT_ITEMS: dict[str, str] = {
    "1.03": "Bankruptcy or Receivership",
    "2.01": "Completion of Acquisition or Disposition of Assets",
    "3.03": "Material Modification to Rights of Security Holders",
    "5.01": "Changes in Control of Registrant",
}
# A successor issuer's report under Rule 15d-5 (a reorganized company taking over the reporting duty, as on
# emergence from bankruptcy) is evidence by its FORM, whatever items it carries.
DEREGISTRATION_EVENT_FORMS = frozenset({"8-K15D5", "8-K15D5/A"})
# How far back from the Form 15 an 8-K event counts, in calendar days (the Form 15 day itself included).
DEREGISTRATION_EVENT_DAYS = 45


@dataclass(frozen=True)
class DeregistrationEvent:
    """One 8-K-family filing filed in the ``DEREGISTRATION_EVENT_DAYS`` up to a Form 15: its form, FILING
    date, accession, and the evidence items it carries (``DEREGISTRATION_EVENT_ITEMS`` codes, in EDGAR's
    order; ``()`` for an 8-K15D5 that carries none of them)."""

    form: str
    filed: date
    accession: str
    items: tuple[str, ...] = ()

    @property
    def item_titles(self) -> tuple[str, ...]:
        """SEC's titles for ``items``, in order — the only words the evidence ever shows."""
        return tuple(
            DEREGISTRATION_EVENT_ITEMS[c] for c in self.items if c in DEREGISTRATION_EVENT_ITEMS
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "form": self.form,
            "filed": self.filed.isoformat(),
            "accession": self.accession,
            "items": list(self.items),
        }


@dataclass(frozen=True)
class Deregistration:
    """A company's newest Form 15 (``DEREGISTRATION_FORMS``) and the 8-K events filed in the
    ``DEREGISTRATION_EVENT_DAYS`` up to it (newest first). Evidence for a never-priced basket name EDGAR
    lists no symbol for (``pipeline/tape_health.py`` puts it on that row only): display, never a class,
    never a call input. ``cik`` (from the doc, ``""`` when absent) lets each filing be linked on EDGAR.
    """

    form: str
    filed: date
    accession: str
    primary_doc: str = ""
    cik: str = ""
    events: tuple[DeregistrationEvent, ...] = ()
    unread_events: int = 0  # the stored events ``from_json`` could not read

    def describe(self) -> str:
        """``"<form> filed <date>; <event form> <date>: <SEC item titles>"``: the form, its date
        and each event with SEC's item titles (the nightly report's words)."""
        parts = [f"{self.form} filed {self.filed.isoformat()}"]
        for e in self.events:
            titles = ", ".join(e.item_titles)
            parts.append(f"{e.form} {e.filed.isoformat()}" + (f": {titles}" if titles else ""))
        return "; ".join(parts)

    def to_json(self) -> dict[str, Any]:
        """The run artifact's shape: item CODES only (the titles are derived from them on read)."""
        return {
            "form": self.form,
            "filed": self.filed.isoformat(),
            "accession": self.accession,
            "primary_doc": self.primary_doc,
            "cik": self.cik,
            "events": [e.to_json() for e in self.events],
        }

    @classmethod
    def from_json(cls, raw: object) -> Deregistration | None:
        """``to_json``'s inverse, fail-soft: ``None`` for anything without a form and a readable date; an
        event without them is counted in ``unread_events``, and only known item codes are kept."""
        if not isinstance(raw, dict) or not raw.get("form"):
            return None
        filed = _iso_date(raw.get("filed"))
        if filed is None:
            return None
        events = []
        unread = 0
        raw_events = raw.get("events")
        for e in raw_events if isinstance(raw_events, list) else []:
            e_filed = _iso_date(e.get("filed")) if isinstance(e, dict) else None
            if e_filed is None or not e.get("form"):
                unread += 1
                continue
            codes = e.get("items")
            items = tuple(
                str(c)
                for c in (codes if isinstance(codes, list) else [])
                if str(c) in DEREGISTRATION_EVENT_ITEMS
            )
            events.append(
                DeregistrationEvent(
                    form=str(e["form"]),
                    filed=e_filed,
                    accession=str(e.get("accession") or ""),
                    items=items,
                )
            )
        return cls(
            form=str(raw["form"]),
            filed=filed,
            accession=str(raw.get("accession") or ""),
            primary_doc=str(raw.get("primary_doc") or ""),
            cik=str(raw.get("cik") or ""),
            events=tuple(events),
            unread_events=unread,
        )


def _iso_date(v: object) -> date | None:
    try:
        return date.fromisoformat(str(v)) if v else None
    except (
        ValueError
    ):  # quiet: ``from_json`` counts the event; a form's own bad date reads as no form, which Admin flags
        return None


def deregistration(
    submissions: dict[str, Any], skips: SkipReporter | None = None
) -> Deregistration | None:
    """The company's NEWEST Form 15 (``DEREGISTRATION_FORMS``, by filing date; a same-day tie
    keeps EDGAR's order) with the 8-K-family filings (``CORPORATE_EVENT_FORMS``, the set
    ``form8k_filings`` walks) filed in the ``DEREGISTRATION_EVENT_DAYS`` up to it that carry an
    evidence item or are an 8-K15D5; ``None`` without a Form 15. Pure. A row with no readable date
    goes to ``skips``."""
    recent = submissions.get("filings", {}).get("recent", {}) or {}
    forms = recent.get("form", []) or []
    accns = recent.get("accessionNumber", []) or []
    docs = recent.get("primaryDocument", []) or []
    dates = recent.get("filingDate", []) or []
    items = recent.get("items", []) or []

    def at(arr: list[Any], i: int) -> str:
        v = arr[i] if i < len(arr) else None
        return "" if v is None else str(v)

    def filed_at(i: int) -> date | None:
        return filed_or_report(at(dates, i), skips, accession=at(accns, i), form=forms[i])

    form15: tuple[int, date] | None = None
    for i, form in enumerate(forms):
        filed = filed_at(i) if form in DEREGISTRATION_FORMS else None
        if filed is not None and (form15 is None or filed > form15[1]):
            form15 = (i, filed)
    if form15 is None:
        return None
    i15, filed15 = form15
    events: list[DeregistrationEvent] = []
    for i, form in enumerate(forms):
        if form not in CORPORATE_EVENT_FORMS:
            continue  # quiet: not an 8-K form
        filed = filed_at(i)
        if filed is None or not 0 <= (filed15 - filed).days <= DEREGISTRATION_EVENT_DAYS:
            continue  # quiet: outside the window, or filed_or_report reported it
        codes = tuple(
            c for c in parse_item_codes(at(items, i)) or () if c in DEREGISTRATION_EVENT_ITEMS
        )
        if codes or form in DEREGISTRATION_EVENT_FORMS:
            events.append(
                DeregistrationEvent(form=form, filed=filed, accession=at(accns, i), items=codes)
            )
    events.sort(key=lambda e: e.filed, reverse=True)
    return Deregistration(
        form=forms[i15],
        filed=filed15,
        accession=at(accns, i15),
        primary_doc=at(docs, i15),
        cik=str(submissions.get("cik") or "").strip(),
        events=tuple(events),
    )


def edgar_tickers(submissions: dict[str, Any]) -> tuple[str, ...]:
    """The company's CURRENT trading symbols as EDGAR lists them (the submissions ``tickers``
    array), stripped and upper-cased, in EDGAR's order — ``()`` when EDGAR lists none (or the key is
    absent).

    Read it as MEMBERSHIP, never ``tickers[0]``: EDGAR lists every current class side by side.
    ``()`` is honest absence (a delisted company typically lists none), never a rename."""
    return tuple(t for t in (str(x).strip().upper() for x in submissions.get("tickers") or []) if t)


@dataclass(frozen=True)
class FormerName:
    """One entry of EDGAR's ``formerNames``: a name the company filed under, and the window it was used
    (``since`` / ``until`` as EDGAR's own date strings, trimmed to ``YYYY-MM-DD``; ``""`` when absent).
    """

    name: str
    since: str = ""
    until: str = ""


@dataclass(frozen=True)
class NameChangeFiling:
    """An 8-K carrying item 5.03 (amendments to the articles / bylaws — where a corporate NAME change is
    reported): its filing date and accession, so a rename recommendation can cite the filing (#6).
    """

    filed: date
    accession: str


def entity_name(submissions: dict[str, Any]) -> str | None:
    """The company's CURRENT registered name as EDGAR states it (``name``), stripped; ``None`` when absent.
    Identity, never a fact."""
    return (str(submissions.get("name") or "")).strip() or None


def former_names(submissions: dict[str, Any]) -> tuple[FormerName, ...]:
    """EDGAR's ``formerNames`` in its own order (most recent first), blank names skipped:
    evidence that a company listed under a new symbol is the SAME filer. No key -> ``()``."""
    out: list[FormerName] = []
    for fn in submissions.get("formerNames") or []:
        name = str((fn or {}).get("name") or "").strip()
        if name:
            out.append(
                FormerName(
                    name=name,
                    since=str(fn.get("from") or "")[:10],
                    until=str(fn.get("to") or "")[:10],
                )
            )
    return tuple(out)


def name_change_filings(
    submissions: dict[str, Any], skips: SkipReporter | None = None
) -> tuple[NameChangeFiling, ...]:
    """Every ordinary 8-K / 8-K/A (``ORDINARY_8K_FORMS``) in the ``recent`` window that carries
    item 5.03, newest first: the filing a name change is reported under. Evidence for a rename
    recommendation (display only). Succession reports are excluded: their 5.03 is the successor's
    new charter, not a rename. A row with a malformed date is reported to ``skips``."""
    out: list[NameChangeFiling] = []
    for f in form8k_filings(submissions):
        if f["form"] not in ORDINARY_8K_FORMS:
            continue  # quiet: a succession report, not a rename
        if not f["items"] or "5.03" not in f["items"]:
            continue  # quiet: no item 5.03, or items not listed yet and read again nightly
        filed = filed_or_report(f["filed"], skips, accession=f["accession"], form=f["form"])
        if filed is None:
            continue  # quiet: filed_or_report reported it
        out.append(NameChangeFiling(filed=filed, accession=str(f["accession"] or "")))
    out.sort(key=lambda x: x.filed, reverse=True)
    return tuple(out)


def _acceptance_map(arrays: dict[str, Any]) -> dict[str, str]:
    """``{accession: raw acceptanceDateTime}`` from one block of EDGAR's parallel submission arrays.

    ONE implementation for both shapes the API serves: ``filings.recent`` nests the arrays under two keys,
    while an OLDER page (``filings.files[].name``) carries the very same array names at its TOP level. An
    entry with a blank/absent acceptance simply doesn't appear (the caller leaves the row NULL — #9).
    """
    accns = arrays.get("accessionNumber", [])
    accepts = arrays.get("acceptanceDateTime", [])
    return {
        accns[i]: accepts[i]
        for i in range(min(len(accns), len(accepts)))
        if accns[i] and accepts[i]
    }


def acceptance_times(submissions: dict[str, Any]) -> dict[str, str]:
    """Map every accession in a submissions JSON's ``recent`` window to its raw ``acceptanceDateTime``.

    The ownership document does not carry acceptance, so the enumeration is the only source. Older
    accessions roll into paginated ``filings.files[]``; ``acceptance_times_deep`` walks those.
    """
    return _acceptance_map(submissions.get("filings", {}).get("recent", {}))


# EDGAR names an older submissions page ``CIK<10 digits>-submissions-<3 digits>.json``. The name comes out
# of a fetched document and is then used as BOTH a URL suffix and a cache-file path, so it is validated
# against that exact shape before either — a name carrying ``../`` would otherwise write outside the cache
# dir. A name that fails is skipped and COUNTED (never silently), which is also the honest signal if EDGAR
# ever changes the convention.
_PAGE_NAME = re.compile(r"^CIK\d{10}-submissions-\d{3}\.json$")


def submissions_page_names(submissions: dict[str, Any]) -> list[str]:
    """The older-page filenames listed in ``filings.files[]`` (newest page first), validated.

    ``filings.files`` is EDGAR's pagination index: each entry is ``{name, filingCount, filingFrom,
    filingTo}`` and the named document holds the next 1,000-2,000 older filings. A company inside the
    ``recent`` window lists none, so this returns ``[]`` and a deep walk costs nothing extra for it.
    """
    files = submissions.get("filings", {}).get("files") or []
    out: list[str] = []
    for f in files:
        name = str((f or {}).get("name") or "").strip()
        if name and _PAGE_NAME.match(name):
            out.append(name)
    return out


def submissions_page_url(name: str) -> str:
    return f"{get_settings().sec_data_base}/submissions/{name}"


def fetch_submissions_page(client: EdgarClient, name: str) -> dict[str, Any]:
    """One older submissions page, through the SAME polite/cached client as every other EDGAR read.

    The cache key sits beside the company's own document (``submissions/<name>``), so the client
    treats it as mutable like the rest of that prefix: a refresh costs only bandwidth.
    """
    if not _PAGE_NAME.match(
        name
    ):  # belt-and-suspenders: never build a path from an unvalidated name
        raise ValueError(f"not an EDGAR submissions page name: {name!r}")
    return client.get_json(submissions_page_url(name), f"submissions/{name}")


def acceptance_times_deep(
    client: EdgarClient, submissions: dict[str, Any]
) -> tuple[dict[str, str], int, int]:
    """``acceptance_times`` PLUS every paginated older page — the full accession -> acceptance map.

    Returns ``(map, pages_read, pages_failed)``. One extra fetch per older page. A page that cannot
    be read is COUNTED and the walk continues: its accessions stay unresolved, never guessed.
    ``recent`` wins a key collision.
    """
    return _walk_deep(client, submissions, _acceptance_map)


def _walk_deep(
    client: EdgarClient,
    submissions: dict[str, Any],
    mapper: Callable[[dict[str, Any]], dict[str, Any]],
) -> tuple[dict[str, Any], int, int]:
    """``mapper`` over every paginated older page, then over ``recent`` (which wins any overlap — the freshest
    statement of the same value): ``(merged map, pages_read, pages_failed)``. An unreadable page is COUNTED
    and skipped (``_tolerable_page_error``); a systemic fault still raises."""
    merged: dict[str, Any] = {}
    pages_read = 0
    pages_failed = 0
    for name in submissions_page_names(submissions):
        try:
            page = fetch_submissions_page(client, name)
        except Exception as e:
            if not _tolerable_page_error(e):
                raise  # systemic (no User-Agent, a DB/config fault) — never absorbed into a page tally
            pages_failed += 1
            continue
        pages_read += 1
        merged.update(mapper(page))
    merged.update(mapper(submissions.get("filings", {}).get("recent", {})))
    return merged, pages_read, pages_failed


def _listing_map(arrays: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """``{accession: (filingDate, acceptanceDateTime)}`` from one block of EDGAR's parallel arrays (either
    shape — ``_acceptance_map``'s note); a missing entry reads ``""``."""
    accns = arrays.get("accessionNumber", [])
    dates = arrays.get("filingDate", [])
    accepts = arrays.get("acceptanceDateTime", [])
    return {
        a: (
            str(dates[i]) if i < len(dates) and dates[i] else "",
            str(accepts[i]) if i < len(accepts) and accepts[i] else "",
        )
        for i, a in enumerate(accns)
        if a
    }


def listings(submissions: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """``{accession: (filingDate, acceptanceDateTime)}`` for the ``recent`` window — what the acceptance
    clock judges a stored time by (``ingest.edgar.acceptance``; the ``backfill_accepted --drift`` repair).
    """
    return _listing_map(submissions.get("filings", {}).get("recent", {}))


def listings_deep(
    client: EdgarClient, submissions: dict[str, Any]
) -> tuple[dict[str, tuple[str, str]], int, int]:
    """``listings`` PLUS every paginated older page — ``acceptance_times_deep``'s walk, with filing dates."""
    return _walk_deep(client, submissions, _listing_map)


def _tolerable_page_error(e: Exception) -> bool:
    """Is ``e`` ONE older page's fetch/parse failure rather than a systemic one? ``CacheMiss``,
    ``json.JSONDecodeError``, ``InvalidBody`` or ``httpx.HTTPError``; anything else (a missing
    User-Agent) must abort. Narrowed to ``JSONDecodeError``, not bare ``ValueError``: the
    page-name guard's ``ValueError`` would mean a programming fault, which must abort loudly."""
    if isinstance(e, (CacheMiss, json.JSONDecodeError, InvalidBody)):
        return True
    try:
        import httpx  # lazy, mirroring the clients — the package imports without it
    except ImportError:  # pragma: no cover — with httpx absent, no httpx error can have been raised
        return False  # quiet: no httpx, so no httpx error; the caller raises it again
    return isinstance(e, httpx.HTTPError)


def parse_acceptance(raw: str | None) -> datetime | None:
    """Parse an EDGAR ``acceptanceDateTime`` ("2025-09-27T18:30:41.000Z") into a tz-aware UTC
    datetime.

    Empty or unparseable -> ``None``, never a raise or a guess. Tolerates a trailing ``Z`` and
    fractional seconds; a value with no offset is assumed UTC. A PARSE, not a judgment: SEC's listed
    time is not always right, so a leg that stores one checks it first
    (``ingest.edgar.acceptance``).
    """
    if not raw:
        return None
    s = raw.strip()
    if s.endswith("Z"):  # EDGAR's UTC suffix — datetime.fromisoformat wants +00:00 (pre-3.11)
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None  # quiet: read as no listed time; the filing date stands
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def parse_item_codes(raw: str | None) -> list[str] | None:
    """Parse EDGAR's comma-joined 8-K ``items`` string ("1.01,9.01") into item codes, or ``None``.

    ``None`` = UNKNOWN (absent or blank entry), never ``[]``, so "unresolved" and "no items" cannot
    conflate. The one items parser.
    """
    return [s.strip() for s in (raw or "").split(",") if s.strip()] or None


def form8k_filings(submissions: dict[str, Any]) -> list[dict[str, Any]]:
    """List a company's 8-K-family filings (``CORPORATE_EVENT_FORMS``, newest first) from a
    submissions JSON: ``{accession, form, filed, items, accepted}``. ``items`` is ``None`` when
    unresolved (no ``items`` array reads as unresolved). ``form`` rides verbatim, so succession
    reports are stored and a reader can skip them by form. ``recent`` window only.
    """
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    accns = recent.get("accessionNumber", [])
    dates = recent.get("filingDate", [])
    items = recent.get("items", [])
    accepts = recent.get("acceptanceDateTime", [])
    return [
        {
            "accession": accns[i],
            "form": f,
            "filed": dates[i],
            "items": parse_item_codes(items[i] if i < len(items) else None),
            # SEC's raw acceptanceDateTime ("" when absent); the ingest stores it only when trusted
            # (``ingest.edgar.acceptance.resolve_public_acceptance``)
            "accepted": accepts[i] if i < len(accepts) else "",
        }
        for i, f in enumerate(forms)
        if f in CORPORATE_EVENT_FORMS
    ]


# The 13D/G form-type universe, BOTH naming eras: EDGAR renamed "SC 13D" to "SCHEDULE 13D" when the
# structured-XML requirement landed, so an SC-only match would silently drop every newer filing. The
# D/G split is the detector's fire boundary (13D = intent, 13G = passive).
SCHEDULE13_D_FORMS = frozenset({"SC 13D", "SC 13D/A", "SCHEDULE 13D", "SCHEDULE 13D/A"})
SCHEDULE13_G_FORMS = frozenset({"SC 13G", "SC 13G/A", "SCHEDULE 13G", "SCHEDULE 13G/A"})
SCHEDULE13_FORMS = SCHEDULE13_D_FORMS | SCHEDULE13_G_FORMS


def schedule13_filings(submissions: dict[str, Any]) -> list[dict[str, Any]]:
    """List the 13D/G-family filings a company is the SUBJECT of (newest first) from ITS OWN
    submissions JSON: ``{accession, form, filed, primary_doc, accepted}``.

    EDGAR indexes an ownership schedule under both the filer and the subject, so the subject's own
    submissions lists every 13D/G filed about it. Matches ``SCHEDULE13_FORMS`` (both naming eras).
    ``primary_doc`` addresses the raw XML. ``recent`` window only.
    """
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    accns = recent.get("accessionNumber", [])
    dates = recent.get("filingDate", [])
    docs = recent.get("primaryDocument", [])
    accepts = recent.get("acceptanceDateTime", [])
    return [
        {
            "accession": accns[i],
            "form": f,
            "filed": dates[i],
            "primary_doc": docs[i] if i < len(docs) else "",
            # SEC's raw acceptanceDateTime ("" when absent), stored only when trusted
            "accepted": accepts[i] if i < len(accepts) else "",
        }
        for i, f in enumerate(forms)
        if f in SCHEDULE13_FORMS
    ]


def form4_doc_url(cik: str | int, accession: str, primary_doc: str) -> str:
    """The EDGAR Archives URL for a filing's RAW primary document.

    ``primary_doc`` from submissions is the XSL-rendered path (e.g. ``xslF345X06/wk-form4_*.xml``,
    ``xslSCHEDULE_13D_X01/primary_doc.xml``); the parseable raw document is the same filename in the
    accession root, so we drop the ``xsl.../`` dir. Form-agnostic.
    """
    doc = primary_doc.rsplit("/", 1)[-1]
    return f"{get_settings().sec_archives_base}/{int(cik)}/{accession.replace('-', '')}/{doc}"
