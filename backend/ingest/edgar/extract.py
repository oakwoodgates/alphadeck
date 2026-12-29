"""The scoring-fact filing parser: candidate facts from SEC companyfacts and the filing's own text.

- shares_outstanding: AUTO for one current cover count (judged against the period of report);
  otherwise FLAG with a label naming the observed condition.
- cash_burn: AUTO for a clean quarter of burn ending on the cited period, with cash of that date;
  otherwise FLAG.
- revenue_mix: always HUMAN, with the segment footnote or Item 1 located.

Deterministic; dials live in ``ExtractorConfig``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from itertools import combinations
from typing import Any

from domain.burn_pace import YtdPace, money, pace_caveat, pace_segment
from domain.config import DEFAULT_EXTRACTOR_CONFIG, ExtractorConfig
from domain.extraction import ExtractedFact, ExtractionResult, LocatedPassage, Tier
from domain.market_time import market_today
from domain.settings import get_settings
from ingest.edgar import class_economics, cover_dates, filing_order, inline_xbrl
from ingest.edgar.acceptance import (
    filing_date_bound,
    parse_filing_date,
    resolve_public_acceptance,
)
from ingest.edgar.client import EdgarClient
from ingest.edgar.converts import clean_filing_text, visible_text
from ingest.edgar.share_age import apply_age_limit
from ingest.edgar.submissions import fetch_submissions, filings_of
from skips.kinds import CASH_PART_UNREAD, SHARE_COUNT_PART_UNREAD
from skips.tally import SkipReporter

# ---------------------------------------------------------------------------------------------------------
# companyfacts helpers
# ---------------------------------------------------------------------------------------------------------


def _rows(facts: dict, tax: str, concept: str, unit: str) -> list[dict]:
    node = facts.get(tax, {}).get(concept)
    return node.get("units", {}).get(unit, []) if node else []


def _first(facts: dict, candidates: list[tuple[str, str]], unit: str) -> list[dict]:
    """The first candidate concept that has any rows. Readers use ``_newest``; tests compare the two
    rules."""
    for tax, concept in candidates:
        r = _rows(facts, tax, concept, unit)
        if r:
            return r
    return []


def _newest(
    facts: dict, candidates: list[tuple[str, str]], unit: str
) -> tuple[str, list[dict]] | None:
    """The candidate concept whose NEWEST row ends latest, with its rows; two concepts whose newest
    rows end on the same date go to the one listed first. ``None`` when no candidate has a row.

    Why not the first present label: a filer that changes labels would be read at the old label's
    last row.
    """
    best: tuple[str, str, list[dict]] | None = None
    for tax, concept in candidates:
        rows = _rows(facts, tax, concept, unit)
        if not rows:
            continue  # quiet: companyfacts has no rows under this label
        end = max(r["end"] for r in rows)
        if best is None or end > best[0]:  # strictly newer: a tie keeps the earlier-listed concept
            best = (end, concept, rows)
    return None if best is None else (best[1], best[2])


def _days(row: dict) -> int:
    s, e = date.fromisoformat(row["start"]), date.fromisoformat(row["end"])
    return (e - s).days


def _pick_instant(facts: dict, candidates: list[tuple[str, str]]) -> tuple[float, str, str] | None:
    """The latest balance-sheet (value, as-of end date, concept) from the most current candidate
    concept (``_newest``), or None. The date lets the cash composer state each input's as-of and
    catch a lagging companyfacts; the concept lets the note say what the value includes."""
    picked = _newest(facts, candidates, "USD")
    if picked is None:
        return None
    concept, rows = picked
    end = max(r["end"] for r in rows)
    at = [r for r in rows if r["end"] == end]
    return float(filing_order.latest(at)["val"]), end, concept


def _latest_instant(facts: dict, candidates: list[tuple[str, str]]) -> tuple[float, str] | None:
    """``_pick_instant`` without the concept: (value, as-of end date)."""
    picked = _pick_instant(facts, candidates)
    return None if picked is None else (picked[0], picked[1])


def _value_for_period(facts: dict, concept: str, start: str, end: str) -> float | None:
    at = [
        r
        for r in _rows(facts, "us-gaap", concept, "USD")
        if r.get("start") == start and r.get("end") == end
    ]
    return float(filing_order.first_listed(at)["val"]) if at else None


# ---------------------------------------------------------------------------------------------------------
# located-passage retrieval (deterministic — keyword/section, never interpretation)
# ---------------------------------------------------------------------------------------------------------


def _locate(
    text: str, source_ref: str, kind: str, anchors: list[str], window: int = 110
) -> LocatedPassage | None:
    """The first anchor found in the (cleaned) filing text -> a passage with a deterministic excerpt."""
    low = text.lower()
    for a in anchors:
        i = low.find(a.lower())
        if i >= 0:
            excerpt = re.sub(r"\s+", " ", text[max(0, i - window) : i + window]).strip()
            return LocatedPassage(
                kind=kind, source_ref=source_ref, anchor=a, excerpt=f"… {excerpt} …"
            )
    return None


# A FINANCIAL figure — either $-prefixed ("$ 2,350,090") or comma-grouped ("853,070"). Used to RANK
# candidate segment passages toward the actual revenue TABLE. CRUCIALLY it does NOT match bare
# integers — years (2024), CIKs (0001921865), or dates — because the filing text carries a huge
# inline-XBRL context block (dimension members + dates + CIK) that a plain digit-run regex scores as
# ultra-dense, burying the real table. A revenue table uses thousands separators / $; the XBRL dump
# does not — so requiring one of those is the discriminator.
_SEG_NUM_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?|\d{1,3}(?:,\d{3})+(?:\.\d+)?")


def _segment_passages(
    text: str, source_ref: str, anchors: list[str], window: int, keep: int = 3
) -> list[LocatedPassage]:
    """Up to ``keep`` windows around segment anchors, ranked by how many money figures each holds (a
    revenue table is number-dense; boilerplate mentions are not). When no window has a figure, the
    earliest hit alone; ``[]`` when no anchor is found."""
    low = text.lower()
    scored: list[tuple[int, int, str, str]] = []
    taken: list[int] = []
    for a in anchors:
        al, s = a.lower(), 0
        while (i := low.find(al, s)) >= 0:
            s = i + len(al)
            if any(abs(i - j) < window for j in taken):
                continue  # quiet: overlaps a window already taken
            taken.append(i)
            excerpt = re.sub(r"\s+", " ", text[max(0, i - window) : i + window]).strip()
            scored.append((len(_SEG_NUM_RE.findall(excerpt)), i, excerpt, a))
    if not scored:
        return []
    scored.sort(key=lambda t: (-t[0], t[1]))  # most figures first, then earliest
    top = [t for t in scored if t[0] > 0][:keep] or scored[
        :1
    ]  # numeric windows, else the earliest hit
    return [
        LocatedPassage(kind="segment", source_ref=source_ref, anchor=a, excerpt=f"… {e} …")
        for _, _, e, a in top
    ]


# ---------------------------------------------------------------------------------------------------------
# shares (market cap)
# ---------------------------------------------------------------------------------------------------------

# a per-class share count on the cover: a 6+ digit number within a short span of "Class X", in either
# order — "346,105,785 Class A common shares" or "18,953,594 shares of the registrant's Class A
# Common Stock". Scoped to the COVER (before "PART I") so financial-statement share figures don't
# leak in. ``[^.\d]`` keeps the match inside one phrase (no crossing a period or another number).
_COVER_CLASS_RE = re.compile(r"([\d,]{6,})\b[^.\d]{0,40}?\bClass\s+([A-Za-z])\b", re.IGNORECASE)


def _cover_classes(text: str) -> list[class_economics.ShareClass] | None:
    """The distinct per-class share counts printed on the COVER, one per class letter, or None (not a guess) when the
    cover does not yield two or more classes. How much each class counts is read by ``class_economics.weigh``: the
    letters say nothing about economics."""
    cut = text.lower().find("part i")
    cover = text[: cut if cut > 0 else 16000]
    by_class: dict[str, float] = {}
    for m in _COVER_CLASS_RE.finditer(cover):
        by_class.setdefault(m.group(2).upper(), float(m.group(1).replace(",", "")))
    if len(by_class) < 2:
        return None
    return [class_economics.ShareClass(f"Class {k}", v, letter=k) for k, v in by_class.items()]


# The class-economics flags (docs/SHARE_CLASSES.md). Each names
# one observed condition of a multi-class share count:
CLASS_ECONOMICS_UNREAD = (
    "class-economics-unread"  # a class whose share of earnings the filing's words do not state
)
CLASS_ECONOMICS_CONFLICT = "class-economics-conflict"  # two readings of one class disagree
CLASS_WEIGHTED = "class-weighted"  # a fraction or a conversion ratio was applied: never AUTO
# a class weighted 0 only by a sentence denying it dividends and a liquidation share: never AUTO
CLASS_ZERO_BY_DENIAL = "class-zero-by-denial"
EPS_BASE_DISAGREES = (
    "eps-base-disagrees"  # the weighted count is outside the tolerance of the EPS share base
)
EPS_BASE_UNSCALED = (
    "eps-base-unscaled"  # the EPS share base is tagged without its scale (181,311 for 181.3M)
)
CLASS_WEIGHT_UNCONFIRMED = (
    "class-weight-unconfirmed"  # the base cannot tell the weighting from the raw sum
)


@dataclass(frozen=True)
class ClassTerms:
    """The company's newest annual report, read as a second source of class terms: its cleaned
    ``text``, its URL (``ref``) and how the note names it (``label``, e.g. "10-K <accession>").
    """

    text: str
    ref: str
    label: str


def _weigh(
    classes: list[class_economics.ShareClass],
    text: str,
    ref: str,
    terms: ClassTerms | None,
    **kw: Any,
) -> tuple[class_economics.Weighting, list[LocatedPassage], str]:
    """Weigh the classes by the cited filing's words; when a class is left unread (never on a
    conflict), weigh again with the newest annual report's text (``terms``) appended, since a 10-Q
    rarely restates class rights. Returns (weighting, its passages, the note's sentence on the
    source); a passage from the annual report cites that report."""
    w = class_economics.weigh(classes, text, **kw)
    if terms is None or w.conflict or not w.unresolved:
        return w, class_economics.passages(w, ref), ""
    join = class_economics.TEXT_JOIN
    w = class_economics.weigh(classes, f"{text}{join}{terms.text}", **kw)
    cut = len(text) + len(join)
    passages: list[LocatedPassage] = []
    used = False
    for p in class_economics.passages(w, ref):
        if p.offset is not None and p.offset > len(text):
            p = p.model_copy(update={"source_ref": terms.ref, "offset": max(0, p.offset - cut)})
            used = True
        passages.append(p)
    said = (
        f" This filing does not state the classes' economics; the words quoted are from the company's newest annual "
        f"report ({terms.label})."
        if used
        else f" Neither this filing nor the newest annual report ({terms.label}) states them."
    )
    return w, passages, said


def _economics_flags(w: class_economics.Weighting) -> list[str]:
    if w.conflict:
        return [CLASS_ECONOMICS_CONFLICT]
    if w.unresolved:
        return [CLASS_ECONOMICS_UNREAD]
    return [
        *([CLASS_WEIGHTED] if w.ratio else []),
        *([CLASS_ZERO_BY_DENIAL] if w.zero_by_denial else []),
    ]


# The cover date's bound. The cover "as of" date is the filer's own XBRL context, taken verbatim,
# and a filer can mistype it (a year ten years out): left in, such a row is the newest ``end`` and
# beats every later cover.
COVER_AFTER_FILING = "cover-after-filing"


def cover_after_filing(asof: date, filed: date) -> bool:
    """True when a cover share count is dated after its filing's date, so it is refused (the one
    home of the rule). The bound is the filing date because companyfacts carries it on every row and
    no acceptance time, and a filing is never accepted after its filing date."""
    return asof > filed


@dataclass(frozen=True)
class RefusedCover:
    """One companyfacts cover-share row refused by ``cover_after_filing`` — what the note names."""

    asof: date
    filed: date
    value: float
    accession: str
    form: str


def screen_cover_rows(rows: list[dict]) -> tuple[list[dict], list[RefusedCover]]:
    """Split ``dei:EntityCommonStockSharesOutstanding`` rows into (kept, refused) by ``cover_after_filing``. A
    row with no filing date cannot be judged and is kept (never dropped silently, #9)."""
    kept: list[dict] = []
    refused: list[RefusedCover] = []
    for r in rows:
        filed = r.get("filed")
        if filed and cover_after_filing(date.fromisoformat(r["end"]), date.fromisoformat(filed)):
            refused.append(
                RefusedCover(
                    asof=date.fromisoformat(r["end"]),
                    filed=date.fromisoformat(filed),
                    value=float(r["val"]),
                    accession=r.get("accn") or "",
                    form=r.get("form") or "",
                )
            )
        else:
            kept.append(r)
    return kept, refused


def refused_cover_note(refused: list[RefusedCover]) -> str:
    """The sentence a candidate's note carries for its refused rows (stored with the fact on a ratify)."""
    rows = "; ".join(
        f"{r.value:,.0f} as of {r.asof.isoformat()} ({r.form or 'filing'} {r.accession}, filed "
        f"{r.filed.isoformat()})"
        for r in sorted(refused, key=lambda r: (r.asof, r.accession))
    )
    return (
        f"Refused {len(refused)} companyfacts cover row(s) dated after their own filing: {rows} — a cover "
        "count is never dated after its filing."
    )


def _shares(
    facts: dict,
    tenq_text: str,
    ref: str,
    period_end: date,
    *,
    raw: str | None = None,
    filed: date | None = None,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
    terms: ClassTerms | None = None,
    dropped: list[str] | None = None,
) -> ExtractedFact:
    """The shares candidate over the cover rows ``screen_cover_rows`` keeps; refused rows add the
    ``cover-after-filing`` flag and a sentence to the note. With the filing's ``raw`` document, a
    FLAG is re-read from its inline XBRL (``_inline_shares``) and the printed cover date is checked
    (``_printed_date``). ``dropped`` collects the inline cover counts that re-read cannot use.
    """
    rows, refused = screen_cover_rows(
        _rows(facts, "dei", "EntityCommonStockSharesOutstanding", "shares")
    )
    fact = _shares_candidate(rows, tenq_text, ref, period_end, terms, filed=filed)
    if raw is not None and fact.tier is Tier.FLAG:
        if dropped is not None:
            dropped.extend(inline_xbrl.unread_cover_counts(raw))
        fact = _inline_shares(fact, rows, raw, tenq_text, ref, period_end, filed, cfg, terms)
    if raw is not None:
        fact = _printed_date(fact, raw, ref, filed)
    if not refused:
        return fact
    note = fact.note
    if "no-companyfacts" in fact.flags:  # every cover row was refused: "no concept" would be untrue
        note = (
            "companyfacts' only cover-shares rows are dated after their own filing and the cover yielded no "
            "per-class counts — author the count from the located cover."
        )
    return fact.model_copy(
        update={
            "flags": _with(fact.flags, COVER_AFTER_FILING),
            "note": f"{note} {refused_cover_note(refused)}",
        }
    )


def _with(flags: list[str], flag: str) -> list[str]:
    return flags if flag in flags else [*flags, flag]


def _printed_date(fact: ExtractedFact, raw: str, ref: str, filed: date | None) -> ExtractedFact:
    """When the cover's printed "as of" date differs from its inline tag date, use the printed one,
    as FLAG with ``cover-date-disagrees`` and both dates in the note. Unchanged when the filing date
    is unknown, the tag date is not the candidate's, no printed sentence dates the count, or the
    printed date is after the filing."""
    if filed is None:
        return fact
    cover = inline_xbrl.read_cover(raw)
    if cover is None or cover.asof != fact.event_date:
        return fact
    passage = _inline_cover_passage(visible_text(raw), ref, cover)
    if passage is None:
        return fact
    printed = cover_dates.date_of_count(passage.excerpt, cover.counted[0].shown, filed)
    if printed is None or printed.how != "printed" or printed.day == cover.asof:
        return fact
    if printed.day > filed:
        return fact
    located = fact.located_passages
    if not any(cover.counted[0].shown in p.excerpt for p in located):
        located = [passage, *located]
    return fact.model_copy(
        update={
            "tier": Tier.FLAG,
            "event_date": printed.day,
            "flags": _with(fact.flags, cover_dates.COVER_DATE_DISAGREES),
            "located_passages": located,
            "note": (
                f'{fact.note} The cover prints "{printed.text}" for this count, while its inline XBRL dates it '
                f"{cover.asof.isoformat()}: the printed date is used; confirm it against the passage."
            ).strip(),
        }
    )


def _cited_accession(ref: str) -> str | None:
    """The accession an EDGAR archive document URL names (``ingest.shares.cited_filing``), else None."""
    from ingest.shares import cited_filing  # local: ingest.shares reads this module lazily too

    cited = cited_filing(ref)
    return cited[1] if cited is not None else None


def _cover_text_date(text: str, filed: date | None) -> date | None:
    """The one date the cover sentences holding the printed class counts state
    (``cover_dates.date_of_count``), or None: no filing date, a count with no printed date, two
    classes at two dates, or a date after the filing. ``text`` is the cleaned 10-Q, read up to
    "Part I" as ``_cover_classes`` reads it."""
    if filed is None:
        return None
    cut = text.lower().find("part i")
    cover = text[: cut if cut > 0 else 16000]
    shown: dict[str, str] = {}
    for m in _COVER_CLASS_RE.finditer(cover):
        shown.setdefault(m.group(2).upper(), m.group(1))
    days = set()
    for count in shown.values():
        d = cover_dates.date_of_count(cover, count, filed)
        if d is None or d.how != "printed":
            return None
        days.add(d.day)
    if len(days) != 1:
        return None
    (day,) = days
    return None if day > filed else day


# A companyfacts cover row from another filing than the one the candidate cites (a count from one
# filing under another filing's link)
COVER_ROW_OTHER_FILING = "cover-row-other-filing"


# A newer companyfacts cover count of another filing (a 10-Q/A or 10-K/A) that differs from the cited filing's own count,
# which is the one read: never auto-applied over the newer count, both named in the note
NEWER_COUNT_OTHER_FILING = "newer-count-other-filing"
# both name a cover row of another filing at least as new as the one read: each blocks AUTO on every later path
_OTHER_FILING_FLAGS = (NEWER_COUNT_OTHER_FILING, COVER_ROW_OTHER_FILING)


def _newer_other_count(rows: list[dict], ref: str) -> tuple[list[str], list[float], str] | None:
    """``(accessions, counts, date)`` of the newest cover rows when they are another filing's, newer than the cited
    filing's own rows and a different count; None otherwise (no citation, no row of the cited filing, an amendment that
    only re-dates the same count)."""
    cited = _cited_accession(ref)
    own = [r for r in rows if str(r.get("accn")) == cited] if cited is not None else []
    if not own:
        return None
    own_end = max(r["end"] for r in own)
    latest_end = max(r["end"] for r in rows)
    if latest_end <= own_end:
        return None
    other = [r for r in rows if r["end"] == latest_end and str(r.get("accn")) != cited]
    other_vals = sorted({float(r["val"]) for r in other})
    if not other or other_vals == sorted({float(r["val"]) for r in own if r["end"] == own_end}):
        return None
    return sorted({str(r.get("accn")) for r in other}), other_vals, latest_end


def _shares_candidate(
    rows: list[dict],
    tenq_text: str,
    ref: str,
    period_end: date,
    terms: ClassTerms | None = None,
    *,
    filed: date | None = None,
) -> ExtractedFact:
    """The companyfacts-and-text share-count candidate (``_shares_candidate_rows``), held as a FLAG naming a newer,
    different count of another filing when the cited filing's own row is the one read (``_newer_other_count``).
    """
    fact = _shares_candidate_rows(rows, tenq_text, ref, period_end, terms, filed=filed)
    newer = _newer_other_count(rows, ref)
    if newer is None:
        return fact
    accns, counts, on = newer
    own = (
        f"the cited filing's own count, {fact.value:,.0f} as of {fact.event_date.isoformat()}, is offered"
        if fact.value is not None
        else "the cited filing's own reading is offered"
    )
    return fact.model_copy(
        update={
            "tier": Tier.FLAG,
            "flags": _with(fact.flags, NEWER_COUNT_OTHER_FILING),
            "note": (
                f"{fact.note} companyfacts also has a newer cover count of another filing, "
                f"{', '.join(f'{v:,.0f}' for v in counts)} as of {on} ({', '.join(accns)}): {own}; confirm which count is "
                "current."
            ).strip(),
        }
    )


def _shares_candidate_rows(
    rows: list[dict],
    tenq_text: str,
    ref: str,
    period_end: date,
    terms: ClassTerms | None = None,
    *,
    filed: date | None = None,
) -> ExtractedFact:
    latest_end = max(r["end"] for r in rows) if rows else None
    vals = sorted({float(r["val"]) for r in rows if r["end"] == latest_end}) if rows else []
    # the located cover rides EVERY branch — on AUTO too (show-the-work: the pre-filled count is
    # approvable AND inspectable; the UI keeps it collapsed for AUTO, never a black-box value)
    passage = _locate(tenq_text, ref, "cover", ["shares of Class", "Class A", "outstanding"])
    located = [p for p in [passage] if p]
    # The newest row must come from the cited filing. A row of another filing (a count from one
    # filing under another's link) is offered as a FLAG naming both; a citation that names no
    # archive document is not checked.
    cited = _cited_accession(ref)
    newest_accns = sorted({str(r.get("accn")) for r in rows if r["end"] == latest_end})
    other_filing = cited is not None and bool(newest_accns) and cited not in newest_accns
    cited_rows = [r for r in rows if str(r.get("accn")) == cited] if cited is not None else []
    if other_filing and cited_rows:
        # a later filing (a 10-K/A's Part III, a 10-Q/A) re-dated the cover: the cited filing's own row is the count it
        # states, so it is read on the normal path (a different newer count is named and flagged by the caller)
        latest_end = max(r["end"] for r in cited_rows)
        vals = sorted({float(r["val"]) for r in cited_rows if r["end"] == latest_end})
        newest_accns, other_filing = [cited], False
    # the newest row is the cited filing's own (so its date is that filing's statement)
    own_row = cited is not None and newest_accns == [cited]
    # AUTO only when the cover concept is single-class AND current. ``period_end`` is the filing's
    # PERIOD OF REPORT: a 10-Q cover is dated "as of the latest practicable date" — AFTER the period
    # end, BEFORE the filing date — so a current cover always passes this gate (against the filing
    # date, no cover would).
    if (
        latest_end is not None
        and len(vals) == 1
        and date.fromisoformat(latest_end) >= period_end
        and other_filing
    ):
        return ExtractedFact(
            fact_type="shares_outstanding",
            tier=Tier.FLAG,
            value=vals[0],
            source="10-q-cover",
            source_ref=ref,
            event_date=date.fromisoformat(latest_end),
            flags=[COVER_ROW_OTHER_FILING],
            located_passages=located,
            note=(
                f"Cover-page shares outstanding as of {latest_end} (single class), from companyfacts' row of filing "
                f"{', '.join(newest_accns)}, not the cited filing {cited}: confirm the count against the cited "
                "filing's cover."
            ),
        )
    if latest_end is not None and len(vals) == 1 and date.fromisoformat(latest_end) >= period_end:
        return ExtractedFact(
            fact_type="shares_outstanding",
            tier=Tier.AUTO,
            value=vals[0],
            source="10-q-cover",
            source_ref=ref,
            event_date=date.fromisoformat(latest_end),
            located_passages=located,
            note=f"Cover-page shares outstanding as of {latest_end} (single class).",
        )
    # FLAG — three distinct observed conditions get three labels (#6: a flag is evidence, so it
    # names what was observed):
    classes = _cover_classes(
        tenq_text
    )  # >= 2 per-class counts located on the COVER text, else None
    if len(vals) > 1 or classes is not None:
        # multiple classes OBSERVED — either >1 distinct DEI values on the latest cover date, or >=2
        # per-class counts parsed from the cover itself. (Dual-class filers usually report DEI per class
        # with dimension members that companyfacts DROPS — so "no dei rows + a class-rich cover" is the
        # common dual-class shape.) Each class counts as the filing's words say
        # (``class_economics.weigh``); a class they do not decide leaves the candidate without a value.
        on = date.fromisoformat(latest_end) if latest_end else period_end
        if classes is None:
            value, flags = None, ["dual-class"]
            note = (
                "Multiple share-count values on the latest cover date and no per-class counts on the cover: no "
                "value offered. Author the count from the located cover, counting the classes that share in earnings."
            )
        else:
            w, said_passages, said = _weigh(classes, tenq_text, ref, terms)
            value, flags = w.figure, ["dual-class", *_economics_flags(w)]
            note = f"{class_economics.describe(w)}{said} Confirm against the located cover."
            located = [*located, *said_passages]
            # the printed classes are dated by their own cover sentence, else by companyfacts'
            # newest row only when that row is the cited filing's own (another filing's
            # undimensioned row can be years old)
            printed = _cover_text_date(tenq_text, filed)
            if printed is not None:
                on = printed
            elif latest_end is not None and own_row:
                on = date.fromisoformat(
                    latest_end
                )  # the cited filing's own companyfacts row: the same statement
            else:
                on = period_end
                flags.append(cover_dates.COUNT_UNDATED)
                note += (
                    f" The cover prints no single date of its own beside the class counts: dated at the period end "
                    f"{period_end.isoformat()}; confirm the date against the located cover."
                )
        return ExtractedFact(
            fact_type="shares_outstanding",
            tier=Tier.FLAG,
            value=value,
            source="10-q-cover",
            source_ref=ref,
            event_date=on,
            flags=flags,
            located_passages=located,
            note=note,
        )
    if vals:
        # a single-class count whose as-of date PREdates the filing's period — a lagging companyfacts,
        # not a class structure. Offer the stale value honestly, dated by ITS OWN as-of date (valid-time
        # honesty); the operator confirms currency against the located cover.
        return ExtractedFact(
            fact_type="shares_outstanding",
            tier=Tier.FLAG,
            value=vals[0],
            source="10-q-cover",
            source_ref=ref,
            event_date=date.fromisoformat(latest_end) if latest_end else period_end,
            flags=["stale-cover"],
            located_passages=located,
            note=f"Single-class cover count as of {latest_end} — OLDER than the filing period end "
            f"({period_end}); confirm currency against the located cover.",
        )
    return ExtractedFact(
        fact_type="shares_outstanding",
        tier=Tier.FLAG,
        value=None,
        source="10-q-cover",
        source_ref=ref,
        event_date=period_end,
        flags=["no-companyfacts"],
        located_passages=located,
        note="companyfacts has no cover-shares concept and the cover yielded no per-class counts — "
        "author the count from the located cover.",
    )


# The filing's own cover (docs/EXTRACTOR.md "Shares on the periodic path"). companyfacts drops the
# class dimension (every per-class cover count) and can lag combined multi-registrant filings, while
# the cited document tags the cover itself. ``class-outside-eps`` is not raised on new candidates:
# it inferred economics from a count gap that IPOs, buybacks and earn-outs also open. Stored
# candidates keep it.
CLASS_OUTSIDE_EPS = "class-outside-eps"
COMPANYFACTS_BEHIND = "companyfacts-behind"
# The cleaned-text span the cover's counts may occupy for one located passage: a retrieval window, not a cutoff (a
# cover too wide to locate keeps the old passage).
_COVER_SPAN = 1500
# the scales an EPS share base tagged without its ``scale`` attribute can be off by (181,311 for
# 181.3M)
_EPS_SCALES = (1_000, 1_000_000)


def _inline_shares(
    fact: ExtractedFact,
    rows: list[dict],
    raw: str,
    text: str,
    ref: str,
    period_end: date,
    filed: date | None,
    cfg: ExtractorConfig,
    terms: ClassTerms | None = None,
) -> ExtractedFact:
    """A FLAG share-count candidate re-read from the filing's inline XBRL cover: a multi-class cover
    goes to ``_multi_class``; one count newer than companyfacts' newest cover row is offered as
    ``companyfacts-behind``, or AUTO when ``_cover_applies``. ``fact`` is returned unchanged when
    the document tags no usable cover or one count no newer than companyfacts'; an inline date after
    the filing adds ``cover-after-filing``.
    """
    contexts = inline_xbrl.read_contexts(raw)
    cover = inline_xbrl.read_cover(raw, contexts)
    if cover is None:
        return fact
    if filed is not None and cover_after_filing(cover.asof, filed):
        return fact.model_copy(
            update={
                "flags": _with(fact.flags, COVER_AFTER_FILING),
                "note": f"{fact.note} Refused the filing's inline cover count {cover.figure:,.0f} as of "
                f"{cover.asof.isoformat()}, dated after its filing date {filed.isoformat()} — a cover count is never "
                "dated after its filing.",
            }
        )
    latest_end = max((r["end"] for r in rows), default=None)
    behind = latest_end is None or date.fromisoformat(latest_end) < cover.asof
    if not cover.multi_class and not behind:
        return fact
    eps = inline_xbrl.eps_share_base(
        raw, period_end, cfg.quarterly_span_min_days, cfg.pace_ytd_max_days, contexts
    )
    tol = cfg.cover_eps_tolerance
    passage = _inline_cover_passage(visible_text(raw), ref, cover)
    located = [passage] if passage else fact.located_passages
    cf_vals = sorted({float(r["val"]) for r in rows if r["end"] == latest_end})
    cf_row = (
        f"companyfacts' newest cover row: {', '.join(f'{v:,.0f}' for v in cf_vals)} as of {latest_end}"
        if latest_end
        else "companyfacts has no cover-shares row"
    )
    # a flag naming another filing's cover row (``_shares_candidate``) is carried only while that row is not older
    # than the filing's own inline cover: a newer count elsewhere still blocks AUTO. Past it (companyfacts behind the
    # cover, the one-count path's only case), the row is older than the count read and the flag is stale.
    carried = [] if behind else [f for f in _OTHER_FILING_FLAGS if f in fact.flags]
    cited = _cited_accession(ref)
    # the other filing(s) the carried flag names: the newest rows' accessions that are not the cited filing's
    carried_accns = sorted(
        {str(r.get("accn")) for r in rows if r["end"] == latest_end and str(r.get("accn")) != cited}
    )
    if cover.multi_class:
        return _multi_class(
            fact,
            cover,
            eps,
            raw,
            text,
            ref,
            period_end,
            filed,
            cfg,
            located,
            cf_row,
            contexts,
            terms,
            carried=carried,
            carried_accns=carried_accns,
        )
    gap = _eps_gap(cover.figure, eps)
    applied = _cover_applies(cover, gap, period_end, filed, tol)
    flags = [] if applied else [COMPANYFACTS_BEHIND]
    if applied:
        assert gap is not None and tol is not None
        note = (
            f"Cover shares from the filing's own inline XBRL as of {cover.asof.isoformat()}: "
            f"{' + '.join(f'{c.label} {c.value:,.0f}' for c in cover.counted)}.{_set_aside_note(cover)} "
            f"{_eps_note(eps)} The count is {gap:+.2%} from it, within {tol:.0%}: applied automatically (plain classes "
            f"of common stock, one as-of date between the period end and the filing date). {cf_row} (not used)."
        )
    else:
        note = (
            f"The filing's own cover count (inline XBRL): {cover.figure:,.0f} as of {cover.asof.isoformat()}; "
            f"companyfacts is behind the filing ({cf_row}).{_set_aside_note(cover)} {_eps_note(eps)} Confirm "
            "against the located cover."
        )
    return fact.model_copy(
        update={
            "tier": Tier.AUTO if applied else fact.tier,
            "value": cover.figure,
            "event_date": cover.asof,
            "flags": flags,
            "located_passages": located,
            "note": note,
        }
    )


def _multi_class(
    fact: ExtractedFact,
    cover: inline_xbrl.CoverReading,
    eps: inline_xbrl.EpsBase | None,
    raw: str,
    text: str,
    ref: str,
    period_end: date,
    filed: date | None,
    cfg: ExtractorConfig,
    located: list[LocatedPassage],
    cf_row: str,
    contexts: dict[str, inline_xbrl.Context],
    terms: ClassTerms | None = None,
    *,
    carried: list[str] | None = None,
    carried_accns: list[str] | None = None,
) -> ExtractedFact:
    """The multi-class branch of ``_inline_shares``: weigh, check against the EPS share base, decide the tier.
    ``carried``: the candidate's flags naming another filing's newer cover row; kept, and never AUTO beside them, the
    other filing named by its accession (``carried_accns``).
    """
    tol = cfg.cover_eps_tolerance
    classes = [
        class_economics.class_from_member(
            c.member, c.label, c.value, inline_xbrl.printed_after(raw, c.offset)
        )
        for c in cover.counted
    ]
    w, class_passages, said = _weigh(
        classes,
        text,
        ref,
        terms,
        eps_per_share=_eps_equal(cover, eps, raw, contexts),
        eps_classes=_eps_classes(cover, eps),
        cfg=cfg,
    )
    figure = w.figure
    flags = ["dual-class", *_economics_flags(w)]
    gap = scale = None
    base = eps.figure if eps is not None else None
    if figure is not None and base and tol is not None:
        scale = _eps_scale(figure, base, tol)
        if scale is not None:
            flags.append(EPS_BASE_UNSCALED)
        else:
            gap = (figure - base) / base
            if abs(gap) > tol:
                flags.append(EPS_BASE_DISAGREES)
            elif w.zero and not w.ratio and not _base_confirms(w, base, tol, cfg):
                flags.append(CLASS_WEIGHT_UNCONFIRMED)
    flags += carried or []
    applied = (
        figure is not None
        and flags == ["dual-class"]
        and _cover_applies(cover, gap, period_end, filed, tol)
    )
    named = f" ({', '.join(carried_accns)})" if carried_accns else ""
    other = (
        f" companyfacts has a cover count of another filing{named} not older than this cover (the candidate's "
        "earlier reading named it): confirm which count is current."
        if carried
        else ""
    )
    total = (
        f" The filing also tags {cover.total.label} {cover.total.value:,.0f}, their total, not added again."
        if cover.total
        else ""
    )
    head = (
        f"Cover shares from the filing's own inline XBRL as of {cover.asof.isoformat()}. "
        f"{class_economics.describe(w)}{said}{total}{_set_aside_note(cover)} {_eps_note(eps)}"
    )
    if applied:
        assert gap is not None and tol is not None
        check = (
            f" The weighted count is {gap:+.2%} from it, within {tol:.0%}: applied automatically (every class weighted "
            "0 or 1 by the filing's words, plain classes of common stock, one as-of date between the period end and "
            "the filing date)."
        )
    elif scale is not None:
        assert base is not None
        check = (
            f" The EPS share base {base:,.0f} is the weighted count over {scale:,}: read as tagged without its scale "
            f"(x{scale:,} = {base * scale:,.0f}), not as a class outside earnings; one reading only, so not applied."
        )
    elif EPS_BASE_DISAGREES in flags:
        assert gap is not None and tol is not None
        check = (
            f" The weighted count is {gap:+.2%} from it, outside {tol:.0%} (shares issued or bought back in the "
            "quarter, a class changed, or a class read wrong): confirm before approving."
            f"{_outside_note(inline_xbrl.classes_outside_eps(cover, eps), eps, cover, tol)}"
        )
    elif CLASS_WEIGHT_UNCONFIRMED in flags:
        check = (
            f" The weighted count is within {tol:.0%} of the base, but so is another choice of classes (the raw sum is "
            f"{w.raw:,.0f}): the base cannot confirm which classes share in earnings; confirm before approving."
        )
    elif figure is None:
        check = _outside_note(inline_xbrl.classes_outside_eps(cover, eps), eps, cover, tol)
    else:
        check = " Confirm against the located cover."
    return fact.model_copy(
        update={
            "tier": Tier.AUTO if applied else fact.tier,
            "value": figure,
            "event_date": cover.asof,
            "flags": [] if applied else flags,
            "located_passages": [*located, *class_passages],
            "note": f"{head}{check} {cf_row} (not used).{other}",
        }
    )


def _eps_gap(figure: float, eps: inline_xbrl.EpsBase | None) -> float | None:
    """How far a cover figure is from the EPS share base, as a fraction of the base (+ above it); None without a
    positive base."""
    if eps is None or eps.figure is None or eps.figure <= 0:
        return None
    return (figure - eps.figure) / eps.figure


def _eps_scale(figure: float, base: float, tol: float) -> int | None:
    """The factor (1,000 or 1,000,000) by which an EPS share base tagged without its ``scale``
    attribute falls short of the weighted cover count: the base times the factor is within ``tol``
    of the count, and the base itself is nowhere near it. None otherwise. Detected and named, never
    applied: the base is then one reading, not two.
    """
    if base <= 0 or abs(figure - base) / base <= 0.5:
        return None
    for k in _EPS_SCALES:
        if abs(figure - base * k) / (base * k) <= tol:
            return k
    return None


def _base_confirms(
    w: class_economics.Weighting, base: float, tol: float, cfg: ExtractorConfig
) -> bool:
    """True when the EPS share base picks out the weighting: of every choice of classes counted
    whole (each 0 or 1), the weighting's is the only one whose sum lies within ``tol`` of the base.
    Classes at most ``token_class_max_shares``, token classes and ratio weights are not enumerated.
    """
    if w.figure is None:
        return False
    sized = [c for c in w.classes if c.how != "token" and c.weight in (0.0, 1.0)]
    big = [c for c in sized if c.cls.value > cfg.token_class_max_shares]
    chosen = frozenset(i for i, c in enumerate(big) if c.weight == 1.0)
    hits = [
        frozenset(s)
        for k in range(1, len(big) + 1)
        for s in combinations(range(len(big)), k)
        if abs(sum(big[i].cls.value for i in s) - base) / base <= tol
    ]
    return hits == [chosen]


def _matching(cover: inline_xbrl.CoverReading, members: list[str]) -> dict[int, list[str]]:
    keys = {i: inline_xbrl.class_key(c.member) for i, c in enumerate(cover.counted) if c.member}
    return {i: [m for m in members if inline_xbrl.class_key(m) == k] for i, k in keys.items()}


def _eps_classes(
    cover: inline_xbrl.CoverReading, eps: inline_xbrl.EpsBase | None
) -> frozenset[int]:
    """The cover classes that have a per-class EPS share count of their own (above zero) in the EPS share base."""
    if eps is None:
        return frozenset()
    members = [m for m, v in eps.by_class if v > 0]
    return frozenset(i for i, hits in _matching(cover, members).items() if hits)


def _eps_equal(
    cover: inline_xbrl.CoverReading,
    eps: inline_xbrl.EpsBase | None,
    raw: str,
    contexts: dict[str, inline_xbrl.Context],
) -> class_economics.Evidence | None:
    """Weight-1 evidence from the filing's per-class basic EPS: every counted class has its own
    fact for the EPS share base's period, with only the class dimension, and the values are equal exactly as reported.
    One class with a per-class EPS and another without is not evidence. None otherwise."""
    if eps is None:
        return None
    per = inline_xbrl.eps_per_share_by_class(raw, eps, contexts)
    if not per:
        return None
    hits = _matching(cover, list(per))
    if len(hits) != len(cover.counted) or any(not h for h in hits.values()):
        return None
    # a class may carry two facts of the same value (a SPAC's redemption-status member beside its class member);
    # $0.00 across every class (a breakeven / pre-revenue quarter) does not prove 1:1 economic parity
    vals = {per[m][0] for h in hits.values() for m in h}
    if len(vals) != 1 or next(iter(vals)) == 0.0:
        return None
    got = [(cover.counted[i], per[h[0]]) for i, h in sorted(hits.items())]
    each = ", ".join(f"{c.label} {shown}" for c, (_, shown) in got)
    return class_economics.Evidence(
        f"The filing's per-class basic EPS for {eps.start.isoformat()} to {eps.end.isoformat()}: {each}, the same "
        "for every class.",
        -1,
        "per-class basic EPS",
    )


def _cover_applies(
    cover: inline_xbrl.CoverReading,
    gap: float | None,
    period_end: date,
    filed: date | None,
    tol: float | None,
) -> bool:
    """True when an inline cover reading may be AUTO: one as-of date between the period end and the
    filing date, plain classes of common stock (``CoverReading.plain``), and the figure within
    ``tol`` of the same filing's EPS share base (the independent second reading). Never with ``tol``
    None or no filing date. ``_multi_class`` adds its own class-weight conditions."""
    if tol is None or gap is None or filed is None:
        return False
    if not cover.plain or len(cover.instants) != 1:
        return False
    return period_end <= cover.asof <= filed and abs(gap) <= tol


def _set_aside_note(cover: inline_xbrl.CoverReading) -> str:
    """One sentence per reason a cover count was not counted, plus the ADS caution when an ADR line is set aside."""
    if not cover.set_aside:
        return ""
    by_why: dict[str, list[str]] = {}
    for c, why in cover.set_aside:
        by_why.setdefault(why, []).append(f"{c.label} {c.value:,.0f}")
    out = "".join(f" Not counted, {why}: {', '.join(items)}." for why, items in by_why.items())
    if any("ADR" in why for why in by_why):
        out += " The count is of ordinary shares: check the ADS ratio before approving (the price may be per ADS)."
    return out


def _eps_note(eps: inline_xbrl.EpsBase | None) -> str:
    if eps is None or eps.figure is None:
        return "No EPS share base for the period is tagged in the document."
    per_class = (
        f" (per class: {', '.join(f'{inline_xbrl.member_label(m)} {v:,.0f}' for m, v in eps.by_class)})"
        if eps.by_class
        else ""
    )
    doubled = (
        " The per-class facts list the same shares twice, by redemption status and by class: each counted once (left "
        f"out: {', '.join(f'{inline_xbrl.member_label(m)} {v:,.0f}' for m, v in eps.doubled)})."
        if eps.doubled
        else ""
    )
    return (
        f"EPS share base (basic weighted average, {eps.start.isoformat()} to {eps.end.isoformat()}): "
        f"{eps.figure:,.0f}{per_class}.{doubled}"
    )


def _outside_note(
    outside: inline_xbrl.OutsideEps | None,
    eps: inline_xbrl.EpsBase | None,
    cover: inline_xbrl.CoverReading,
    tol: float | None = None,
) -> str:
    """A note-only hint: which part of the cover the EPS share base is nearest, never a weight. A
    base that is the raw sum over 1,000 or 1,000,000 (``_eps_scale``) is named as printed without
    its scale, not as a part."""
    if eps is None or eps.figure is None:
        return ""
    scale = _eps_scale(cover.figure, eps.figure, tol) if tol is not None else None
    if scale is not None:
        unit = "thousands" if scale == 1_000 else "millions"
        return (
            f" A hint from the counts: the EPS share base {eps.figure:,.0f} is the raw sum of the classes, "
            f"{cover.figure:,.0f}, over {scale:,}: an EPS base printed in {unit}, not a class outside earnings."
        )
    if outside is None:
        return ""
    if outside.how == "per-class":
        names = " and ".join(f"{c.label} ({c.value:,.0f})" for c in outside.outside)
        return (
            f" A hint from the counts: the per-class EPS facts name no class for {names} (the other classes sum to "
            f"{outside.inside_sum:,.0f})."
        )
    inside = " + ".join(f"{c.label} {c.value:,.0f}" for c in outside.inside)
    return (
        f" A hint from the counts: the EPS share base {eps.figure:,.0f} is nearer part of the cover ({inside}) than "
        f"its raw sum {cover.figure:,.0f}."
    )


def _shown_re(shown: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\d.,]){re.escape(shown)}(?![\d]|[.,]\d)")


