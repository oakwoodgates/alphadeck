"""Annual-cover shares for the DARK names (Retrieval Slice 1) — 20-F/40-F, FLAG-only by construction.

A basket name with NO 10-K/10-Q (a foreign private issuer) gets an honest, current shares-outstanding
count — and therefore a market cap — from the cover of its latest annual foreign filing (20-F or 40-F),
at tier FLAG, carrying its located cover passage and its age. Roughly a fifth of a real basket was dark
this way. The rules below are canon in ``docs/EXTRACTOR.md`` ("The annual-cover path"); the
dated measurement that established them is PR #221, and the values are pinned in
``tests/ingest/test_annual_shares.py`` + its fixtures — the tests are the oracle, not a prose doc.

THE STRUCTURAL BOUND — why this is its own module, not a branch inside ``extract_facts``: the periodic
extractor's confirm-and-go gate (``extract.py::_shares``) passes when the cover as-of >= the period end,
which is TRUE BY SEC FORM INSTRUCTION on every annual cover ("…as of the close of the period covered by
the annual report") while the value is a fiscal year or more old (measured 204-569 days; PR #221). An annual filer routed
through it would pre-fill a year-old count at the lowest-friction tier. This module is structurally
unable to do that: the pre-fill tier's token appears NOWHERE in this file (a source-scan test asserts
it — the display-signals idiom), and every emitted fact is ``Tier.FLAG`` — the operator ratifies, always.

FAIL CLOSED: no cover-instruction match (PRIMARY or SECONDARY) -> NO value. Never a looser pattern, and
never companyfacts alone — a fact without its located passage would break the no-passage-no-fact contract
the operator chose (Option B). Two STRICT instructions, tried in order: the class-enumeration primary and
the direct-count secondary (PBM). PBM is the discriminator: its cue-lookalike is an EPS note ~400k chars
deep ("number of outstanding shares - basic and diluted", which lacks "the issuer's" and so matches
NEITHER instruction), while its real cover ("The number of the issuer's outstanding common shares … was
2,293,277") is read by the secondary — the deep lookalike must stay unmatched. THE INLINE EXCEPTION
(decision D5): when the cover's own inline XBRL tags its count per class of common stock (NVO's A and B
shares), two or more such classes, each printed on the cover, are offered as their SUM, still flagged
``multi-value-cover`` so the steward ratifies (``_inline_classes``). Deterministic parse only
(#3): no LLM anywhere on this path.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from typing import Any

from domain import ads
from domain.config import DEFAULT_EXTRACTOR_CONFIG, ExtractorConfig
from domain.extraction import ExtractedFact, ExtractionResult, LocatedPassage, Tier
from domain.market_time import market_today
from ingest.edgar import ads_ratio
from ingest.edgar import inline_xbrl as ix
from ingest.edgar.client import EdgarClient
from ingest.edgar.converts import clean_filing_text
from ingest.edgar.extract import (
    COVER_AFTER_FILING,
    _doc_url,
    companyfacts_url,
    refused_cover_note,
    screen_cover_rows,
)
from ingest.edgar.submissions import fetch_submissions, filings_of

# The SEC form instruction ITSELF — the discriminator between a real annual cover and a footnote
# lookalike. VALIDATED against all 48 dark names (spec §4 / answer key §6); every arm is load-bearing:
# - `issuer` OR `registrant`: a 40-F cover reads "of the Registrant's classes" (OGI, CRLBF, DRUG)
#   where a 20-F reads "of the issuer's classes" — a draft matching only `issuer` silently dropped
#   three real names, invisibly (#9).
# - `each of` is OPTIONAL: OGI and DRUG omit it; CRLBF and the 20-Fs include it.
# - `\W{0,3}s` for the possessive: the apostrophe survives tag-stripping as `'`, `’`, or a space, and
#   EHVVF renders `issuer&rsquo;s` — only ``clean_filing_text``'s html.unescape normalizes it.
# Run it against ``clean_filing_text`` output ONLY, and do not narrow it: a "simplified" version
# silently dropped four real names during validation.
_COVER_INSTRUCTION_RE = re.compile(
    r"outstanding shares of (?:each of )?the (?:issuer|registrant)\W{0,3}s classes", re.IGNORECASE
)
# The SECONDARY cover instruction — the DIRECT-COUNT phrasing some FPIs use instead of enumerating
# classes: "The number of the issuer's outstanding common shares as of March 31, 2026 was 2,293,277"
# (PBM). Tried ONLY when the primary fails (the `or` short-circuits, so the primary names are untouched),
# and just as strict/fail-closed: it requires "the issuer's|registrant's outstanding … shares", so PBM's
# deep EPS lookalike ("number of outstanding shares - basic and diluted", which lacks "the issuer's") does
# NOT match. Validated live across all 48 dark names: recovers PBM and nothing else (43 primary + PBM =
# 44/44 annual filings; no dark name matches BOTH, so the fallback order can never mis-pick).
_COVER_INSTRUCTION_ALT_RE = re.compile(
    r"number of the (?:issuer|registrant)\W{0,3}s outstanding (?:common |ordinary )?shares",
    re.IGNORECASE,
)

# A share count with grouped thousands — BOTH separators: `385,417,665` and NVS's European-convention
# `1 908 151 679` (answer key Finding C). The leading `\b` keeps a match from starting mid-number,
# which also keeps 4-digit years inert ("December 31, 2025" cannot match: `\d{1,3}` never spans the
# year and no digit triplet follows its separator).
_COUNT_RE = re.compile(r"\b\d{1,3}(?:[,\s ]\d{3})+\b")

# How much REAL context the located passage shows around the instruction + the counts (display window,
# not a match bound): a little before the instruction, then through the last matched count plus a tail
# so subset/class wording ("… including 17,371,450 ADSs …") is visible where the operator ratifies.
_EXCERPT_PRE_CHARS = 60
_EXCERPT_TAIL_CHARS = 140

# ---------------------------------------------------------------------------------------------------------
# the ADS ratio (spec §10) — apply where READ, SUPPRESS where not
# ---------------------------------------------------------------------------------------------------------
# The cover states ORDINARY shares; the price feed carries the ADS price. Ratios measured from the
# filings' own words run 1:1 up to 120:1 — a raw shares×price overstates the cap N-fold, and the mid-size
# errors (2x, 5x) are exactly the ones the operator's market-cap intuition does NOT catch. Detection can
# never be proven complete, so the rule is fail-closed one layer down from the cover cue: a READ ratio is
# applied; ADR evidence WITHOUT a defensible ratio (missing / fractional / CONFLICTING statements)
# suppresses the cap; no evidence at all computes 1:1 with the assumption recorded. Better detection later
# moves a name from suppressed→correct, never from wrong→right.

# Word numbers, compounds ("four hundred", "thirty two thousand and five hundred") and fractions ("one-tenth of
# one") are read by ``ingest/edgar/ads_ratio.parse_ratio_phrase`` (W4), exactly.

# the number-phrase chunk each arm captures: lazily up to the word "share(s)"
_NP = r"(.{1,40}?)\s*(?:new\s+)?(?:ordinary|common|equity|Ordinary|Common)?\s*[Ss]hares?\b"
# arm A — an explicit ADS/ADR noun then "represents/representing" (doc-wide prose): "each ADS
# represents five (5) common shares", "each of which represents ten shares". ("deposit[ao]r?y" nets
# the real "depository" misspelling seen in the wild.)
_ADS_ARM_A = re.compile(
    r"each (?:of which |of our )?(?:ADSs?|ADRs?|American [Dd]eposit[ao]r?y (?:Shares?|Receipts?))?"
    r"\s*(?:will )?represent(?:s|ing)?\s+" + _NP,
    re.IGNORECASE,
)
# arm C — "one ADS represents/representing N shares" (price-table footnotes; the TARGET of a
# ratio-change sentence). The "changed FROM one ADS representing X" arm is HISTORY and is excluded at
# match time (a from-preceded match) — real filings state both the old and new ratio in one sentence.
_ADS_ARM_C = re.compile(
    r"one (?:ADS|ADR|American Depositary Share)\s+(?:will )?represent(?:s|ing)?\s+" + _NP,
    re.IGNORECASE,
)
# arm D — the noun-BEFORE-each form: "American Depositary Shares, each representing one share"
# (the noun and "each" straddle a comma/paren) — doc-wide, noun explicit.
_ADS_ARM_D = re.compile(
    r"(?:ADSs?|ADRs?|American [Dd]eposit[ao]r?y (?:Shares?|Receipts?))[^.]{0,40}?[,)]\s*"
    r"each representing\s+" + _NP,
    re.IGNORECASE,
)
# arm B — the securities-registered TABLE row: "each representing four ordinary shares" with NO
# adjacent ADS noun (table-cell boundaries separate them — the form a prose-only parser misses).
# REGION-SCOPED to the cover's registration block, never doc-wide (elsewhere "each representing"
# belongs to warrants/units).
_ADS_ARM_B = re.compile(r"each (?:of which )?represent(?:s|ing)\s+" + _NP, re.IGNORECASE)

_ADS_MENTION_RE = re.compile(r"American Depositar|\bADSs?\b|\bADRs?\b", re.IGNORECASE)
# The registration block starts at the FIRST "Securities registered" heading — the 12(b) table (where
# the ADS row lives) precedes the 12(g)/15(d) ones, so `find`, never `rfind` (the last heading sits
# PAST the ADS row and hid it). Retrieval windows (the `_PURITY_WINDOW` precedent), not match bounds:
_SR_ANCHOR = "securities registered"
_SR_MAX_SPAN = (
    8000  # a "Securities registered" further than this from the cue isn't the cover's block
)
_SR_FALLBACK_PRE = (
    4000  # no heading found -> the window just before the cue stands in for the block
)


def _ratio_text(v: Fraction) -> str:
    """A ratio in the note's words: ``5`` · ``0.1`` · ``32,500`` (exact; a non-terminating fraction as ``1/3``)."""
    if v.denominator == 1:
        return f"{v.numerator:,}"
    d = ads.exact_decimal(v)
    return format(d, "f") if d is not None else f"{v.numerator}/{v.denominator}"