def _inline_cover_passage(
    text: str, ref: str, cover: inline_xbrl.CoverReading
) -> LocatedPassage | None:
    """The cover passage: the first place in the visible text (``converts.visible_text``, never the
    hidden inline-XBRL header) where the cover's counts, as printed, appear in document order within
    ``_COVER_SPAN``. None when they are not found together. Why not ``_locate``: its first anchor
    hit is often another note."""
    counts = sorted(
        [*cover.counted, *([cover.total] if cover.total else [])], key=lambda c: c.offset
    )
    first, rest = counts[0].shown, [c.shown for c in counts[1:]]
    for m in _shown_re(first).finditer(text):
        last = m.end()
        for shown in rest:
            hit = _shown_re(shown).search(text, m.start(), m.start() + _COVER_SPAN)
            if hit is None:
                break
            last = max(last, hit.end())
        else:
            excerpt = re.sub(r"\s+", " ", text[max(0, m.start() - 110) : last + 110]).strip()
            return LocatedPassage(
                kind="cover",
                source_ref=ref,
                anchor=first,
                excerpt=f"… {excerpt} …",
                offset=m.start(),
            )
    return None


# ---------------------------------------------------------------------------------------------------------
# cash + burn (runway)
# ---------------------------------------------------------------------------------------------------------