@dataclass(frozen=True)
class AdsReading:
    """What the ADS reader made of one annual filing (``_detect_ads_ratio``).

    ``status``: ``known`` (one defensible ratio IN FORCE ON THE COUNT'S DATE) · ``unread`` (ADR evidence but no
    defensible ratio: none, an unknown fraction, a non-terminating one, a conflict, an unreadable change) ·
    ``terminated`` (a dated sentence ends the ADR programme and the cover lists no ADS) · ``None`` (no ADR evidence:
    1:1). ``ratio`` = ordinary shares per ADS, exact (``known`` only). ``changes_on`` = the effective date of a
    change the filing states after the count's date (``known``) or of the termination (``terminated``). ``flags``
    are the ADS flags the candidate carries (each keeps it from the machine: ``domain.platform_values``); ``why``
    the note's sentence; ``hits`` every statement read (text, offset, value or None); ``evidence`` = the (text,
    offset) that set the reading, shown as its located passage."""

    status: str | None
    ratio: Fraction | None
    changes_on: date | None
    flags: tuple[str, ...]
    why: str
    hits: list[tuple[str, int, Fraction | None]]
    evidence: tuple[str, int] | None


def _unread(why: str, hits, evidence=None) -> AdsReading:
    return AdsReading("unread", None, None, ("ads-ratio-unread",), why, hits, evidence)


def _detect_ads_ratio(
    text: str,
    cue_start: int,
    has_f6_filing: bool,
    cfg: ExtractorConfig,
    count_date: date,
) -> AdsReading:
    """The ADS reading of the CLEANED annual text for a count dated ``count_date`` (``AdsReading``).

    Evidence = any ratio-shaped phrase, an ADS/ADR mention inside the cover's securities-registered block, or an
    F-6-family filing on record (a POSITIVE signal only: its absence never implies "not an ADR").

    THE RATIO IN FORCE ON THE COUNT'S DATE (W4, S17): every cap path divides the count by the ratio and then by the
    listed splits between the count's date and the close (``domain.ads.ads_divisor``), and the split list carries
    an ADS ratio change as the ADS's own split. So a readable change (``ads_ratio.read_changes``) on or before the
    count's date sets the ratio (its NEW side: LGHL's 32,500 of 2025-11-26 over its stale registration row's 1);
    one after it leaves its OLD side in force and records its date (BWAY: 2 on 2025-12-31, changing 2026-03-03).
    A plain statement equal to a side of a stated change is history (explained); any other distinct value is a
    conflict. A ratio above ``annual_ads_ratio_max`` needs its words and digits both stated and agreeing, and never
    exceeds ``annual_ads_ratio_ceiling``; one below ``annual_ads_ratio_floor`` is unread.
    """
    sr = text.lower().find(_SR_ANCHOR)
    if 0 <= sr < cue_start and cue_start - sr <= _SR_MAX_SPAN:
        region_start, region = sr, text[sr:cue_start]
    else:
        region_start = max(0, cue_start - _SR_FALLBACK_PRE)
        region = text[region_start:cue_start]

    changes = ads_ratio.read_changes(text)
    values: dict[Fraction, bool] = {}  # value -> stated with words and digits agreeing somewhere
    hits: list[tuple[str, int, Fraction | None]] = []
    evidence = has_f6_filing or bool(_ADS_MENTION_RE.search(region))
    first_hit: tuple[str, int] | None = None
    for arm, scope, base in (
        (_ADS_ARM_A, text, 0),
        (_ADS_ARM_C, text, 0),
        (_ADS_ARM_D, text, 0),
        (_ADS_ARM_B, region, region_start),
    ):
        for h in arm.finditer(scope):
            # "changed FROM one ADS representing X … to a new ratio of …" — the from-arm is history
            if scope[max(0, h.start() - 8) : h.start()].lower().endswith("from "):
                continue
            if arm is not _ADS_ARM_B and not re.search(
                r"ADS|ADR|American [Dd]epositar", h.group(0)
            ):
                continue  # the noun group is optional in arm A's grammar; outside the block, demand it
            if changes.covers(base + h.start()):
                continue  # inside a readable change sentence: the change reads it, with its date
            p = ads_ratio.parse_ratio_phrase(h.group(1))
            v = None if p is None else p.value
            htext = re.sub(r"\s+", " ", h.group(0))[:120]
            hits.append((htext, base + h.start(), v))
            evidence = True
            if p is not None:
                values[p.value] = values.get(p.value, False) or p.both_forms
                if first_hit is None:
                    first_hit = (htext, base + h.start())
    for v, both, off, sentence in changes.loose:
        hits.append((sentence[:120], off, v))
        values[v] = values.get(v, False) or both
        evidence = True
    if changes.changes or changes.unparseable:
        evidence = True

    # an ADR TERMINATION: a dated past-tense sentence, and a cover that lists no ADS any more (a sentence about an
    # older programme beside a listed ADS is a conflict, never a termination)
    ended = ads_ratio.read_terminations(text)
    if ended:
        t = max(ended, key=lambda x: x.effective)
        if _ADS_MENTION_RE.search(region):
            return _unread(
                f"a sentence states the ADR programme was terminated on {t.effective.isoformat()} "
                f'("{t.sentence[:160]}") while the cover still lists an ADS',
                hits,
                (t.sentence, t.offset),
            )
        return AdsReading(
            "terminated",
            None,
            t.effective,
            ("ads-terminated",),
            f'the ADR programme was terminated on {t.effective.isoformat()} ("{t.sentence[:200]}"): the count '
            f"prices 1:1 against the ordinary line from that day, when no split is listed between the count's "
            f"date and the close; before it the cap is WITHHELD",
            hits,
            (t.sentence, t.offset),
        )
    if changes.unparseable:
        return _unread(
            f"a ratio-change sentence states an amount whose words and digits disagree "
            f'("{changes.unparseable[0][:160]}")',
            hits,
        )
    if not evidence:
        return AdsReading(None, None, None, (), "", hits, None)

    flags: list[str] = []
    chosen: Fraction | None = None
    changes_on: date | None = None
    source: tuple[str, int] | None = None
    both_for: dict[Fraction, bool] = dict(values)
    explained: set[Fraction] = set()
    for c in changes.changes:
        explained.add(c.new)
        both_for[c.new] = both_for.get(c.new, False) or c.both_forms
        if c.old is not None:
            explained.add(c.old)
    by_date: dict[date, set[Fraction]] = {}
    for c in changes.changes:
        by_date.setdefault(c.effective, set()).add(c.new)
    if any(len(v) > 1 for v in by_date.values()):
        return _unread("two ratio changes state different new ratios on one date", hits)
    before = sorted(
        (c for c in changes.changes if c.effective <= count_date), key=lambda c: c.effective
    )
    after = sorted(
        (c for c in changes.changes if c.effective > count_date), key=lambda c: c.effective
    )
    if after:
        if len({c.effective for c in after}) > 1:
            return _unread("more than one ratio change is stated after the count's date", hits)
        nxt = after[0]
        if nxt.old is None:
            return _unread(
                f"a ratio change effective {nxt.effective.isoformat()}, after the count's date, states no "
                "ratio before it",
                hits,
                (nxt.sentence, nxt.start),
            )
        if before and before[-1].new != nxt.old:
            return _unread("the stated ratio changes do not chain", hits, (nxt.sentence, nxt.start))
        chosen, changes_on, source = nxt.old, nxt.effective, (nxt.sentence, nxt.start)
        flags.append("ads-ratio-changed-after-count")
    elif before:
        last = before[-1]
        chosen, source = last.new, (last.sentence, last.start)
        flags.append("ads-ratio-changed")
    if chosen is not None:
        stray = sorted(set(values) - explained - {chosen})
        if stray:
            return _unread(
                f"CONFLICTING ratios stated ({', '.join(_ratio_text(v) for v in sorted({*stray, chosen}))})",
                hits,
                source,
            )
    elif len(values) == 1:
        chosen = next(iter(values))
        source = first_hit
    elif len(values) > 1:
        return _unread(
            f"CONFLICTING ratios stated ({', '.join(_ratio_text(v) for v in sorted(values))})", hits
        )
    else:
        return _unread(
            "no defensible ratio statement found"
            + (" (an F-6 is on file)" if has_f6_filing else ""),
            hits,
        )

    if chosen < Fraction(str(cfg.annual_ads_ratio_floor)) or chosen > cfg.annual_ads_ratio_ceiling:
        return _unread(
            f"the ratio read ({_ratio_text(chosen)}) is outside the plausible range", hits, source
        )
    if chosen > cfg.annual_ads_ratio_max and not both_for.get(chosen, False):
        return _unread(
            f"the ratio read ({_ratio_text(chosen)}) is above {cfg.annual_ads_ratio_max:,} and its words and "
            "digits are not both stated",
            hits,
            source,
        )
    if ads.exact_decimal(chosen) is None:
        return _unread(
            f"the ratio read ({_ratio_text(chosen)}) has no exact decimal form", hits, source
        )
    if chosen.denominator != 1:
        flags.append("ads-ratio-fraction")
    why = f"ADS ratio {_ratio_text(chosen)}:1 read from the filing"
    if "ads-ratio-changed" in flags:
        why += f" (the ratio change effective {before[-1].effective.isoformat()})"
    if changes_on is not None:
        why += (
            f", the ratio IN FORCE on the count's date: the filing states a change to "
            f"{_ratio_text(after[0].new)} effective {changes_on.isoformat()}, after it. The split list must "
            "carry that change as a live split, or the cap is withheld"
        )
    return AdsReading("known", chosen, changes_on, tuple(flags), why, hits, source)