# Every candidate list below is read by ``_pick_instant``: the most CURRENT label wins, the listed order only
# breaks a tie (the same newest date). The cash order puts the BALANCE-SHEET lines first, so a company that
# reports its balance-sheet cash as currently as the restricted-cash total reads the balance-sheet line.
_CASH = [
    ("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
    ("us-gaap", "CashAndCashEquivalentsAtCarryingValueIncludingDiscontinuedOperations"),
    # ``Cash`` is a balance-sheet line; the restricted-cash total is the cash-flow statement's, so
    # it is LAST and the note says it includes restricted cash (``_RESTRICTED``).
    ("us-gaap", "Cash"),
    ("us-gaap", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"),
]
# The cash concept whose value INCLUDES restricted cash — stated in the note whenever it is the source.
_RESTRICTED = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
# The cash composition (``docs/EXTRACTOR.md``, "The uniform cash rule"): cash + equivalents + ALL
# marketable securities, current and noncurrent. The investment lists below are NOT read through
# ``_pick_instant``: every tag is read AT the cash date (a balance sheet is one date), and among the
# tags present there the LARGEST value is taken, never the sum, because they often restate one
# another (an AFS tag can equal ``ShortTermInvestments``). Every tag seen is named. Short-term
# investments (current).
_STI = [
    ("us-gaap", "ShortTermInvestments"),
    ("us-gaap", "MarketableSecuritiesCurrent"),
    ("us-gaap", "AvailableForSaleSecuritiesCurrent"),
    ("us-gaap", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"),
    ("us-gaap", "DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent"),
    ("us-gaap", "HeldToMaturitySecuritiesCurrent"),
    ("us-gaap", "OtherShortTermInvestments"),
    ("us-gaap", "CertificatesOfDepositAtCarryingValue"),
    ("us-gaap", "TimeDepositsAtCarryingValue"),
    # a balance-sheet line of debt securities, current. ``ExtractorConfig.debt_securities_counted``
    # off leaves it out (``_counted``).
    ("us-gaap", "DebtSecuritiesCurrent"),
]
# Long-term MARKETABLE securities: noncurrent lines that are explicitly debt securities, which the written rule
# counts (long-dated Treasuries, for example).
_LT_MARKETABLE = [
    ("us-gaap", "MarketableSecuritiesNoncurrent"),
    ("us-gaap", "AvailableForSaleSecuritiesNoncurrent"),
    ("us-gaap", "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent"),
    # the noncurrent sibling of the short-term ex-accrued-interest tag
    ("us-gaap", "DebtSecuritiesAvailableForSaleExcludingAccruedInterestNoncurrent"),
    ("us-gaap", "HeldToMaturitySecuritiesNoncurrent"),
    ("us-gaap", "DebtSecuritiesNoncurrent"),  # the noncurrent debt-securities line
]
# The debt-securities tags: counted only while ``ExtractorConfig.debt_securities_counted`` is on,
# else named in a FLAG's note.
_DEBT_SECURITIES = ("DebtSecuritiesCurrent", "DebtSecuritiesNoncurrent")


def _counted(tags: list[tuple[str, str]], cfg: ExtractorConfig) -> list[tuple[str, str]]:
    """An investment list as the composition reads it: the debt-securities tags only while their
    dial is on."""
    return (
        tags if cfg.debt_securities_counted else [t for t in tags if t[1] not in _DEBT_SECURITIES]
    )


# The composition guards: a cash-like tag can sit on a line that is not a cash-like investment.
# Equity securities are never counted; their balances are also the evidence that an investment tag
# of EQUAL value on the same date is that equity line under a cash-like tag
# (``investments_equity_guard``).
_EQUITY_SECURITIES = (
    "EquitySecuritiesFvNi",
    "EquitySecuritiesFvNiCurrent",
    "EquitySecuritiesFVNINoncurrent",
    "EquitySecuritiesFvNiCurrentAndNoncurrent",
    "EquitySecuritiesFvNiAndWithoutReadilyDeterminableFairValue",
    "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount",
    "AvailableForSaleSecuritiesEquitySecurities",
    "AvailableForSaleSecuritiesEquitySecuritiesCurrent",
    "AvailableForSaleSecuritiesEquitySecuritiesNoncurrent",
    "MarketableSecuritiesEquitySecurities",
    "TradingSecuritiesEquity",
)
# The statement tables (``investments_statement_guard``): a table of the raw document holding the
# registrant's own cash fact, or one of these balance-sheet totals, on the cash date. A counted
# investment tagged on that date outside them and only in a DEFERRED-TAX table (one holding a
# ``_DEFERRED_TAX`` fact) is a tax-note line, never a balance. Not "anywhere outside the
# statements": filers tag real debt securities only in an investments note or in prose, the balance
# sheet printing them inside a broader line.
_STATEMENT_TOTALS = frozenset(
    {"Assets", "AssetsCurrent", "AssetsNoncurrent", "LiabilitiesAndStockholdersEquity"}
)
_DEFERRED_TAX = ("DeferredTax", "DeferredIncomeTax")
# the annual path's flag: an investment seen, quoted, not counted
_UNCONFIRMED = "investments-unconfirmed"


# UNSPLIT debt-security TOTALS, each mapped to its own (current, noncurrent) parts. Debt only:
# ``AvailableForSaleSecurities`` and ``MarketableSecurities`` can hold equity stakes and are never
# read. A total is not a plain addend: it may restate parts already read, and filers often tag
# securities classed as CASH EQUIVALENTS into it, or restricted holdings. So (``_compose``): beside
# its own parts it is only a CHECK (parts above it -> ``investments-unreconciled``; a total above
# them leaves the excess uncounted, named); beside other investment tags it is named, not counted;
# ALONE on the cash date it is counted only when the same-dated combined line confirms cash + it
# (AUTO). Otherwise it is QUOTED, NOT ADDED, and FLAGGED ``investments-unreconciled``: a steward's
# approve stores the offered number, so the offer is the conservative one.
_DEBT_TOTALS: dict[str, tuple[str, str]] = {
    "AvailableForSaleSecuritiesDebtSecurities": (
        "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
        "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent",
    ),
    "DebtSecuritiesAvailableForSaleExcludingAccruedInterest": (
        "DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent",
        "DebtSecuritiesAvailableForSaleExcludingAccruedInterestNoncurrent",
    ),
}
# NEVER cash: the generic long-term investments line and its kin, often stakes in other companies.
# Read only to NAME a same-dated one in the note as not counted. Equity securities and restricted
# investments are never read at all.
_NOT_CASH = [
    ("us-gaap", "LongTermInvestments"),
    ("us-gaap", "EquityMethodInvestments"),
    ("us-gaap", "OtherLongTermInvestments"),
    ("us-gaap", "LongTermInvestmentsAndReceivablesNet"),
]
# The combined line: never an addend, only the check that cash + short-term investments reconcile to it.
_COMBINED = "CashCashEquivalentsAndShortTermInvestments"
# Balance-sheet nesting (narrower, wider): on one date the narrower line can never exceed the wider one. ``Cash``
# below cash-and-equivalents is its cash part, consistent; ``Cash`` ABOVE it is a contradiction
# -> ``cash-tags-disagree``.
_CASH_NESTING = (
    ("Cash", "CashAndCashEquivalentsAtCarryingValue"),
    ("Cash", "CashAndCashEquivalentsAtCarryingValueIncludingDiscontinuedOperations"),
    ("Cash", _RESTRICTED),
    (
        "CashAndCashEquivalentsAtCarryingValue",
        "CashAndCashEquivalentsAtCarryingValueIncludingDiscontinuedOperations",
    ),
    ("CashAndCashEquivalentsAtCarryingValue", _RESTRICTED),
)
# Operating cash flow, read like cash under its most CURRENT label (``_newest``): a filer can move
# its operating total to the continuing-operations tag. When both tags reach the same newest period,
# the plain tag (the statement's total, continuing plus discontinued) is listed first and wins the
# tie. The note names the tag.
_OCF = "NetCashProvidedByUsedInOperatingActivities"
_OCF_CONTINUING = "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"
_OCF_TAGS = [("us-gaap", _OCF), ("us-gaap", _OCF_CONTINUING)]
# routine working-capital changes — NORMAL operations, never a one-time item (inventory swings,
# trade receivables/payables, deferred revenue, prepaids, leases). These can be LARGE relative to a
# small burn (an inventory swing can exceed the whole op-cash-use) yet are not one-time — excluded
# by CATEGORY, not size.
_ROUTINE_WC = (
    "inventor",
    "receivable",
    "deferredrevenue",
    "contractwithcustomer",
    "prepaid",
    "otheroperatingcapital",
    "operatinglease",
    "accountspayable",
    # the AGGREGATE working-capital line, a sum of routine lines and not a line item ("Net changes
    # in operating assets and liabilities"); routine only while
    # ``ExtractorConfig.operating_capital_routine`` is on
    "increasedecreaseinoperatingcapital",
)
_OPERATING_CAPITAL = "increasedecreaseinoperatingcapital"
# The reconciliation lines' tag prefix (the one-time check reads every such us-gaap line).
_LINE_PREFIX = "IncreaseDecreaseIn"


def _is_routine_wc(concept: str, cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG) -> bool:
    c = concept.lower()
    if "accrued" in c or "settlement" in c or "milestone" in c:
        return False  # an accrued/settlement line can carry a one-time obligation
    return any(
        s in c for s in _ROUTINE_WC if s != _OPERATING_CAPITAL or cfg.operating_capital_routine
    )


def _is_one_time_candidate(concept: str, cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG) -> bool:
    """A NON-ROUTINE operating-activities reconciliation line — an accrued/settlement change, not routine
    working capital and not a non-cash add-back (SBC/D&A don't start with ``IncreaseDecreaseIn``). This is
    where a one-time settlement PAYMENT lands.
    """
    return concept.startswith(_LINE_PREFIX) and not _is_routine_wc(concept, cfg)


# A QUARTER DERIVED ACROSS FILINGS (docs/EXTRACTOR.md "The burn"). Two filings can date one fiscal
# year's start days apart (a 52/53-week year), so no earlier year to date has the same start. One of
# the same tag starting at most ``ExtractorConfig.ytd_start_slack_days`` away is subtracted and the
# quarter offered flagged, never AUTO.
YTD_DERIVED_ACROSS_FILINGS = "ytd-derived-across-filings"
# A QUARTER DERIVED ACROSS THE TWO OPERATING-CASH TAGS. A filer that moves its
# year to date from the plain total to the continuing-operations tag mid-year leaves no same-tag prior. The two tags
# measure the same thing only when no discontinued component exists, so the subtraction is offered only when
# ``_across_tags_prior`` proves it, and then always flagged, never AUTO (Rule zero).
YTD_DERIVED_ACROSS_TAGS = "ytd-derived-across-tags"
# Look-back for the proof: rows ending within this many days before the year to date's start are read.
_ACROSS_TAGS_LOOKBACK_DAYS = 400


@dataclass(frozen=True)
class _Quarter:
    """The latest ~quarter of operating cash flow, with what it covers and where it came from.

    ``start`` is the native column's start, or the subtracted prior year to date's END for a derived
    quarter; ``days`` is the span the ``quarterly_span_*_days`` window judges. A derived quarter's
    ``ytd_start`` is the year to date's own start; ``prior_*`` describe the subtracted year to date.
    """

    value: float
    start: str
    end: str
    basis: str
    concept: str
    ytd_start: str = ""
    prior_start: str = ""
    prior_accn: str = ""
    prior_concept: str = (
        ""  # the subtracted year to date's tag when it is not ``concept`` (across tags)
    )
    prior_value: float = 0.0

    @property
    def days(self) -> int:
        return (date.fromisoformat(self.end) - date.fromisoformat(self.start)).days


def _quarter(facts: dict, cfg: ExtractorConfig) -> _Quarter | None:
    """The latest ~quarter of operating cash flow under the most current label (``_OCF_TAGS``), or
    None. ``basis`` names what the value is: ``quarter`` (a native column), ``derived`` (YTD minus
    the prior same-start YTD), ``ytd-derived-across-filings`` (``_near_start_prior``),
    ``ytd-derived-across-tags`` (``_across_tags_prior``), or ``ytd-raw`` (nothing to subtract: the
    raw YTD). The caller judges the span.
    """
    picked = _newest(facts, _OCF_TAGS, "USD")
    if picked is None:
        return None
    concept, rows = picked
    durations = [r for r in rows if r.get("start")]
    if not durations:
        return None
    latest_end = max(r["end"] for r in durations)
    at_end = [r for r in durations if r["end"] == latest_end]
    shortest = min(_days(r) for r in at_end)
    row = filing_order.first_listed([r for r in at_end if _days(r) == shortest])
    if _days(row) <= cfg.quarterly_span_max_days:
        return _Quarter(float(row["val"]), row["start"], row["end"], "quarter", concept)
    priors = [r for r in durations if r["start"] == row["start"] and r["end"] < row["end"]]
    prior_end = max((r["end"] for r in priors), default=None)
    prior = (
        filing_order.first_listed([r for r in priors if r["end"] == prior_end]) if priors else None
    )
    if prior is None:
        near = _near_start_prior(durations, row, cfg.ytd_start_slack_days)
        if near is not None:
            return _Quarter(
                float(row["val"]) - float(near["val"]),
                near["end"],
                row["end"],
                YTD_DERIVED_ACROSS_FILINGS,
                concept,
                ytd_start=row["start"],
                prior_start=near["start"],
                prior_accn=near.get("accn") or "",
            )
        across = _across_tags_prior(facts, concept, row)
        if across is not None:
            return _Quarter(
                float(row["val"]) - float(across["val"]),
                across["end"],
                row["end"],
                YTD_DERIVED_ACROSS_TAGS,
                concept,
                ytd_start=row["start"],
                prior_start=across["start"],
                prior_accn=across.get("accn") or "",
                prior_concept=_OCF,
                prior_value=float(across["val"]),
            )
        return _Quarter(float(row["val"]), row["start"], row["end"], "ytd-raw", concept)
    return _Quarter(
        float(row["val"]) - float(prior["val"]),
        prior["end"],
        row["end"],
        "derived",
        concept,
        ytd_start=row["start"],
    )


def _start_gap(a: str, b: str) -> int:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def _near_start_prior(durations: list[dict], row: dict, slack: int) -> dict | None:
    """The latest-ending earlier year to date of ``row``'s tag whose start lies 1 to ``slack`` days
    from ``row``'s (on a tie: the nearest start, then the earliest filed), or None. Never a start
    further off: a mistagged start cannot be told from a real one.
    """
    near = [
        r
        for r in durations
        if row["start"] < r["end"] < row["end"]
        and 0 < _start_gap(r["start"], row["start"]) <= slack
    ]
    if not near:
        return None
    end = max(r["end"] for r in near)
    return min(
        (r for r in near if r["end"] == end),
        key=lambda r: (
            _start_gap(r["start"], row["start"]),
            r.get("filed", ""),
            r["start"],
            not filing_order.is_amendment(r.get("form")),
        ),
    )


def _across_tags_prior(facts: dict, concept: str, row: dict) -> dict | None:
    """The plain-total year to date to subtract from ``row``, a continuing-operations year to date
    with no same-tag prior, or None. It requires: no discontinued-operations or disposal-group
    concept within the lookback, the two tags agreeing on every period they share (and sharing one),
    and one plain value starting on ``row``'s start and ending inside it.
    """
    if concept != _OCF_CONTINUING:
        return None
    floor = (
        date.fromisoformat(row["start"]) - timedelta(days=_ACROSS_TAGS_LOOKBACK_DAYS)
    ).isoformat()
    for tax, node in facts.items():
        if not isinstance(node, dict):
            continue  # quiet: not a taxonomy's facts
        for name, body in node.items():
            low = name.lower()
            if ("discontinuedoperations" in low or "disposalgroup" in low) and any(
                r["end"] >= floor for rows in body.get("units", {}).values() for r in rows
            ):
                return None
    plain = [r for r in _rows(facts, "us-gaap", _OCF, "USD") if r.get("start")]
    cont = [r for r in _rows(facts, "us-gaap", _OCF_CONTINUING, "USD") if r.get("start")]

    def by_period(rows: list[dict]) -> dict[tuple[str, str], set[float]]:
        out: dict[tuple[str, str], set[float]] = {}
        for r in rows:
            if r["end"] >= floor:
                out.setdefault((r["start"], r["end"]), set()).add(float(r["val"]))
        return out

    p, c = by_period(plain), by_period(cont)
    shared = p.keys() & c.keys()
    if not shared or any(p[k] != c[k] for k in shared):
        return None
    prior = [
        r for r in plain if r["start"] == row["start"] and row["start"] < r["end"] < row["end"]
    ]
    if not prior:
        return None
    end = max(r["end"] for r in prior)
    # one value only: a restated prior (two filings, two values) is not a single figure to subtract
    at_end = [r for r in prior if r["end"] == end]
    if len({float(r["val"]) for r in at_end}) != 1:
        return None
    return min(at_end, key=lambda r: r.get("filed", ""))


def _across_tags_sentence(q: _Quarter) -> str:
    """The note's sentence for a quarter derived across the two operating-cash tags."""
    accn = f" ({q.prior_accn})" if q.prior_accn else ""
    return (
        f"the quarter is this year to date {q.ytd_start} → {q.end} ({q.concept}) minus the earlier year to date "
        f"{q.prior_start} → {q.start}{accn} under {q.prior_concept} ({_m(q.prior_value)}): same start, no discontinued "
        "concept in companyfacts and the two tags agree on every period they share; confirm the continuing-operations "
        "measure in the filing before approving"
    )


def _across_sentence(q: _Quarter) -> str:
    """The note's sentence for a quarter derived across filings."""
    accn = f" ({q.prior_accn})" if q.prior_accn else ""
    return (
        f"no earlier year to date starts on {q.ytd_start}: the quarter is this year to date {q.ytd_start} → {q.end} "
        f"minus the previous filing's{accn} {q.prior_start} → {q.start} (same tag), starts "
        f"{_start_gap(q.ytd_start, q.prior_start)} days apart, so it is off by those days' cash flow"
    )


def _ytd_pace(facts: dict, q: _Quarter, cfg: ExtractorConfig) -> YtdPace | None:
    """The year to date behind a quarter's burn, for the pace check: the longest row of the
    quarter's tag ending on its end, longer than a quarter and at most ``pace_ytd_max_days``. None
    unless the burn passed the quarter window. The earliest filed row is read (no lookahead: a later
    restatement was not public then)."""
    if q.basis == "ytd-raw" or not (
        cfg.quarterly_span_min_days <= q.days <= cfg.quarterly_span_max_days
    ):
        return None
    rows = [
        r
        for r in _rows(facts, "us-gaap", q.concept, "USD")
        if r.get("start")
        and r["end"] == q.end
        and cfg.quarterly_span_max_days < _days(r) <= cfg.pace_ytd_max_days
    ]
    if not rows:
        return None
    longest = max(_days(r) for r in rows)
    first = filing_order.earliest([r for r in rows if _days(r) == longest])
    return YtdPace(burn_usd=-float(first["val"]), start=first["start"], end=first["end"])


# Naming what tripped ``possible-one-time``: a bare figure with no line name is easy to misread.
# Lines named at most (the note counts the rest); how far back a printed line's words are read; the
# scale word a sentence prints after its figure.
_ONE_TIME_NAMED = 3
_LINE_SPAN = 120
_LINE_WORDS_RE = re.compile(r"[A-Za-z][^\d]*$")  # the words after the last figure before this one
_SCALE_WORD_RE = re.compile(r"\s*(million|billion|thousand)\b", re.IGNORECASE)
# zero-width characters some filers print between cells; how far back a parenthetical's opening is looked for
_INVISIBLE_RE = re.compile("[\u200b-\u200d\u2060\ufeff]")
_PAREN_SPAN = 400


@dataclass(frozen=True)
class _OneTime:
    """What tripped ``possible-one-time``: a passage on each named line as printed, and the note's sentence."""

    passages: list[LocatedPassage]
    stated: str


def _detect_one_time(
    facts: dict,
    text: str,
    ref: str,
    start: str,
    end: str,
    op_cash_use: float,
    cfg: ExtractorConfig,
    raw: str | None = None,
    ytd_start: str | None = None,
) -> _OneTime | None:
    """The ``possible-one-time`` finding, or None: non-routine operating lines at least
    ``one_time_line_fraction`` of |op-cash-use|, the largest named in the note with a passage on
    each printed line (the tagged figure given ``raw``). With ``ytd_start``, each line's quarter is
    derived like a derived quarter's. A person decides whether to back a line out.
    """
    threshold = cfg.one_time_line_fraction * abs(op_cash_use)
    lines: list[tuple[str, float]] = []
    for concept in facts.get("us-gaap", {}):
        if not _is_one_time_candidate(concept, cfg):
            continue  # quiet: a routine line, never a one-time one
        v = (
            _value_for_period(facts, concept, start, end)
            if ytd_start is None
            else _derived_line(facts, concept, ytd_start, start, end)
        )
        if v is not None and abs(v) >= threshold:
            lines.append((concept, v))
    if not lines:
        return None
    lines.sort(key=lambda cv: (-abs(cv[1]), cv[0]))
    named = lines[:_ONE_TIME_NAMED]
    contexts = inline_xbrl.read_contexts(raw) if raw else None
    passages: list[LocatedPassage] = []
    for concept, v in named:
        at_v, at_start = (
            (v, start)
            if ytd_start is None
            else (_ytd_line(facts, concept, ytd_start, end), ytd_start)
        )
        hit = (
            _tagged_figure(raw, contexts, text, concept, at_v, at_start, end)
            if raw and contexts and at_v is not None
            else None
        ) or (_printed_figure(text, at_v) if at_v is not None else None)
        if hit is not None and all(p.offset != hit[0] for p in passages):
            passages.append(_line_passage(text, ref, *hit))
    if not passages:
        passages.append(
            _locate(text, ref, "cash-flow", list(cfg.one_time_keywords))
            or LocatedPassage(
                kind="cash-flow",
                source_ref=ref,
                anchor="operating cash flow",
                excerpt="… a single non-routine operating line dominates operating cash use — review the "
                "cash-flow statement for a one-time item …",
            )
        )
    more = len(lines) - len(named)
    listed = ", ".join(f"{c} {_m(abs(v))}" for c, v in named) + (
        f" and {more} more" if more else ""
    )
    each = "each " if len(lines) > 1 else ""
    return _OneTime(
        passages,
        f"possible-one-time: {listed}, {each}at least {cfg.one_time_line_fraction:g} of the operating cash flow's "
        f"{_m(abs(op_cash_use))}",
    )


def _cash_positive_quarter(
    text: str, ref: str, raw: str | None, concept: str, burn: float, ytd: YtdPace
) -> _OneTime:
    """The ``possible-one-time`` finding for a quarter that generated cash while its year to date
    burned: an inflow booked in net income moves no reconciliation line, so ``_detect_one_time``
    cannot see it. The passage sits on the year to date's printed operating-cash-flow line when
    found.
    """
    ocf = -ytd.burn_usd  # the year to date's operating cash flow as tagged (negative when burning)
    contexts = inline_xbrl.read_contexts(raw) if raw else None
    hit = (
        _tagged_figure(raw, contexts, text, concept, ocf, ytd.start, ytd.end)
        if raw and contexts
        else None
    ) or _printed_figure(text, ocf)
    passage = (
        _line_passage(text, ref, *hit)
        if hit is not None
        else _locate(text, ref, "cash-flow", ["operating activities", "cash flows"])
        or LocatedPassage(
            kind="cash-flow",
            source_ref=ref,
            anchor="operating cash flow",
            excerpt="… the quarter generated cash while the year to date burned — review the income statement for "
            "a one-time inflow …",
        )
    )
    return _OneTime(
        [passage],
        f"possible-one-time: the quarter generated {money(burn)} while the year to date burned "
        f"{money(ytd.quarterly_burn_usd)} a quarter; an inflow booked in net income (a milestone, a grant, a tax "
        "credit, a sale) moves no reconciliation line — check the income statement",
    )


def _ytd_line(facts: dict, concept: str, ytd_start: str, end: str) -> float | None:
    return _value_for_period(facts, concept, ytd_start, end)


def _derived_line(facts: dict, concept: str, ytd_start: str, start: str, end: str) -> float | None:
    """A reconciliation line's derived quarter: its year to date to ``end`` minus its year to date to ``start`` (same
    start); a side not tagged counts 0; None when neither is."""
    ytd, prior = _ytd_line(facts, concept, ytd_start, end), _ytd_line(
        facts, concept, ytd_start, start
    )
    if ytd is None and prior is None:
        return None
    return (ytd or 0.0) - (prior or 0.0)


def _lines_tagged(facts: dict, start: str, end: str) -> bool:
    """Whether any reconciliation line (``IncreaseDecreaseIn*``) is tagged for ``start`` → ``end``."""
    return any(
        r.get("start") == start and r["end"] == end
        for concept, node in facts.get("us-gaap", {}).items()
        if concept.startswith(_LINE_PREFIX)
        for r in node.get("units", {}).get("USD", [])
    )


def _one_time_runs(facts: dict, q: _Quarter) -> bool:
    """Whether the one-time check has lines to read for the offered quarter: a native quarter's own
    lines; a derived quarter's on both years to date it is derived from. Never on any other basis
    (they are FLAGs already).
    """
    if q.basis == "quarter":
        return _lines_tagged(facts, q.start, q.end)
    if q.basis == "derived":
        return _lines_tagged(facts, q.ytd_start, q.end) and _lines_tagged(
            facts, q.ytd_start, q.start
        )
    return False


def _tagged_figure(
    raw: str,
    contexts: dict[str, inline_xbrl.Context],
    text: str,
    concept: str,
    v: float,
    start: str,
    end: str,
) -> tuple[int, str] | None:
    """Where the filing prints the line's own tagged fact (undimensioned, of the burn's period, the same value) in the
    cleaned text ``clean_filing_text(raw)``, and its printed figure; None when it is not found there.
    """
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    for f in inline_xbrl.read_facts(raw, frozenset({concept}), contexts):
        if not (_own(f) and f.context.start == s and f.context.end == e and f.value is not None):
            continue  # quiet: another period, or a segment's figure
        if abs(abs(f.value) - abs(v)) >= 0.5:
            continue  # quiet: another value than the one to locate
        at = len(clean_filing_text(raw[: f.offset]))
        m = _shown_re(f.shown).search(text, max(0, at - 2))
        if m and m.start() <= at + 2:
            return m.start(), f.shown
    return None


def _printed_figure(text: str, v: float) -> tuple[int, str] | None:
    """The line's figure as first printed whole in the text: full dollars, thousands, or millions to one decimal
    (with or without a thousands comma; never inside a longer number: "4,102" is not the end of "14,102").
    """
    n = abs(int(v))
    printed = (f"{n:,}", f"{n // 1000:,}", f"{n / 1e6:.1f}", f"{n / 1e6:,.1f}")
    for shown in dict.fromkeys(printed):
        if shown in ("0", "0.0"):
            continue  # quiet: rounds to zero at this scale
        m = _shown_re(shown).search(text)
        if m:
            return m.start(), shown
    return None


def _line_passage(text: str, ref: str, at: int, shown: str) -> LocatedPassage:
    excerpt = re.sub(r"\s+", " ", text[max(0, at - 110) : at + 110]).strip()
    return LocatedPassage(
        kind="cash-flow",
        source_ref=ref,
        anchor=_printed_line(text, at, shown),
        excerpt=f"… {excerpt} …",
        offset=at,
    )


def _printed_line(text: str, at: int, shown: str) -> str:
    """The figure printed at ``at`` with its line's words (those since the previous figure) and its
    parentheses, "$" and scale word as printed: "we recognized $4.0 million". A parenthetical that
    prints figures of its own is shortened to "(…)" ("Accrued liabilities (…) 445,557"). The figure
    alone when no words precede it."""
    lo = max(0, at - _LINE_SPAN)
    m = _LINE_WORDS_RE.search(text, lo, at)
    start = at if m is None else m.start()
    if m is not None and start == lo and lo > 0:
        start = text.find(" ", start, at) + 1 or at  # the window cut a word in two: drop it
    words = text[start:at]
    close = _unbalanced_close(words)
    opened = None if close is None else _opening_paren(text, start + close)
    if close is not None and opened is not None:
        before = _LINE_WORDS_RE.search(text, max(0, opened - _LINE_SPAN), opened)
        if before is not None:
            words = text[before.start() : opened].rstrip() + " (…)" + words[close + 1 :]
    words = re.sub(r"\s+", " ", _INVISIBLE_RE.sub("", words))
    lead = re.search(r"[\s$(]*$", words).group(0)  # type: ignore[union-attr]
    label = words[: len(words) - len(lead)].strip()
    after = text[at + len(shown) : at + len(shown) + 20]
    figure = f"({shown})" if "(" in lead and after.lstrip().startswith(")") else shown
    figure = ("$" if "$" in lead else "") + figure
    scale = _SCALE_WORD_RE.match(after)
    if scale:
        figure += f" {scale.group(1)}"
    return f"{label} {figure}".strip()


def _unbalanced_close(words: str) -> int | None:
    """The index of the first ")" in ``words`` with no "(" before it in ``words``, or None."""
    depth = 0
    for i, ch in enumerate(words):
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                return i
            depth -= 1
    return None


def _opening_paren(text: str, close: int) -> int | None:
    """The "(" that the ")" at ``close`` closes, at most ``_PAREN_SPAN`` characters back, or None."""
    depth = 0
    for i in range(close - 1, max(-1, close - _PAREN_SPAN), -1):
        if text[i] == ")":
            depth += 1
        elif text[i] == "(":
            if depth == 0:
                return i
            depth -= 1
    return None


def _at(facts: dict, concept: str, end: str) -> float | None:
    """A us-gaap USD balance (instant) dated exactly ``end``: the latest-filed row, else None (never 0)."""
    at = [
        r for r in _rows(facts, "us-gaap", concept, "USD") if r["end"] == end and not r.get("start")
    ]
    return float(filing_order.latest(at)["val"]) if at else None


def _m(v: float) -> str:
    return f"${v / 1e6:.1f}M"


@dataclass(frozen=True)
class _Composition:
    """What the cash date's balance sheet says, every part named (the note is built from this)."""

    cash: float
    sti: list[tuple[str, float]]  # every short-term investment tag on the cash date, list order
    lt_marketable: list[tuple[str, float]]  # every long-term marketable tag on the cash date
    not_counted: list[tuple[str, float]]  # same-dated never-cash lines, named only
    older: list[
        tuple[str, str]
    ]  # (tag, its newest date) — an investment tag that stopped before the cash date
    newer: list[
        tuple[str, str]
    ]  # (tag, its newest date) — an investment tag only on a later balance sheet
    cash_tags: list[
        tuple[str, float]
    ]  # every balance-sheet cash tag on the cash date (for a disagreement)
    disagree: bool
    combined: float | None
    reconciled: bool  # cash + the current investments meet the combined line (or there is none)
    # every unsplit debt total on the cash date (``_DEBT_TOTALS``); counted only when nothing else is tagged
    # and the combined line confirms cash + it (``counted_unsplit``), else quoted (``quoted_unsplit``)
    totals: list[tuple[str, float]] = field(default_factory=list)
    # (total tag, total, its own current + noncurrent parts on the cash date, "reconciles" | "short" | "exceeds")
    total_checks: list[tuple[str, float, float, str]] = field(default_factory=list)
    # (tag, value, why, "sti" | "lt") of each investment tag on the cash date a guard left out (the note's sentence)
    excluded: list[tuple[str, float, str, str]] = field(default_factory=list)
    # the statement guard lowered the figure: a counted investment is tagged only in a deferred-tax table
    unconfirmed: bool = False

    @staticmethod
    def _largest(seen: list[tuple[str, float]]) -> tuple[str, float] | None:
        return max(seen, key=lambda x: x[1]) if seen else None  # a tie keeps the first listed

    @property
    def sti_value(self) -> float | None:
        best = self._largest(self.sti)
        return None if best is None else best[1]

    @property
    def lt_value(self) -> float | None:
        best = self._largest(self.lt_marketable)
        return None if best is None else best[1]

    @property
    def unsplit(self) -> list[tuple[str, float]]:
        """The unsplit debt totals standing ALONE: no current or noncurrent investment tag is on the cash date
        (beside one, a total may restate it — a check or a name, never an addend)."""
        return [] if self.sti or self.lt_marketable or self.excluded else self.totals

    @property
    def unsplit_value(self) -> float | None:
        best = self._largest(self.unsplit)
        return None if best is None else best[1]

    @property
    def counted_unsplit(self) -> list[tuple[str, float]]:
        """A lone total COUNTS only when the same-dated combined line confirms cash + it (established as the
        short-term investments, none of it inside cash)."""
        return self.unsplit if self.combined is not None and self.reconciled else []

    @property
    def quoted_unsplit(self) -> list[tuple[str, float]]:
        """A lone total nothing confirms: QUOTED in the note, never added (it may already be inside cash
        equivalents, or restricted); the steward adds the eligible part."""
        return [] if self.counted_unsplit else self.unsplit

    @property
    def uncounted_totals(self) -> list[tuple[str, float]]:
        """Totals beside other investment tags with no part of their own to check against: named, not counted."""
        checked = {t for t, _, _, _ in self.total_checks}
        return [(t, v) for t, v in self.totals if not self.unsplit and t not in checked]

    @property
    def established(self) -> bool:
        """False -> ``investments-unreconciled``: the combined line is missed, a total is smaller than its own
        parts, or a counted unsplit total is not confirmed by the combined line (it may hold cash equivalents).
        """
        if not self.reconciled or any(s == "short" for _, _, _, s in self.total_checks):
            return False
        return not self.unsplit or self.combined is not None

    @property
    def investments(self) -> float | None:
        if not self.sti and not self.lt_marketable and not self.counted_unsplit:
            return None  # nothing counted on the cash date — None, never a fake 0
        counted = self.unsplit_value if self.counted_unsplit else None
        return (self.sti_value or 0.0) + (self.lt_value or 0.0) + (counted or 0.0)


def _compose(
    facts: dict,
    cash: float,
    end: str,
    cfg: ExtractorConfig,
    outside: frozenset[str] = frozenset(),
) -> _Composition:
    """The cash composition on ONE balance-sheet date (``end``): investments read at that date (the
    largest per role, never a sum of overlapping tags), never-cash lines named, cash-tag nesting
    checked, the combined line only a reconciliation. The guards leave out an investment equal to a
    same-dated equity balance, or one in ``outside``; the latter sets ``unconfirmed`` when it lowers
    a figure."""

    def seen(lst: list[tuple[str, str]]) -> list[tuple[str, float]]:
        out = [(c, _at(facts, c, end)) for _, c in lst]
        return [(c, v) for c, v in out if v is not None]

    sti_tags, lt_tags = _counted(_STI, cfg), _counted(_LT_MARKETABLE, cfg)
    older: list[tuple[str, str]] = []
    newer: list[tuple[str, str]] = []
    for _, c in sti_tags + lt_tags:
        rows = _rows(facts, "us-gaap", c, "USD")
        if rows and _at(facts, c, end) is None:
            newest = max(r["end"] for r in rows)
            (newer if newest > end else older).append((c, newest))
    cash_tags = seen(_CASH)
    vals = dict(cash_tags)
    disagree = any(n in vals and w in vals and vals[n] > vals[w] for n, w in _CASH_NESTING)
    sti = seen(sti_tags)
    lt_marketable = seen(lt_tags)
    equity = (
        [(c, v) for c in _EQUITY_SECURITIES if (v := _at(facts, c, end))]
        if cfg.investments_equity_guard
        else []
    )
    excluded: list[tuple[str, float, str, str]] = []

    def guard(role: list[tuple[str, float]], name: str) -> tuple[list[tuple[str, float]], bool]:
        """The role's tags the guards keep, and whether the statement guard lowered its figure."""
        kept: list[tuple[str, float]] = []
        not_equity: list[tuple[str, float]] = []
        for t, v in role:
            eq = next((e for e, ev in equity if v and abs(v - ev) < 0.5), None)
            if eq is not None:
                why = f"equals the same-dated equity securities {eq} {_m(v)} (equity securities are never cash)"
                excluded.append((t, v, why, name))
                continue  # quiet: named in ``excluded``, which the note states
            not_equity.append((t, v))
            if v and t in outside:
                why = (
                    "is tagged in the filing only outside the statement tables that present its cash, in a"
                    " deferred-tax table (a tax-note line, not a balance), so it is quoted, not counted"
                )
                excluded.append((t, v, why, name))
                continue  # quiet: named in ``excluded`` with its reason, which the note states
            kept.append((t, v))
        before = _Composition._largest(not_equity)
        after = _Composition._largest(kept)
        return kept, (before[1] if before else 0.0) > (after[1] if after else 0.0)

    sti, sti_lowered = guard(sti, "sti")
    lt_marketable, lt_lowered = guard(lt_marketable, "lt")
    totals = seen([("us-gaap", t) for t in _DEBT_TOTALS])
    tol = cfg.investments_reconcile_tolerance

    def within(a: float, b: float) -> bool:
        return abs(a - b) <= tol * max(abs(a), abs(b))

    # a total beside its OWN current/noncurrent parts is a check: it holds them, so it can never be smaller
    # (``short``); a larger total holds something more (securities classed as cash equivalents, already in cash,
    # or an untagged part) that tags cannot place — the excess is named, never added (conservative).
    total_checks: list[tuple[str, float, float, str]] = []
    for t, v in totals:
        own = [x for x in (_at(facts, p, end) for p in _DEBT_TOTALS[t]) if x is not None]
        if own:
            parts_sum = sum(own)
            status = (
                "reconciles" if within(v, parts_sum) else ("short" if v < parts_sum else "exceeds")
            )
            total_checks.append((t, v, parts_sum, status))
    combined = _at(facts, _COMBINED, end)
    reconciled = True
    if combined is not None:
        if sti:
            current = max(v for _, v in sti)
        elif not lt_marketable and totals:
            current = max(
                v for _, v in totals
            )  # a counted unsplit total, confirmed only by this line
        else:
            current = 0.0
        reconciled = within(cash + current, combined)
    return _Composition(
        cash=cash,
        sti=sti,
        lt_marketable=lt_marketable,
        not_counted=seen(_NOT_CASH),
        older=older,
        newer=newer,
        cash_tags=cash_tags,
        disagree=disagree,
        combined=combined,
        reconciled=reconciled,
        totals=totals,
        total_checks=total_checks,
        excluded=excluded,
        unconfirmed=sti_lowered or lt_lowered,
    )


def _composition_note(c: _Composition, cash_label: str) -> str:
    """The note's cash part: every component with its amount, a missing one said missing (never a
    $0.0M), the never-cash lines named as not counted.
    """

    def tags(seen: list[tuple[str, float]]) -> str:
        best = _Composition._largest(seen)
        assert best is not None
        if len(seen) == 1:
            return best[0]
        listed = ", ".join(f"{t} {_m(v)}" for t, v in seen)
        return f"{best[0]}, the largest of {listed}; overlapping tags are never summed"

    total = c.cash + (c.investments or 0.0)
    parts = [f"{cash_label} {_m(c.cash)}"]
    missing: list[str] = []
    left_out = {role for _, _, _, role in c.excluded}
    if c.sti:
        parts.append(f"short-term investments {_m(c.sti_value or 0.0)} ({tags(c.sti)})")
    else:
        what = "counted" if "sti" in left_out else "tagged on the cash date"
        missing.append(f"no short-term investments {what}")
    if c.lt_marketable:
        parts.append(
            f"long-term marketable securities {_m(c.lt_value or 0.0)} ({tags(c.lt_marketable)})"
        )
    else:
        what = "counted" if "lt" in left_out else "tagged on the cash date"
        missing.append(f"no long-term marketable securities {what}")
    if c.counted_unsplit:
        # the only investment tag on the cash date is an unsplit debt total the combined line confirms: counted
        parts.append(
            f"debt securities {_m(c.unsplit_value or 0.0)} ({tags(c.unsplit)}), a total not split into"
            " current and noncurrent"
        )
    if c.unsplit:
        missing = []  # a total IS tagged: "no investments tagged" would be false
    out = f"cash_usd {_m(total)} = " + " + ".join(parts)
    if missing:
        out += "; " + "; ".join(missing)
    for t, v, why, _ in c.excluded:
        out += f"; not counted: {t} {_m(v)} {why}"
    if c.quoted_unsplit:
        confirm = (
            f"no same-dated {_COMBINED} line confirms it"
            if c.combined is None
            else f"the same-dated {_COMBINED} line does not confirm it"
        )
        out += (
            f"; not counted: a debt-securities total of {_m(c.unsplit_value or 0.0)}"
            f" ({tags(c.quoted_unsplit)}) was reported on the cash date, a total not split into current and"
            f" noncurrent; {confirm}, and tags cannot tell whether it is already inside cash equivalents or"
            " restricted; the steward should add the eligible part from the balance sheet"
        )
    for t, v, own, status in c.total_checks:
        if status == "reconciles":
            out += f"; {t} {_m(v)} reconciles to its current + noncurrent parts {_m(own)}"
        elif status == "short":
            out += (
                f"; {t} {_m(v)} ≠ its current + noncurrent parts {_m(own)} (a total smaller than its"
                " own parts: the composition is contradicted)"
            )
        else:
            out += (
                f"; {t} {_m(v)} exceeds its current + noncurrent parts {_m(own)}; the {_m(v - own)}"
                " more is not counted (it may be securities classed as cash equivalents, already inside"
                " cash)"
            )
    if c.uncounted_totals:
        out += (
            "; not counted: "
            + ", ".join(f"{t} {_m(v)}" for t, v in c.uncounted_totals)
            + " (an unsplit debt-securities total beside the investment tags read; it may restate them)"
        )
    if c.not_counted:
        out += (
            "; not counted as cash: "
            + ", ".join(f"{t} {_m(v)}" for t, v in c.not_counted)
            + " (a long-term investments line, often stakes in other companies, never cash)"
        )
    if c.combined is not None:
        what = "the debt-securities total" if c.unsplit else "short-term investments"
        parts_sum = c.cash + (c.sti_value or c.unsplit_value or 0.0)
        out += (
            f"; cash + {what} reconciles to {_COMBINED} {_m(c.combined)}"
            if c.reconciled
            else f"; {_COMBINED} {_m(c.combined)} ≠ cash + {what} {_m(parts_sum)}"
            " (investments may sit under a tag not read)"
        )
    if c.disagree:
        out += "; cash tags disagree on the cash date: " + ", ".join(
            f"{t} {_m(v)}" for t, v in c.cash_tags
        )
    return out


def _cash_burn(
    facts: dict,
    tenq_text: str,
    ref: str,
    period_end: date,
    cfg: ExtractorConfig,
    source: str = "10-q",
    *,
    behind: str | None = None,
    raw: str | None = None,
) -> ExtractedFact:
    """The cash and quarterly-burn candidate, AUTO only when no flag stands (a burn of about a
    quarter ending on the cited period, cash of that date, an established composition, no one-time
    line). A missing input is its own flag with a None value, never a fake $0. ``behind``: the
    note's sentence when ``facts`` carries the cited filing's own rows.
    """
    cash_pick = _pick_instant(facts, _CASH)
    cash_at = None if cash_pick is None else (cash_pick[0], cash_pick[1])
    restricted = cash_pick is not None and cash_pick[2] == _RESTRICTED
    q = _quarter(facts, cfg)

    # nothing observed anywhere -> a located-only FLAG (the shares no-companyfacts treatment), never
    # a confirmable fake zero.
    if cash_at is None and q is None:
        locs = [
            _locate(
                tenq_text,
                ref,
                "balance-sheet",
                ["cash and cash equivalents", "total current assets"],
            ),
            _locate(tenq_text, ref, "cash-flow", ["operating activities", "cash flows"]),
        ]
        return ExtractedFact(
            fact_type="cash_burn",
            tier=Tier.FLAG,
            cash_usd=None,
            quarterly_burn_usd=None,
            source=source,
            source_ref=ref,
            event_date=period_end,
            flags=["no-companyfacts"],
            located_passages=[p for p in locs if p],
            note="companyfacts has neither a cash instant nor an operating-cash-flow column for this "
            "filer — author cash + quarterly burn from the located statements.",
        )

    flags: list[str] = []
    passages: list[LocatedPassage] = []
    # A balance sheet is ONE date: investments join the sum ONLY when tagged on the SAME date as
    # cash. An off-date instant is not "stale, confirm it" — it's a DIFFERENT balance sheet (usually
    # a discontinued tag). An OLDER one is excluded + named, never summed (conservative: runway
    # reads shorter); one only on a NEWER balance sheet means the composition at one date is not
    # established — ``investments-off-date``.
    outside = (
        _outside_statements(raw, cash_at[1], cash_pick[2], cfg)
        if raw is not None and cash_pick is not None and cash_at and cfg.investments_statement_guard
        else frozenset()
    )
    comp = _compose(facts, cash_at[0], cash_at[1], cfg, outside) if cash_at else None
    investments = comp.investments if comp else None
    cash_usd = (cash_at[0] + (investments or 0.0)) if cash_at else None
    asofs: list[str] = []
    if cash_pick is not None:
        # the label is named whenever it is not the plain balance-sheet cash line (show the work: which tag
        # the number came from, since the reader follows a filer that switched labels)
        tag = "" if cash_pick[2] == _CASH[0][1] else f" (tagged {cash_pick[2]})"
        asofs.append(f"cash as of {cash_pick[1]}{tag}")
    if cash_at and investments is not None:
        asofs.append(f"investments as of {cash_at[1]}")
    if comp and comp.older:
        asofs.append(
            "investment tags not on the cash date — EXCLUDED from the sum (likely discontinued tags): "
            + ", ".join(f"{t} ({d})" for t, d in comp.older)
        )
    if comp and comp.newer:
        asofs.append(
            "investment tags dated AFTER the cash date and not on it: "
            + ", ".join(f"{t} ({d})" for t, d in comp.newer)
        )

    burn: float | None = None
    ytd: YtdPace | None = (
        None  # the year-to-date pace behind the burn; None = no separate year to date
    )
    caveat: str | None = None  # the pace caveat, only when the quarter is far off that pace
    checks: list[str] = []  # each period/citation flag's own sentence, stated in the note
    basis_suffix = (
        ""  # the derivation basis, stated in the note (composition = provenance, not a flag)
    )
    if q is None:
        # cash present but NO operating-cash-flow column: a burn of 0 would ratify into a fake
        # "cash-generative" on zero evidence — burn stays None, its own flag.
        flags.append("no-cashflow-column")
        cf = _locate(tenq_text, ref, "cash-flow", ["operating activities", "cash flows"])
        if cf:
            passages.append(cf)
    else:
        qval, start, end, basis = q.value, q.start, q.end, q.basis
        burn = -qval  # quarterly_burn_usd is POSITIVE when burning (op-cash-use is negative)
        # the burn's period, its length and its tag, always (show the work: which column, over which days)
        asofs.append(f"burn over {start} → {end} ({q.days} days, tagged {q.concept})")
        if basis == "derived":
            # a clean derivation (both YTD columns on file, quarter = YTD − prior YTD) is
            # reproducible arithmetic, not a judgment fork — stated, never alarmed (GAAP 10-Qs
            # report cash flow YTD, so a flag here would mark the rule instead of the exception).
            basis_suffix = ", derived (YTD − prior YTD)"
        elif basis == YTD_DERIVED_ACROSS_FILINGS:
            # FLAG-only: the quarter subtracts a year to date read from a start days apart; offered,
            # flagged
            flags.append(YTD_DERIVED_ACROSS_FILINGS)
            basis_suffix = (
                ", derived across filings (YTD − the previous filing's YTD, see the flag)"
            )
            checks.append(_across_sentence(q))
        elif basis == YTD_DERIVED_ACROSS_TAGS:
            # FLAG-only: same start, the two tags proven to measure the same thing; never AUTO
            flags.append(YTD_DERIVED_ACROSS_TAGS)
            basis_suffix = ", derived across tags (YTD − the plain-total YTD, see the flag)"
            checks.append(_across_tags_sentence(q))
        elif basis == "ytd-raw":
            flags.append("ytd-raw")
            basis_suffix = " — the RAW year-to-date, NOT a quarter (see the flag)"
            passages.append(
                LocatedPassage(
                    kind="cash-flow",
                    source_ref=ref,
                    anchor="year-to-date",
                    excerpt="… companyfacts carries ONLY a year-to-date cash-flow column and no prior "
                    "period to subtract — this value IS the year-to-date operating cash use, NOT a "
                    "quarter. Derive the quarter manually (or enter the YTD basis deliberately) …",
                )
            )
        # THE PERIOD RULE: AUTO only when the burn covers about one quarter
        # (``quarterly_span_min_days``-``quarterly_span_max_days``, native or derived) AND ends on
        # the cited filing's period of report. The value is still offered, as found, with the flag
        # and its span. A raw year to date already says it is not a quarter (``ytd-raw``): one
        # condition, one label.
        if basis != "ytd-raw" and not (
            cfg.quarterly_span_min_days <= q.days <= cfg.quarterly_span_max_days
        ):
            flags.append("burn-span")
            checks.append(
                f"the burn spans {q.days} days, outside the {cfg.quarterly_span_min_days}-"
                f"{cfg.quarterly_span_max_days}-day quarter window, so it is not established as one quarter"
            )
        if end != period_end.isoformat():
            flags.append("burn-off-period")
            checks.append(
                f"the burn ends {end}, not on the cited filing's period of report {period_end.isoformat()}"
            )
        # a derived quarter read beside a lagging companyfacts checks its own lines, derived like
        # the quarter
        derive = behind is not None and cfg.cash_auto_companyfacts_behind and basis == "derived"
        ot = _detect_one_time(
            facts, tenq_text, ref, start, end, qval, cfg, raw, q.ytd_start if derive else None
        )
        if ot:
            flags.append("possible-one-time")
            passages.extend(ot.passages)
            checks.append(ot.stated)
        # THE PACE CHECK: the year-to-date quarterly pace
        # rides the fact and the note, and a quarter far off it carries a CAVEAT. Never a flag, never the tier.
        ytd = _ytd_pace(facts, q, cfg)
        if ytd is not None:
            asofs.append(pace_segment(ytd))
            caveat = pace_caveat(cash_usd, burn, ytd.quarterly_burn_usd, cfg)
            # a quarter that generated cash against a burning year to date is possible-one-time too,
            # ahead of the companyfacts-behind check below (which reads ``flags``); the caveat above
            # is the same either way.
            if cfg.one_time_cash_positive_quarter and burn <= 0 < ytd.quarterly_burn_usd:
                cp = _cash_positive_quarter(tenq_text, ref, raw, q.concept, burn, ytd)
                if "possible-one-time" not in flags:
                    flags.append("possible-one-time")
                passages.extend(
                    p
                    for p in cp.passages
                    if p.offset is None or all(o.offset != p.offset for o in passages)
                )
                checks.append(cp.stated)
    if cash_at is None:
        # a burn column but NO cash instant — runway can't compute; offer the burn, name the miss
        flags.append("no-cash-instant")
        bs = _locate(tenq_text, ref, "balance-sheet", ["cash and cash equivalents"])
        if bs:
            passages.append(bs)
    # a lagging companyfacts: the cash balance sheet predates the filing's period end (stale-cover, for
    # cash — included marketable share cash's date by construction)
    if cash_at and date.fromisoformat(cash_at[1]) < period_end:
        flags.append("stale-cash")
    # ... and the other direction: cash dated AFTER the cited filing's period
    # is a later balance sheet than the filing cited.
    if cash_at and date.fromisoformat(cash_at[1]) > period_end:
        flags.append("cash-after-period")
        checks.append(
            f"cash is dated {cash_at[1]}, after the cited filing's period of report "
            f"{period_end.isoformat()}"
        )
    # NO flag for the ordinary composition: same-dated inclusion is the textbook liquidity
    # composition and an older off-date exclusion errs conservative (cash understated -> runway reads SHORTER)
    # — both are stated in the note. A composition the extractor CANNOT establish is a flag, never a silent
    # AUTO: cash tags of one date that contradict each other, cash + short-term investments that miss the
    # same-dated combined line, investments only on a later balance sheet.
    if comp is not None:
        if comp.disagree:
            flags.append("cash-tags-disagree")
        if not comp.established:
            flags.append("investments-unreconciled")
        if comp.newer:
            flags.append("investments-off-date")
        if comp.unconfirmed:
            flags.append(_UNCONFIRMED)
    if behind is not None:
        # with the dial on, AUTO when no other flag stands and the one-time check had lines to read
        # for the offered quarter; else ``companyfacts-behind``
        auto = (
            cfg.cash_auto_companyfacts_behind
            and not flags
            and q is not None
            and _one_time_runs(facts, q)
        )
        if not auto:
            flags.append(COMPANYFACTS_BEHIND)
        checks.append(behind)
        if auto:
            checks.append(
                "applied: the period, span, composition and one-time checks pass on the filing's own figures"
            )
        elif cfg.cash_auto_companyfacts_behind and flags == [COMPANYFACTS_BEHIND]:
            checks.append(
                "the one-time check cannot run: no reconciliation line is tagged for the offered quarter's own "
                "period(s), so the value is not applied"
            )

    # a period or citation flag points at the statement it concerns (located, never interpreted)
    for kind, keys, raised in (
        (
            "cash-flow",
            ["operating activities", "cash flows"],
            {
                "burn-span",
                "burn-off-period",
                COMPANYFACTS_BEHIND,
                YTD_DERIVED_ACROSS_FILINGS,
                YTD_DERIVED_ACROSS_TAGS,
            }
            & set(flags),
        ),
        (
            "balance-sheet",
            ["cash and cash equivalents"],
            {"cash-after-period", COMPANYFACTS_BEHIND, _UNCONFIRMED} & set(flags),
        ),
    ):
        if raised and not any(p.kind == kind for p in passages):
            p = _locate(tenq_text, ref, kind, keys)
            if p:
                passages.append(p)

    if not flags:
        # show-the-work on AUTO: attach the same deterministic locates the FLAG paths carry, so the
        # pre-filled clean quarter still shows its statements (the UI keeps them collapsed for AUTO —
        # the source is on demand, never demanded, and never a black box).
        for kind, keys in (
            ("balance-sheet", ["cash and cash equivalents", "total current assets"]),
            ("cash-flow", ["operating activities", "cash flows"]),
        ):
            p = _locate(tenq_text, ref, kind, keys)
            if p:
                passages.append(p)

    tier = Tier.FLAG if flags else Tier.AUTO
    cash_label = "cash+equivalents (includes restricted cash)" if restricted else "cash+equivalents"
    cash_part = (
        _composition_note(comp, cash_label)
        if comp
        else "cash: NOT FOUND in companyfacts (author it from the located balance sheet)"
    )
    burn_part = (
        f"quarterly burn = operating cash use{basis_suffix}"
        if burn is not None
        else "burn: NOT FOUND (no operating-cash-flow column)"
    )
    # the filing the value is cited to, then each period/citation flag's sentence
    cited = (
        f"cited filing: the {source.upper()} for the period ending {period_end.isoformat()} ({ref})"
    )
    stated = [*asofs, cited, *checks, *([f"pace caveat: {caveat}"] if caveat else [])]
    note = (
        f"{cash_part}; {burn_part}"
        + f" [{'; '.join(stated)}]"
        + ". "
        + (
            "FLAGS: " + ", ".join(flags) + " — confirm against the filing."
            if flags
            else "No attention flags."
        )
    )
    # the value's OWN as-of: the burn period end, else the cash instant's end
    evt = (
        date.fromisoformat(q.end)
        if q is not None
        else (date.fromisoformat(cash_at[1]) if cash_at else period_end)
    )
    return ExtractedFact(
        fact_type="cash_burn",
        tier=tier,
        cash_usd=cash_usd,
        quarterly_burn_usd=burn,
        # every figure on this value was read from companyfacts' USD unit (``_pick_instant``, ``_compose``,
        # ``_quarter`` and ``_ytd_pace`` read no other unit; ``_filing_cash`` adds only the filing's USD facts), so
        # the value says so explicitly; the nothing-read return above claims no currency
        statement_currency="USD",
        investments_usd=investments,
        ytd_quarterly_burn_usd=None if ytd is None else round(ytd.quarterly_burn_usd),
        ytd_burn_days=None if ytd is None else ytd.days,
        pace_caveat=caveat,
        source=source,
        source_ref=ref,
        event_date=evt,
        flags=flags,
        located_passages=passages,
        note=note,
    )


# THE FILING'S OWN CASH (docs/EXTRACTOR.md "The burn"). companyfacts can lag combined
# multi-registrant filings, while the cited document tags its own statements. What is read from it:
# the concepts the reader reads from companyfacts, the registrant's own facts only (undimensioned,
# in USD), at the period end. Never another registrant of a combined filing
# (``dei:LegalEntityAxis``), never a subsidiary's.
def _filing_instants(cfg: ExtractorConfig) -> frozenset[str]:
    return frozenset(
        [c for _, c in _CASH + _counted(_STI, cfg) + _counted(_LT_MARKETABLE, cfg) + _NOT_CASH]
        + [*_DEBT_TOTALS, _COMBINED]
        + list(_EQUITY_SECURITIES if cfg.investments_equity_guard else ())
    )


_FILING_DURATIONS = frozenset(c for _, c in _OCF_TAGS)
# The reconciliation lines a document tags (the registrant's own are read beside its cash, for the
# one-time check).
_LINE_TAG_RE = re.compile(r"name=\"us-gaap:(IncreaseDecreaseIn\w+)\"")
# Debt securities under tags the composition does not count while ``debt_securities_counted`` is
# off: a FLAG's note names them, never adds them.
_DEBT_UNCOUNTED = _DEBT_SECURITIES
# A quoted lone debt total EQUAL to the same-dated cash-equivalents fair value sits inside cash
# already: note evidence only. Only equality: a larger disclosure is no evidence.
_CE_FAIR_VALUE = "CashAndCashEquivalentsFairValueDisclosure"
_USD = "iso4217:usd"


def _usd_facts(
    raw: str, contexts: dict[str, inline_xbrl.Context], concepts: frozenset[str]
) -> list[inline_xbrl.InlineFact]:
    """The document's numeric facts of ``concepts`` in USD (any context; the caller screens the dimensions)."""
    units = {k: v.lower() for k, v in inline_xbrl.read_units(raw).items()}
    return [
        f
        for f in inline_xbrl.read_facts(raw, concepts, contexts)
        if f.value is not None and units.get(f.unit) == _USD
    ]


def _own(f: inline_xbrl.InlineFact) -> bool:
    """The registrant's own fact: no dimension at all."""
    return not f.context.members and not f.context.other_axis


def _outside_statements(
    raw: str, end: str, cash_concept: str, cfg: ExtractorConfig
) -> frozenset[str]:
    """The counted investment tags the raw document tags on the cash date (``end``) only in
    deferred-tax tables, never in a statement table (one holding the registrant's own
    ``cash_concept`` or a ``_STATEMENT_TOTALS`` fact on that date). Empty when no table holds the
    cash fact or no deferred-tax table exists."""
    on = date.fromisoformat(end)
    tags = {c for _, c in _counted(_STI, cfg) + _counted(_LT_MARKETABLE, cfg)}
    spans = inline_xbrl.table_spans(raw)
    contexts = inline_xbrl.read_contexts(raw)
    tax = {
        inline_xbrl.table_of(spans, f.offset)
        for f in inline_xbrl.read_facts(raw, None, contexts)
        if f.concept.startswith(_DEFERRED_TAX)
    } - {None}
    read = frozenset({*tags, cash_concept, *_STATEMENT_TOTALS})
    at = [
        (f.concept, inline_xbrl.table_of(spans, f.offset))
        for f in _usd_facts(raw, contexts, read)
        if _own(f) and f.context.instant == on
    ]
    cash_tables = {t for c, t in at if c == cash_concept and t is not None}
    if not cash_tables or not tax:
        return frozenset()
    statements = cash_tables | {t for c, t in at if c in _STATEMENT_TOTALS and t is not None}
    where: dict[str, set[int | None]] = {}
    for c, t in at:
        if c in tags:
            where.setdefault(c, set()).add(t)
    return frozenset(c for c, ts in where.items() if not ts & statements and ts <= tax)


def _companyfacts_late(facts: dict, period_end: date, cfg: ExtractorConfig) -> list[str]:
    """What companyfacts is behind on: its newest cash instant, its newest operating-cash-flow column, each named
    when it ends before the cited period (empty: not behind)."""
    pe = period_end.isoformat()
    cash, q = _pick_instant(facts, _CASH), _quarter(facts, cfg)
    late = [f"its newest cash is as of {cash[1]}"] if cash is not None and cash[1] < pe else []
    if q is not None and q.end < pe:
        late.append(f"its newest operating cash flow ends {q.end}")
    return late


@dataclass(frozen=True)
class _FilingCash:
    """companyfacts' facts with the cited filing's own rows at the period end beside them, and the sentence the
    note states."""

    facts: dict
    stated: str


@dataclass(frozen=True)
class PriorFiling:
    """The previous 10-Q of a values filing whose companyfacts is two quarters behind: its document
    URL, raw document and period of report. ``extract_for_security`` reads it only when the quarter
    needs it.
    """

    ref: str
    raw: str
    period_end: date


def _filing_cash(
    facts: dict,
    raw: str,
    contexts: dict[str, inline_xbrl.Context],
    period_end: date,
    filed: date | None,
    late: list[str],
    cfg: ExtractorConfig,
    prior: PriorFiling | None = None,
    dropped: list[str] | None = None,
) -> _FilingCash | None:
    """companyfacts' facts with the cited document's own cash, investment and operating-cash-flow
    rows at the period end added beside them (``_add_rows``), for a companyfacts ``late`` on the
    cited period. None when the document tags neither cash nor operating cash flow there. With
    ``cash_auto_companyfacts_behind``, also the reconciliation lines and the ``prior`` 10-Q's
    same-start year to date. ``dropped``: ``_add_rows``'s.
    """
    pe = period_end.isoformat()
    a2 = cfg.cash_auto_companyfacts_behind
    durations = _FILING_DURATIONS | (frozenset(_LINE_TAG_RE.findall(raw)) if a2 else frozenset())
    found: dict[tuple[str, str | None], set[float]] = {}
    for f in _usd_facts(raw, contexts, _filing_instants(cfg) | durations):
        c = f.context
        if not _own(f):
            continue  # quiet: another registrant's or a segment's figure
        if f.concept in durations:
            if c.end != period_end or c.start is None:
                continue  # quiet: a span that does not end on the period's last day
            k: tuple[str, str | None] = (f.concept, c.start.isoformat())
        elif c.instant == period_end:
            k = (f.concept, None)
        else:
            continue  # quiet: another date's balance
        found.setdefault(k, set()).add(f.value)  # type: ignore[arg-type]
    us = dict(facts.get("us-gaap", {}))
    added = _add_rows(facts, us, found, pe, filed.isoformat() if filed else "", dropped)
    if not any(c in _FILING_DURATIONS or c in {x for _, x in _CASH} for c, _, _ in added):
        return None
    from_prior: list[tuple[str, str | None, float]] = []
    if a2 and prior is not None:
        starts = {s for c, s, _ in added if c in _FILING_DURATIONS and s}
        from_prior = _add_rows(
            facts, us, _prior_durations(prior, starts), prior.period_end.isoformat(), "", dropped
        )
    merged = {**facts, "us-gaap": us}
    # an equity balance is read only for the composition's guard, which names it when it applies
    shown = [
        x for x in added if not x[0].startswith(_LINE_PREFIX) and x[0] not in _EQUITY_SECURITIES
    ]
    read = "; ".join(
        f"{c} {start} → {pe} {_m(v)}" if start else f"{c} {_m(v)}" for c, start, v in shown
    )
    n_lines = sum(1 for x in added if x[0].startswith(_LINE_PREFIX))
    stated = (
        f"companyfacts is behind the cited filing ({' and '.join(late)}): read from the filing's own inline XBRL at "
        f"{pe}, the registrant's undimensioned USD facts only: {read}"
        + (f"; and {n_lines} reconciliation line(s) for the one-time check" if n_lines else "")
    )
    q = _quarter(merged, cfg)
    if q is not None and q.end == pe and q.basis == "derived":
        sub = next(
            (
                v
                for c, _, v in from_prior
                if prior is not None and c == q.concept and q.start == prior.period_end.isoformat()
            ),
            None,
        )
        if sub is not None and prior is not None:
            stated += (
                f"; the quarter subtracts the previous 10-Q's own year to date ending {q.start} ({prior.ref}: "
                f"{q.concept} {_m(sub)})"
            )
        else:
            stated += f"; the quarter subtracts companyfacts' year to date ending {q.start}"
    return _FilingCash(merged, stated)


def _add_rows(
    facts: dict,
    us: dict,
    found: dict[tuple[str, str | None], set[float]],
    end: str,
    filed: str,
    dropped: list[str] | None = None,
) -> list[tuple[str, str | None, float]]:
    """Add each (concept, start) -> value read from a document to ``us`` as a companyfacts-shaped row ending ``end``,
    unless companyfacts carries that concept and period already or the document tags it with two values
    (``dropped`` collects those).
    """
    added: list[tuple[str, str | None, float]] = []
    for (concept, start), vals in found.items():
        on_file = _rows(facts, "us-gaap", concept, "USD")
        if any(r["end"] == end and r.get("start") == start for r in on_file):
            continue  # quiet: companyfacts already has this figure
        if len(vals) != 1:
            if dropped is not None:
                figure = "balance" if start is None else "cash flow figure"
                dropped.append(f"a {figure} at {end} tagged with more than one value")
            continue
        row: dict[str, Any] = {"end": end, "val": vals.pop(), "accn": "", "form": ""}
        row["filed"] = filed
        if start is not None:
            row["start"] = start
        node = us.get(concept, {})
        units = dict(node.get("units", {}))
        units["USD"] = [*units.get("USD", []), row]
        us[concept] = {**node, "units": units}
        added.append((concept, start, row["val"]))
    return added


def _prior_durations(
    prior: PriorFiling, starts: set[str]
) -> dict[tuple[str, str | None], set[float]]:
    """The previous 10-Q's own (undimensioned, USD) operating cash flow and reconciliation lines ending at its period
    end and starting on one of ``starts`` (the cited year to date's start): the prior year to date.
    """
    concepts = _FILING_DURATIONS | frozenset(_LINE_TAG_RE.findall(prior.raw))
    found: dict[tuple[str, str | None], set[float]] = {}
    for f in _usd_facts(prior.raw, inline_xbrl.read_contexts(prior.raw), concepts):
        c = f.context
        if _own(f) and c.end == prior.period_end and c.start and c.start.isoformat() in starts:
            found.setdefault((f.concept, c.start.isoformat()), set()).add(f.value)  # type: ignore[arg-type]
    return found


def _needs_previous_quarter(facts: dict, raw: str, period_end: date, cfg: ExtractorConfig) -> bool:
    """Whether the values filing's quarter can be derived only with the previous 10-Q's own
    year to date (companyfacts behind by two quarters: the cited year to date minus companyfacts' latest same-start
    one is not about a quarter, or there is none). Pure; ``extract_for_security`` then reads that 10-Q.
    """
    if not cfg.cash_auto_companyfacts_behind:
        return False
    late = _companyfacts_late(facts, period_end, cfg)
    if not late:
        return False
    filing = _filing_cash(facts, raw, inline_xbrl.read_contexts(raw), period_end, None, late, cfg)
    q = None if filing is None else _quarter(filing.facts, cfg)
    return (
        q is not None
        and q.end == period_end.isoformat()
        and q.basis in ("derived", "ytd-raw")
        and not cfg.quarterly_span_min_days <= q.days <= cfg.quarterly_span_max_days
    )


def _cash_evidence(
    facts: dict, raw: str, contexts: dict[str, inline_xbrl.Context], cfg: ExtractorConfig
) -> str:
    """A FLAG note's evidence from the filing's own inline XBRL on the cash date, never a figure:
    the debt securities under a tag the composition does not count (``_DEBT_UNCOUNTED``), and a
    quoted lone debt total equal to the same-dated cash-equivalents fair value (``_CE_FAIR_VALUE``,
    any dimension but another registrant's). The empty string when there is none."""
    cash = _pick_instant(facts, _CASH)
    if cash is None:
        return ""
    on = date.fromisoformat(cash[1])
    facts_on = [
        f
        for f in _usd_facts(raw, contexts, frozenset({*_DEBT_UNCOUNTED, _CE_FAIR_VALUE}))
        if f.context.instant == on
    ]
    out: list[str] = []
    named = []
    for concept in () if cfg.debt_securities_counted else _DEBT_UNCOUNTED:
        vals = {f.value for f in facts_on if f.concept == concept and _own(f)}
        if len(vals) == 1:
            named.append(f"{concept} {_m(vals.pop())}")  # type: ignore[arg-type]
    if named:
        out.append(
            "The filing's inline XBRL tags debt securities on the cash date under a tag the reader does not count: "
            f"{', '.join(named)}; add the eligible part unless a figure above already holds it."
        )
    comp = _compose(facts, cash[0], cash[1], cfg)
    for tag, total in comp.quoted_unsplit:
        hit = next(
            (
                f
                for f in facts_on
                if f.concept == _CE_FAIR_VALUE
                and not f.context.other_axis
                and all(a != "LegalEntityAxis" for a, _ in f.context.members)
                and abs(f.value - total) < 0.5  # type: ignore[operator]
            ),
            None,
        )
        if hit is not None:
            where = ", ".join(f"{a} {m}" for a, m in hit.context.members) or "undimensioned"
            out.append(
                f"The quoted {tag} {_m(total)} equals the filing's {_CE_FAIR_VALUE} on the cash date ({where}): "
                "the total looks already inside cash and equivalents, so adding it would count it twice."
            )
    return " ".join(out)


def _cash_candidate(
    facts: dict,
    tenq_text: str,
    ref: str,
    period_end: date,
    cfg: ExtractorConfig,
    source: str,
    *,
    raw: str | None,
    filed: date | None,
    prior: PriorFiling | None = None,
    dropped: list[str] | None = None,
) -> ExtractedFact:
    """The cash candidate: ``_cash_burn`` over companyfacts, plus the ``raw`` document's own rows
    when companyfacts is behind the cited period (``_filing_cash``). A FLAG's note adds
    ``_cash_evidence``, which never sets a figure, flag or tier. ``dropped``: ``_add_rows``'s.
    """
    if raw is None:
        return _cash_burn(facts, tenq_text, ref, period_end, cfg, source)
    late = _companyfacts_late(facts, period_end, cfg)
    contexts = inline_xbrl.read_contexts(raw) if late else None
    filing = (
        _filing_cash(facts, raw, contexts, period_end, filed, late, cfg, prior, dropped)
        if contexts is not None
        else None
    )
    read = facts if filing is None else filing.facts
    fact = _cash_burn(
        read,
        tenq_text,
        ref,
        period_end,
        cfg,
        source,
        behind=None if filing is None else filing.stated,
        raw=raw,
    )
    if fact.tier is not Tier.FLAG:
        return fact
    evidence = _cash_evidence(
        read, raw, contexts if contexts is not None else inline_xbrl.read_contexts(raw), cfg
    )
    return fact.model_copy(update={"note": f"{fact.note} {evidence}"}) if evidence else fact


# ---------------------------------------------------------------------------------------------------------
# purity (revenue mix) — ALWAYS HUMAN: locate, never value
# ---------------------------------------------------------------------------------------------------------

_REVENUE = [
    ("us-gaap", "Revenues"),
    ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
    ("us-gaap", "RevenueFromContractWithCustomerIncludingAssessedTax"),
    # the TOTAL-revenue tags of two industries the three above miss, appended AFTER them so the
    # order-based tie fallback is unchanged for everyone else. Utilities: total operating revenue.
    # Banks: total net revenue = net interest income + noninterest income. Deliberately NOT
    # ``RevenuesExcludingInterestAndDividends`` (a bank's noninterest income — one component) nor
    # broker-dealer lines (``PrincipalTransactionsRevenue``, ``BrokerageCommissionsRevenue``,
    # ``SalesCommissionsAndFees``): parts of revenue, never the total.
    ("us-gaap", "RegulatedAndUnregulatedOperatingRevenue"),
    ("us-gaap", "RevenuesNetOfInterestExpense"),
]

# Public alias: the fundamentals ingest (``ingest.fundamentals``) reads the SAME revenue concepts so
# "which companyfacts tag IS revenue" has ONE source of truth and can never drift between the
# Workbench and the quarterly-series backfill. Neither reader takes the FIRST present tag: most
# filers moved from ``Revenues`` to a ``RevenueFromContractWithCustomer*`` tag around ASC 606, so
# the first present tag is often a dead series. The ingest picks the CURRENT tag
# (``ingest.fundamentals.select_revenue``); the purity branch below asks whether ANY tag reports
# annual revenue. The ORDER here is the last tie-break: two tags whose newest quarter ends on the
# same date go to the one with more quarters, then to the earlier tag.
REVENUE_CONCEPTS = _REVENUE

# The purity passage is WIDE (vs the default ±110): the grounded purity-estimate seam proposes a %
# ONLY from segment $ / total $ figures in the passage, so the located window must be big enough to carry the
# segment revenue TABLE, not just the heading. A retrieval window (not a scoring cutoff); a too-narrow window
# just means the seam can't ground it and honestly declines (fail-open to HUMAN) — never a wrong number.
_PURITY_WINDOW = 1500


def _has_annual_revenue(facts: dict) -> bool:
    """Whether the company reports positive annual revenue under ANY revenue tag (not only the first
    present one, which can be a dead series). It picks only which passage the purity candidate
    locates; never a value."""
    return any(
        r.get("start") and _days(r) > 300 and float(r["val"]) > 0
        for tax, concept in _REVENUE
        for r in _rows(facts, tax, concept, "USD")
    )


def _purity(facts: dict, tenk_text: str, ref: str, period_end: date) -> ExtractedFact:
    """Purity is interpretation-bound — the extractor LOCATES the evidence and the operator authors the %.
    Revenue names: the segment footnote; pre-revenue names: the Item-1 business description. Never valued.
    """
    if _has_annual_revenue(facts):
        # RANK segment windows by revenue-figure density (not first-match) so the actual segment TABLE — not
        # the intro's "segment" boilerplate — is what the grounded purity seam reads.
        passages = _segment_passages(
            tenk_text, ref, ["reportable segment", "segment", "revenue by"], _PURITY_WINDOW
        )
        source, why = (
            "10-k-segment",
            "Revenue reported — the theme % is the largest theme segment of total revenue (segment table located).",
        )
    else:
        passage = _locate(
            tenk_text,
            ref,
            "business-description",
            ["Item 1.", "Business", "We are", "Overview"],
            window=_PURITY_WINDOW,
        )
        passages = [passage] if passage else []
        source, why = (
            "10-k-business-description",
            "Pre-revenue — purity is a business-description read (Item-1 located).",
        )
    return ExtractedFact(
        fact_type="revenue_mix",
        tier=Tier.HUMAN,
        value=None,
        source=source,
        source_ref=ref,
        event_date=period_end,
        located_passages=passages,
        note=why
        + " The extractor never proposes a purity number — the operator authors it from the evidence.",
    )


# ---------------------------------------------------------------------------------------------------------
# the pure core + the live wrapper
# ---------------------------------------------------------------------------------------------------------


def extract_facts(
    companyfacts: dict[str, Any],
    tenq_text: str,
    tenk_text: str,
    *,
    tenq_ref: str,
    tenk_ref: str,
    tenq_date: date,
    tenk_date: date,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
    values_form: str = "10-Q",
    tenq_raw: str | None = None,
    tenq_filed: date | None = None,
    tenq_prior: PriorFiling | None = None,
    class_terms: ClassTerms | None = None,
    cash_dropped: list[str] | None = None,
    shares_dropped: list[str] | None = None,
) -> list[ExtractedFact]:
    """Pure: companyfacts and two filing texts -> the purity, shares and cash
    candidates.

    The ``tenq_*`` arguments are the VALUES filing, a 10-Q or a 10-K (``values_form``). ``tenq_raw``
    is its raw document and ``tenq_filed`` its filing date; without them the candidates come from
    companyfacts and text only. ``tenq_prior``: the previous 10-Q. ``class_terms``: the newest
    annual report (``_weigh``). ``*_dropped``: parts left out.
    """
    facts = companyfacts["facts"]
    cash_source = "10-k" if values_form == "10-K" else "10-q"
    return [
        _purity(facts, tenk_text, tenk_ref, tenk_date),
        _shares(
            facts,
            tenq_text,
            tenq_ref,
            tenq_date,
            raw=tenq_raw,
            filed=tenq_filed,
            cfg=cfg,
            terms=class_terms,
            dropped=shares_dropped,
        ),
        _cash_candidate(
            facts,
            tenq_text,
            tenq_ref,
            tenq_date,
            cfg,
            cash_source,
            raw=tenq_raw,
            filed=tenq_filed,
            prior=tenq_prior,
            dropped=cash_dropped,
        ),
    ]


def _doc_url(cik: int, accession: str, primary_doc: str) -> str:
    doc = primary_doc.rsplit("/", 1)[-1]
    return f"{get_settings().sec_archives_base}/{cik}/{accession.replace('-', '')}/{doc}"


def companyfacts_url(cik: str | int) -> str:
    """The SEC XBRL companyfacts JSON endpoint for a CIK (data.sec.gov)."""
    return f"{get_settings().sec_data_base}/api/xbrl/companyfacts/CIK{int(cik):010d}.json"


@dataclass(frozen=True)
class _Document:
    """One read filing: its URL, the raw document (its inline XBRL), the cleaned text, the period of report and the
    filing date (None when the submissions row has none readable)."""

    url: str
    raw: str
    text: str
    period_end: date
    filed: date | None


def _read_document(client: EdgarClient, cik: int, f: dict[str, str]) -> _Document:
    """One submissions row (``filings_of``'s shape) -> the read document. The ONE document request of a filing
    (cache-first, ``forms/`` = cached forever); the raw text is kept for the inline-XBRL reads (shares, cash).
    """
    url = _doc_url(cik, f["accession"], f["primary_doc"])
    raw = client.get_text(url, f"forms/{f['accession']}/{f['primary_doc'].rsplit('/', 1)[-1]}")
    # The date threaded to the extractors is the PERIOD OF REPORT (quarter/year end), NOT the filing
    # date — their staleness gates and event_date stamps are period semantics (a cover's "as of"
    # date is always BEFORE the filing date). Falls back to the filing date only when a submissions
    # row carries no reportDate.
    return _Document(
        url,
        raw,
        clean_filing_text(raw),
        date.fromisoformat(f.get("report_date") or f["filed"]),
        parse_filing_date(f.get("filed")),
    )


def _read_filing(client: EdgarClient, cik: int, f: dict[str, str]) -> tuple[str, str, date]:
    """``_read_document`` as (document URL, cleaned text, period of report)."""
    d = _read_document(client, cik, f)
    return d.url, d.text, d.period_end


def _latest_filing(client: EdgarClient, cik: int, form: str) -> tuple[str, str, date] | None:
    hits = filings_of(fetch_submissions(client, cik), form)
    return _read_filing(client, cik, hits[0]) if hits else None


def _public_at(f: dict[str, str]) -> datetime:
    """When a periodic filing became public (invariant #1): its listed acceptance when
    ``resolve_public_acceptance`` trusts it, else the end of its filing date in ET (late, never
    early); ``datetime.min`` with no readable filing date. Request-free.
    """
    accepted = resolve_public_acceptance(f.get("accepted"), f.get("filed")).at
    if accepted is not None:
        return accepted
    filed = parse_filing_date(f.get("filed"))
    # no readable filing date (never seen on EDGAR): order it oldest rather than guess a public time
    return (
        filing_date_bound(filed) if filed is not None else datetime.min.replace(tzinfo=timezone.utc)
    )


# The forms the router weighs: the periodic path's and the annual path's. Exact
# match, as everywhere: an amendment or a current report (8-K, 6-K) never decides the path.
_PERIODIC_FORMS = ("10-Q", "10-K")
_ANNUAL_FORMS = ("20-F", "40-F")


def _takes_annual_path(subs: dict[str, Any]) -> bool:
    """Whether a company goes down the annual (20-F/40-F) path: its newest periodic filing, by when
    each became public (``_public_at``, never by period of report), is a 20-F or 40-F, or it has no
    periodic filing at all. A tie on public time keeps the quarterly path."""
    newest: tuple[datetime, str] | None = None
    for form in _PERIODIC_FORMS + _ANNUAL_FORMS:
        row = next(iter(filings_of(subs, form)), None)
        if row is None:
            continue  # quiet: the company filed none of this form
        at = _public_at(row)
        if newest is None or at > newest[0]:  # strictly newer: a tie keeps the earlier-listed form
            newest = (at, form)
    return newest is None or newest[1] in _ANNUAL_FORMS


def _newer(tenq: dict[str, str] | None, tenk: dict[str, str] | None) -> dict[str, str] | None:
    """The values filing: the NEWER of the latest 10-Q and the latest 10-K by when each became
    public, never by period of report. A tie keeps the 10-Q.
    """
    if tenq is None or tenk is None:
        return tenq or tenk
    return tenk if _public_at(tenk) > _public_at(tenq) else tenq


def extract_for_security(
    client: EdgarClient,
    cik: str | int,
    *,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
    values_only: bool = False,
    skips: SkipReporter | None = None,
) -> list[ExtractedFact]:
    """Live (cache-first) wrapper: CIK -> companyfacts + the latest 10-Q and/or 10-K -> candidates;
    an empty list when the issuer has no 10-Q or 10-K. Shares and cash cite the newer filing
    (``_newer``); purity prefers the 10-K (``values_only``: the values filing). Each document is
    read at most once, and only when a candidate needs it. ``skips``: parts left out."""
    cik = int(cik)
    cf = client.get_json(
        companyfacts_url(cik),
        f"companyfacts/CIK{cik:010d}.json",
    )
    subs = fetch_submissions(client, cik)
    tenq = next(iter(filings_of(subs, "10-Q")), None)
    tenk = next(iter(filings_of(subs, "10-K")), None)
    values_row = _newer(tenq, tenk)
    if values_row is None:
        return (
            []
        )  # no domestic periodic filing (foreign 20-F/6-K issuer) — nothing the extractor covers
    purity_row = tenk or tenq  # purity / segment source (prefer the 10-K; fall back to the 10-Q)
    if values_only:
        purity_row = values_row
    v = _read_document(client, cik, values_row)
    prior = _previous_quarter(client, cik, subs, cf["facts"], v, cfg)
    p = (
        (v.url, v.text, v.period_end)
        if purity_row["accession"] == values_row["accession"]
        else _read_filing(client, cik, purity_row)
    )

    dropped: list[str] = []
    shares_dropped: list[str] = []
    told: dict[str, Any] = (
        {} if skips is None else {"cash_dropped": dropped, "shares_dropped": shares_dropped}
    )

    def run(terms: ClassTerms | None = None) -> list[ExtractedFact]:
        return extract_facts(
            cf,
            v.text,
            p[1],
            tenq_ref=v.url,
            tenk_ref=p[0],
            tenq_date=v.period_end,
            tenk_date=p[2],
            cfg=cfg,
            values_form="10-K" if values_row is tenk else "10-Q",
            tenq_raw=v.raw,
            tenq_filed=v.filed,
            tenq_prior=prior,
            **({"class_terms": terms} if terms is not None else told),
        )

    facts = run()
    if skips is not None:
        for kind, parts in ((CASH_PART_UNREAD, dropped), (SHARE_COUNT_PART_UNREAD, shares_dropped)):
            skips.parts(
                kind,
                values_row["accession"],
                parts,
                form="10-K" if values_row is tenk else "10-Q",
                filed=values_row["filed"],
            )
    # THE ANNUAL REPORT AS A SECOND SOURCE OF CLASS TERMS: a 10-Q rarely restates the class rights
    # its 10-K states. Only when the share count leaves a class unread and the newest 10-K is
    # another filing: one more document (cache-first, ``forms/`` cached forever; already read when
    # it is the purity filing).
    shares = next((f for f in facts if getattr(f, "fact_type", None) == "shares_outstanding"), None)
    if (
        shares is None
        or CLASS_ECONOMICS_UNREAD not in shares.flags
        or tenk is None
        or tenk["accession"] == values_row["accession"]
    ):
        return facts
    k_url, k_text = (
        (p[0], p[1])
        if purity_row["accession"] == tenk["accession"]
        else _read_filing(client, cik, tenk)[:2]
    )
    terms = ClassTerms(k_text, k_url, f"10-K {tenk['accession']}")
    again = next(f for f in run(terms) if f.fact_type == "shares_outstanding")
    return [again if f is shares else f for f in facts]


def _previous_quarter(
    client: EdgarClient,
    cik: int,
    subs: dict[str, Any],
    facts: dict,
    v: _Document,
    cfg: ExtractorConfig,
) -> PriorFiling | None:
    """One more document (cache-first, like every document): the newest 10-Q whose period of report
    precedes the values filing's, read only when ``_needs_previous_quarter``; None otherwise or when
    there is none.
    """
    if not _needs_previous_quarter(facts, v.raw, v.period_end, cfg):
        return None
    pe = v.period_end.isoformat()
    row = next(
        (r for r in filings_of(subs, "10-Q") if r["report_date"] and r["report_date"] < pe), None
    )
    if row is None:
        return None
    d = _read_document(client, cik, row)
    return PriorFiling(d.url, d.raw, d.period_end)


def extract_with_annual_fallback(
    client: EdgarClient,
    cik: str | int,
    *,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
    values_only: bool = False,
    today: date | None = None,
    skips: SkipReporter | None = None,
) -> ExtractionResult:
    """The extract route's entry: the periodic path (``extract_for_security``, with the share-count
    age limit) unless ``_takes_annual_path``, else the annual 20-F/40-F path. The path is chosen
    from submissions first, because the periodic path fetches companyfacts, which some annual filers
    lack. ``today`` None means the market date. ``skips`` takes each filing a part of which was left out.
    """
    told: dict[str, Any] = {} if skips is None else {"skips": skips}
    cik = int(cik)
    subs = fetch_submissions(client, cik)
    if not _takes_annual_path(subs):
        # the age limit: a share count older than the limit is not offered
        day = today or market_today()
        return ExtractionResult(
            facts=[
                apply_age_limit(f, day, cfg)
                for f in extract_for_security(client, cik, cfg=cfg, values_only=values_only, **told)
            ]
        )
    # Lazy import keeps the module DAG acyclic: the annual modules import this module's URL helpers.
    # annual_facts_for_security fetches the annual document ONCE and feeds BOTH the cover-shares and
    # the statements-runway extractors from that one text (never a second multi-MB pull).
    from ingest.edgar.annual_runway import annual_facts_for_security

    if today is None:  # the production call, unchanged
        return annual_facts_for_security(client, cik, cfg=cfg, **told)
    return annual_facts_for_security(client, cik, cfg=cfg, today=today, **told)


# --- a successor issuer's CIK lineage ----------------------------------------------------------
#
# A successor issuer (8-K12B / 8-K12G3) keeps its ticker under a NEW CIK; until it files its own periodic report, its
# newest 10-Q / 10-K / 20-F / 40-F sits under a confirmed PREDECESSOR's CIK (``securities/cik_lineage.py``). The
# extractor reads ONE company's filings (the values filing, its companyfacts, the previous quarter, the 10-K's class
# terms), so the lineage picks WHICH CIK it reads (``lineage_filer``) and every number read from a predecessor is
# offered for the steward, never applied (``from_predecessor``).

# The flag on every value read from a predecessor's filing: never AUTO (it is not in the annual rule's
# ``ANNUAL_ONLY_FLAGS`` either), so it waits for the steward like any flag.
PREDECESSOR_FILING = "predecessor-filing"


def _has_periodic(subs: dict[str, Any]) -> bool:
    return any(filings_of(subs, form) for form in _PERIODIC_FORMS + _ANNUAL_FORMS)


def lineage_filer(client: EdgarClient, ciks: list[str] | tuple[str, ...]) -> int:
    """Which CIK of a lineage (the current CIK first) the extractor reads: the current CIK whenever
    it lists any 10-Q, 10-K, 20-F or 40-F, else the predecessor whose newest such filing is newest
    by public time (a tie keeps lineage order), else the current CIK. A lineage of one reads
    nothing.
    """
    current = int(ciks[0])
    if len(ciks) < 2 or _has_periodic(fetch_submissions(client, current)):
        return current
    best: tuple[datetime, int] | None = None
    for c in ciks[1:]:
        subs = fetch_submissions(client, int(c))
        rows = [r for form in _PERIODIC_FORMS + _ANNUAL_FORMS for r in filings_of(subs, form)[:1]]
        if not rows:
            continue  # quiet: no filing of this form; the next form is tried
        newest = max(_public_at(r) for r in rows)
        if best is None or newest > best[0]:
            best = (newest, int(c))
    return best[1] if best is not None else current


def from_predecessor(result: ExtractionResult, filer: int, current: int) -> ExtractionResult:
    """``result`` as read from ``filer``'s filings, for the company now on ``current``; unchanged
    when they are the same CIK. Otherwise every candidate carries ``PREDECESSOR_FILING`` and a note,
    and AUTO becomes FLAG: a predecessor's share count may sit on another basis (an exchange ratio).
    """
    if int(filer) == int(current):
        return result
    why = (
        f"Read from the predecessor's filing (CIK {int(filer)}): this company (CIK {int(current)}) has filed no "
        "10-Q, 10-K, 20-F or 40-F of its own yet. Check the succession's exchange ratio before approving a share "
        "count: a predecessor's count is this company's only at one new share for one old."
    )
    facts = [
        f.model_copy(
            update={
                "tier": Tier.FLAG if f.tier == Tier.AUTO else f.tier,
                "flags": (
                    [*f.flags, PREDECESSOR_FILING]
                    if PREDECESSOR_FILING not in f.flags
                    else list(f.flags)
                ),
                "note": f"{why} {f.note}".strip(),
            }
        )
        for f in result.facts
    ]
    return result.model_copy(update={"facts": facts})


def _annual_purity_for_subs(
    client: EdgarClient, cik: int, subs: dict[str, Any], *, dropped: list[str] | None = None
) -> ExtractionResult:
    """Locate segment footnote and Item 4 business passages from an annual foreign filer's latest 20-F/40-F.

    Always a ``Tier.HUMAN`` candidate with ``value=None`` (the operator authors the purity percentage). With no
    numeric segment passages in the primary document (a 40-F wrapper), falls back to the statements exhibit
    (``statement_sources.resolve_statements``); ``dropped`` collects the error's class when that fails.
    """
    best: tuple[date, str, dict[str, str]] | None = None
    for form in _ANNUAL_FORMS:
        hits = filings_of(subs, form)
        if not hits:
            continue  # quiet: this predecessor filed none of these forms
        row = hits[0]
        d = date.fromisoformat(row.get("report_date") or row["filed"])
        if best is None or d > best[0]:
            best = (d, form, row)
    if best is None:
        return ExtractionResult(facts=[], empty_reason="no-annual-filing")
    period_end, form, row = best
    ref, text, _ = _read_filing(client, cik, row)
    seg_anchors = [
        "reportable segment",
        "operating segment",
        "segment",
        "revenue by",
        "disaggregation of revenue",
    ]
    seg_passages = _segment_passages(text, ref, seg_anchors, _PURITY_WINDOW)
    has_numeric_seg = any(bool(_SEG_NUM_RE.search(p.excerpt)) for p in seg_passages)
    winning_ref = ref
    if not has_numeric_seg:
        # 40-F/MJDS wrapper fallback: statements & segment footnote often live in an EX-99 exhibit.
        try:
            from ingest.edgar.statement_sources import (
                AnnualFiling,
                ResolvedStatements,
                resolve_statements,
            )

            resolved = resolve_statements(
                client,
                AnnualFiling(
                    cik=cik,
                    accession=row["accession"],
                    primary_url=ref,
                    primary_text=text,
                    report_date=period_end,
                    form=form,
                ),
            )
            if isinstance(resolved, ResolvedStatements) and resolved.source_ref != ref:
                ex_seg = _segment_passages(
                    resolved.text, resolved.source_ref, seg_anchors, _PURITY_WINDOW
                )
                if ex_seg:
                    seg_passages = ex_seg
                    has_numeric_seg = any(bool(_SEG_NUM_RE.search(p.excerpt)) for p in seg_passages)
                    winning_ref = resolved.source_ref
        except Exception as exc:  # noqa: BLE001 — fail-open to primary document passages
            if dropped is not None:
                dropped.append(type(exc).__name__)

    biz_passage = _locate(
        text,
        ref,
        "business-description",
        ["Item 4.", "Information on the Company", "Business Overview", "Overview", "We are"],
        window=_PURITY_WINDOW,
    )
    form_slug = form.lower()
    if seg_passages and has_numeric_seg:
        passages = [*seg_passages, *([biz_passage] if biz_passage else [])]
        source = f"{form_slug}-segment"
        why = (
            f"{form} segment disclosures located — the theme % is the largest theme segment of total "
            "revenue (segment table located)."
        )
    elif biz_passage is not None:
        passages = [biz_passage, *seg_passages]
        source = f"{form_slug}-business-description"
        why = f"{form} business description located (Item 4 / overview)."
    else:
        passages = list(seg_passages)
        source = f"{form_slug}-business-description"
        why = f"{form} annual filing read — review filing directly to author purity."

    return ExtractionResult(
        facts=[
            ExtractedFact(
                fact_type="revenue_mix",
                tier=Tier.HUMAN,
                value=None,
                source=source,
                source_ref=winning_ref,
                event_date=period_end,
                located_passages=passages,
                note=why
                + " The extractor never proposes a purity number — the operator authors it from the evidence.",
            )
        ]
    )


def extract_purity_for_security(
    client: EdgarClient,
    cik: str | int,
    *,
    include_annual: bool = False,
    dropped: list[str] | None = None,
) -> ExtractionResult:
    """A plain user's extract: the purity candidate alone (share count and cash are steward-decided
    platform values). An annual-path company gets ``no-annual-filing`` with no 20-F/40-F, else
    ``purity-not-covered`` unless ``include_annual``, which locates passages in its annual document
    (``_annual_purity_for_subs``, which ``dropped`` goes to).
    """
    cik = int(cik)
    subs = fetch_submissions(client, cik)
    if _takes_annual_path(subs):
        has_annual = any(filings_of(subs, form) for form in _ANNUAL_FORMS)
        if not has_annual:
            return ExtractionResult(facts=[], empty_reason="no-annual-filing")
        if not include_annual:
            return ExtractionResult(facts=[], empty_reason="purity-not-covered")
        return _annual_purity_for_subs(client, cik, subs, dropped=dropped)
    row = next(iter(filings_of(subs, "10-K")), None) or next(iter(filings_of(subs, "10-Q")))
    cf = client.get_json(companyfacts_url(cik), f"companyfacts/CIK{cik:010d}.json")
    ref, text, period_end = _read_filing(client, cik, row)
    return ExtractionResult(facts=[_purity(cf["facts"], text, ref, period_end)])


def extract_annual_purity_for_security(client: EdgarClient, cik: str | int) -> ExtractionResult:
    """Build Studio purity locator covering both domestic (10-K/10-Q) and foreign annual (20-F/40-F) filers."""
    return extract_purity_for_security(client, cik, include_annual=True)


__all__ = [
    "CLASS_OUTSIDE_EPS",
    "COMPANYFACTS_BEHIND",
    "COVER_AFTER_FILING",
    "PREDECESSOR_FILING",
    "PriorFiling",
    "RefusedCover",
    "YTD_DERIVED_ACROSS_FILINGS",
    "YTD_DERIVED_ACROSS_TAGS",
    "cover_after_filing",
    "extract_annual_purity_for_security",
    "extract_facts",
    "extract_for_security",
    "extract_purity_for_security",
    "extract_with_annual_fallback",
    "from_predecessor",
    "lineage_filer",
    "ExtractedFact",
    "refused_cover_note",
    "screen_cover_rows",
]