# The cover's class axes: a us-gaap filer tags a cover count per StatementClassOfStockAxis member, an IFRS
# filer per ClassesOfShareCapitalAxis member (NVO's A and B shares, AZN's ordinary and preference shares).
_CLASS_AXES = frozenset({"StatementClassOfStockAxis", "ClassesOfShareCapitalAxis"})


@dataclass(frozen=True)
class _InlineClasses:
    """Two or more classes of common stock tagged on an annual cover: (member, count) each and the members set
    aside (member, count, why)."""

    counted: tuple[tuple[str, float], ...]
    set_aside: tuple[tuple[str, float, str], ...]

    @property
    def figure(self) -> float:
        return sum(v for _, v in self.counted)


def _inline_classes(raw: str, report_date: date, printed: list[float]) -> _InlineClasses | None:
    """THE INLINE PER-CLASS COVER (decision D5): the annual document's own
    ``dei:EntityCommonStockSharesOutstanding`` facts at the period of report, one per member of a class axis
    (``_CLASS_AXES``). Counted: each class of common stock. Set aside, never summed: a preferred class, an ADR
    line, warrants, a fully diluted figure, exchangeable units (``inline_xbrl.set_aside_reason``; AZN's 50,000
    redeemable preference shares). ``None``, so the printed reading stands, unless two or more classes are
    counted and each counted figure is printed in the cover segment (``printed``: the passage shows what is
    summed); also ``None`` when a class is tagged twice with two figures, a fact sits on another axis, or an
    undimensioned count beside the classes is not their total."""
    ctx = ix.read_contexts(raw)
    facts = [
        f
        for f in ix.read_facts(raw, frozenset({ix.COVER_CONCEPT}), ctx)
        if f.context.instant == report_date and f.value is not None
    ]
    counted: dict[str, float] = {}
    aside: list[tuple[str, float, str]] = []
    totals: list[float] = []
    for f in facts:
        c, value = f.context, float(f.value or 0.0)
        if not c.members and not c.other_axis:
            totals.append(value)
            continue
        if c.other_axis or len(c.members) != 1 or c.members[0][0] not in _CLASS_AXES:
            return None
        member = c.members[0][1]
        why = ix.set_aside_reason(member)
        if why:
            aside.append((member, value, why))
        elif member in counted and counted[member] != value:
            return None
        elif value:
            counted[member] = value
    if len(counted) < 2:
        return None
    classes = _InlineClasses(tuple(counted.items()), tuple(aside))
    if any(t != classes.figure for t in totals) or any(v not in printed for v in counted.values()):
        return None
    return classes


def _dei_cover_rows(companyfacts: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every ``dei:EntityCommonStockSharesOutstanding`` row, unscreened."""
    return (
        (companyfacts or {})
        .get("facts", {})
        .get("dei", {})
        .get("EntityCommonStockSharesOutstanding", {})
        .get("units", {})
        .get("shares", [])
    )


def _latest_dei_cover(companyfacts: dict[str, Any] | None) -> tuple[float, date] | None:
    """The latest ``dei:EntityCommonStockSharesOutstanding`` (value, as-of end date) among the rows
    ``screen_cover_rows`` keeps (a row dated after its own filing is refused — it would win the
    later-as-of rule below forever). ``dei`` is taxonomy-independent, so it is present for US-GAAP and
    IFRS filers alike; ``None`` when companyfacts is absent or carries no cover concept (GLAS/CRLBF/TRSG
    have none at all — the cover-only path must work)."""
    rows, _refused = screen_cover_rows(_dei_cover_rows(companyfacts))
    if not rows:
        return None
    end = max(r["end"] for r in rows)
    at = [r for r in rows if r["end"] == end]
    return float(max(at, key=lambda r: r.get("filed", ""))["val"]), date.fromisoformat(end)


def extract_annual_shares(
    companyfacts: dict[str, Any] | None,
    annual_text: str,
    *,
    annual_ref: str,
    annual_form: str,
    report_date: date,
    today: date,
    has_f6_filing: bool = False,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
    raw: str | None = None,
) -> list[ExtractedFact]:
    """Pure + deterministic: (companyfacts-or-None + the CLEANED annual filing text) -> the one
    shares_outstanding FLAG candidate, or ``[]`` when the cover cannot be read (FAIL CLOSED — the
    caller stamps the honest empty reason). ``report_date`` is the filing's PERIOD OF REPORT — what
    the SEC instruction dates the cover count to; ``today`` ages the chosen count for the staleness
    flag + the note (time is a parameter, never an implicit now). ``has_f6_filing`` = an F-6-family
    registration exists on EDGAR for this issuer — POSITIVE ADR evidence for the ratio detector
    (spec §10; its absence proves nothing and is never used as a negative). ``raw``: the same
    document's raw text, whose inline XBRL may tag the cover per class (``_inline_classes``); None reads
    the cleaned text alone.
    """
    # primary (class-enumeration) instruction, then the secondary (direct-count) phrasing. The primary
    # short-circuits, so the 43 primary names keep their exact behavior; PBM is read by the secondary.
    m = _COVER_INSTRUCTION_RE.search(annual_text) or _COVER_INSTRUCTION_ALT_RE.search(annual_text)
    if m is None:
        return (
            []
        )  # fail closed — neither cover instruction matched; never a looser fallback pattern
    segment = annual_text[m.end() : m.end() + cfg.annual_cover_segment_chars]
    nums = list(_COUNT_RE.finditer(segment))
    if not nums:
        return (
            []
        )  # cue but no parseable count (measured empty across all 48) — same fail-closed reason
    # FIRST number, NEVER a sum of printed numbers: CAJPY's second number is an ADS *subset* of the first
    # ("1,015,513,368 shares of common stock, including 17,371,450 ADSs"), so summing overstates; CRLBF's four
    # are real classes but composition is the operator's ratify, guided by the passage. (Deliberately NOT the
    # 10-Q ``_cover_class_sum`` behavior — a different form with a different cover convention.) The one
    # exception is the filing's own inline XBRL naming two or more classes of common stock (D5, NVO): their
    # sum, still multi-value.
    printed = [float(re.sub(r"[,\s]", "", n.group(0))) for n in nums]
    cover_value = first_value = printed[0]
    classes = (
        _inline_classes(raw, report_date, printed) if raw is not None and len(nums) > 1 else None
    )
    if classes is not None:
        cover_value = classes.figure
    cover_asof = report_date

    cf = _latest_dei_cover(companyfacts)
    # THE RULE IS LATER-AS-OF-WINS, not prefer-the-document (spec §3.4): companyfacts sometimes LAGS
    # the filing (NVMI: cf 29,278,401 @2024-12-31 vs cover 31,780,111 @2025-12-31) and is sometimes
    # FRESHER (CMND: cf 158,076 @2026-01-19 beats the 2025-10-31 cover). A tie prefers the cover —
    # it is the value the located passage shows.
    if cf is not None and cf[1] > cover_asof:
        value, asof, winner = cf[0], cf[1], "companyfacts"
    else:
        value, asof, winner = cover_value, cover_asof, "cover"

    flags = ["annual-cover"]
    age_days = (today - asof).days
    if age_days > cfg.annual_stale_cover_days:
        flags.append("stale-cover")
    if cf is not None and cf[0] != cover_value:
        flags.append("source-disagreement")
    if len(nums) > 1:
        flags.append("multi-value-cover")
    if value < cfg.annual_implausible_floor_shares:
        # emitted anyway — recall #9: a suppressed value is worse than a flagged one. The floor is the
        # backstop for garbage being the LATER value (companyfacts `dei` can carry nonsense: QNTM = 12).
        flags.append("implausible-count")

    # the note: the chosen count, its as-of, its AGE IN DAYS, the form — and BOTH values on disagreement
    cover_part = f"{annual_form} cover count {cover_value:,.0f} as of {cover_asof.isoformat()}"
    if winner == "cover":
        note = f"{cover_part} ({age_days} days old)"
        if cf is None:
            note += ". No companyfacts to compare (cover-only)."
        elif cf[0] == cover_value:
            note += f"; companyfacts agrees ({cf[0]:,.0f} as of {cf[1].isoformat()})."
        else:
            note += (
                f" — CHOSEN over companyfacts {cf[0]:,.0f} as of {cf[1].isoformat()} "
                "(later as-of wins; companyfacts lags the filing)."
            )
    else:
        note = (
            f"companyfacts count {value:,.0f} as of {asof.isoformat()} ({age_days} days old) — "
            f"CHOSEN over the {cover_part} (later as-of wins). Ratify against the located cover."
        )
    if "implausible-count" in flags:
        note += (
            f" IMPLAUSIBLY SMALL (< {cfg.annual_implausible_floor_shares:,.0f} shares) — verify "
            "against the cover passage before ratifying; a data-source can carry garbage."
        )
    if classes is not None:
        parts = " + ".join(f"{ix.member_label(m)} {v:,.0f}" for m, v in classes.counted)
        note += (
            f" The cover carries more than one count; its inline XBRL tags {len(classes.counted)} "
            f"classes of common stock ({parts}), and their SUM is offered (the first printed count "
            f"is {first_value:,.0f}); ratify the composition against the passage."
        )
        if classes.set_aside:
            note += (
                " Set aside, never summed: "
                + "; ".join(
                    f"{ix.member_label(m)} {v:,.0f} ({why})" for m, v, why in classes.set_aside
                )
                + "."
            )
    elif "multi-value-cover" in flags:
        note += (
            " The cover carries more than one count (classes / an ADS subset / a second date) — "
            "the FIRST is offered, never a sum; ratify the composition against the passage."
        )
    _kept, refused = screen_cover_rows(_dei_cover_rows(companyfacts))
    if refused:
        flags.append(COVER_AFTER_FILING)
        note += f" {refused_cover_note(refused)}"

    # the ADS ratio (spec §10, W4) — the count stays the true ORDINARY count; the ratio IN FORCE ON THE COUNT'S
    # DATE rides as derivation metadata for the market cap (apply where read, suppress where not).
    reading = _detect_ads_ratio(annual_text, m.start(), has_f6_filing, cfg, asof)
    ads_status, ads_hits = reading.status, reading.hits
    flags.extend(reading.flags)
    if ads_status == "known":
        r = _ratio_text(reading.ratio)  # type: ignore[arg-type]
        note += f" {reading.why} — the market cap divides this ordinary count by {r} to price against the ADS."
    elif ads_status == "terminated":
        note += f" No ADS ratio applies: {reading.why}."
    elif ads_status == "unread":
        note += (
            f" ADR evidence present but the ADS ratio is UNREAD — {reading.why}. The market cap is "
            "WITHHELD rather than guessed at 1:1; the ordinary count above is still the fact."
        )
    else:
        note += " No ADS/ADR evidence on the cover — the count prices 1:1 against the listed line."
    ads_int, ads_exact = ads.storage(reading.ratio)
    ads_exact_f = None if ads_exact is None else float(ads_exact)

    # the located passage — REQUIRED evidence (no passage -> no fact, enforced by the fail-closed
    # returns above): a bit before the instruction, through the LAST matched count + a tail, so the
    # subset/class wording is readable where the operator ratifies. Offset recorded, never filtered on.
    start = max(0, m.start() - _EXCERPT_PRE_CHARS)
    end = m.end() + nums[-1].end() + _EXCERPT_TAIL_CHARS
    excerpt = re.sub(r"\s+", " ", annual_text[start:end]).strip()
    passages = [
        LocatedPassage(
            kind="cover",
            source_ref=annual_ref,
            anchor=m.group(0),
            excerpt=f"… {excerpt} …",
            offset=m.start(),
        )
    ]
    best: tuple[str, int] | None = reading.evidence
    if best is None and ads_hits:
        # the ratio's OWN evidence rides too (#6): the first parsed statement (the one that set the
        # value), else the first ratio-shaped hit — so the operator ratifies the division against the
        # filing's words, not a bare number. F-6-only evidence has no text site; the note carries it.
        h = next((h for h in ads_hits if h[2] is not None), ads_hits[0])
        best = (h[0], h[1])
    if best is not None:
        # a change or termination sentence (``reading.evidence``) is the passage that set the reading
        htext, hoff = best
        hexcerpt = re.sub(
            r"\s+", " ", annual_text[max(0, hoff - 60) : hoff + len(htext) + 100]
        ).strip()
        passages.append(
            LocatedPassage(
                kind="cover",
                source_ref=annual_ref,
                anchor=htext[:80],
                excerpt=f"… {hexcerpt} …",
                offset=hoff,
            )
        )

    return [
        ExtractedFact(
            fact_type="shares_outstanding",
            tier=Tier.FLAG,  # ALWAYS — an annual count is the operator's to ratify, never confirm-and-go
            value=value,
            source="annual-cover",  # NOT "10-q-cover" — the provenance must not lie
            source_ref=annual_ref,
            event_date=asof,
            flags=flags,
            located_passages=passages,
            note=note,
            ads_ratio=ads_int,
            ads_ratio_status=ads_status,
            ads_shares_per_ads=ads_exact_f,
            ads_ratio_changes_on=reading.changes_on,
        )
    ]


def _latest_annual_filing(
    client: EdgarClient, cik: int, *, subs: dict[str, Any] | None = None
) -> tuple[str, str, str, date, str] | None:
    """(doc_url, raw, CLEANED text, report_date, form) of the latest annual foreign filing across 20-F AND
    40-F — selected from submissions METADATA first, then ONE document fetched (these run 0.2-25 MB;
    fetching both to compare would double the spend the cost thread bounds).

    Never prefer a form: ``filings_of('20-F') or filings_of('40-F')`` short-circuits — CRDL files
    both, and its non-empty 20-F list (2023) hid a newer 2025 40-F (the answer-key probe's own bug).
    Compare report dates; a tie keeps the 20-F (iteration order — date-identical either way).
    ``subs``: an already-fetched submissions JSON (the wrapper shares one read across selection and
    the F-6 scan); fetched here when omitted.
    """
    subs = subs if subs is not None else fetch_submissions(client, cik)
    best: tuple[date, str, dict[str, str]] | None = None
    for form in ("20-F", "40-F"):
        hits = filings_of(subs, form)
        if not hits:
            continue
        f = hits[0]
        d = date.fromisoformat(f.get("report_date") or f["filed"])
        if best is None or d > best[0]:
            best = (d, form, f)
    if best is None:
        return None
    d, form, f = best
    url = _doc_url(cik, f["accession"], f["primary_doc"])
    raw = client.get_text(url, f"forms/{f['accession']}/{f['primary_doc'].rsplit('/', 1)[-1]}")
    return url, raw, clean_filing_text(raw), d, form


def _companyfacts_or_none(client: EdgarClient, cik: int) -> dict[str, Any] | None:
    """companyfacts, tolerating ONLY the genuinely-absent case: some real filers have none at all
    (GLAS, CRLBF, TRSG — the cover-only path must work), which data.sec.gov serves as HTTP 404.
    Anything else (network fault, 5xx after retries) stays fail-visible — a transient error must not
    silently degrade the later-as-of comparison to cover-only."""
    try:
        return client.get_json(companyfacts_url(cik), f"companyfacts/CIK{cik:010d}.json")
    except Exception as exc:
        if getattr(getattr(exc, "response", None), "status_code", None) == 404:
            return None
        raise


def annual_shares_for_security(
    client: EdgarClient,
    cik: str | int,
    *,
    cfg: ExtractorConfig = DEFAULT_EXTRACTOR_CONFIG,
    today: date | None = None,
) -> ExtractionResult:
    """Live (cache-first) wrapper for a DARK name: CIK -> the latest 20-F/40-F cover + companyfacts ->
    the one FLAG shares candidate, or an honest, DISTINCT empty reason (the three empty states):

    - ``no-annual-filing``  — no 20-F/40-F either: genuinely nothing on EDGAR to read (SKHY, AGNPF).
    - ``cover-not-located`` — an annual filing exists but NEITHER cover instruction matched, or one
      matched with no parseable count: the name is UNREAD, not empty. companyfacts is deliberately NOT
      served alone here (no passage -> no fact). No current dark name trips this — PBM, once the sole
      case, is now read by the secondary instruction — but a future unrecognized cover still can.

    An EXPLICIT operator action via the extract endpoint, never fired on a render (the cost thread).
    """
    cik = int(cik)
    subs = fetch_submissions(client, cik)
    filing = _latest_annual_filing(client, cik, subs=subs)
    if filing is None:
        return ExtractionResult(facts=[], empty_reason="no-annual-filing")
    url, raw, text, report_dt, form = filing
    # F-6-family registrations (F-6, F-6/A, F-6EF, F-6 POS) = POSITIVE ADR evidence for the ratio
    # detector. Positive only — a real 5:1 name with no recent F-6 was measured, so absence proves
    # nothing (spec §10).
    forms = subs.get("filings", {}).get("recent", {}).get("form", [])
    has_f6 = any(str(f).startswith("F-6") for f in forms)
    facts = extract_annual_shares(
        _companyfacts_or_none(client, cik),
        text,
        annual_ref=url,
        annual_form=form,
        report_date=report_dt,
        today=today or market_today(),
        has_f6_filing=has_f6,
        cfg=cfg,
        raw=raw,
    )
    if not facts:
        return ExtractionResult(facts=[], empty_reason="cover-not-located")
    return ExtractionResult(facts=facts)


__all__ = ["extract_annual_shares", "annual_shares_for_security"]
